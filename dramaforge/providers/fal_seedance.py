"""ByteDance Seedance on fal.ai (needs FAL_KEY, pay-as-you-go).

One adapter, several versions: each entry in VERSIONS is a provider name you can put
in project.json `video_providers`. A new Seedance release on fal is one more entry.

Every version has three endpoints; the request decides which one is used:
  first frame given  -> image-to-video      (exact start/end frame; takes no reference images)
  reference images   -> reference-to-video  (@Image1.. in the prompt)
  neither            -> text-to-video

Limits and prices: fal.ai/models/bytedance/<version>/<endpoint>/llms.txt, read 2026-12-26.
Billing is per video token (height * width * seconds * 24 / 1024). Prices below are fal's
published US$/s where it gives one, otherwise worked out from the token rate; override
them with project.json `prices`.

A submitted job is paid for even if we stop waiting, so its queue URLs are kept next to
the take (`.t01.fal-job`) and the next `gen` picks the same job up instead of paying again.

Not exercised against the live API yet: try one shot before a whole episode.
Pure stdlib (urllib); images are sent as data URIs.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import mimetypes
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .base import Capabilities, NotReady, ProviderError, VideoRequest, VideoResult, env

QUEUE = "https://queue.fal.run"
POLL_SECONDS = 5
WAIT_SECONDS = 15 * 60


@dataclass(frozen=True)
class Version:
    base: str  # fal model path without the endpoint
    max_seconds: int
    max_ref_images: int
    usd_per_second: dict[str, float]  # its keys are the supported resolutions, low to high


VERSIONS = {
    "seedance-fal": Version("bytedance/seedance-2.0", 15, 9,
                            {"480p": 0.145, "720p": 0.3034, "1080p": 0.682, "4k": 1.566}),
    "seedance-fast-fal": Version("bytedance/seedance-2.0/fast", 15, 9,
                                 {"480p": 0.116, "720p": 0.2419}),
    "seedance-2.5-fal": Version("bytedance/seedance-2.5", 30, 30,
                                {"480p": 0.2205, "720p": 0.473, "1080p": 1.164, "4k": 1.84}),
    "seedance-2.6-fal": Version("bytedance/seedance-2.6", 30, 30,
                                {"720p": 0.518, "1080p": 1.274, "4k": 2.036}),
}


def _data_uri(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(path).read_bytes()).decode()


def build_call(version: Version, req: VideoRequest) -> tuple[str, dict]:
    """VideoRequest -> (fal model id, JSON body). No network."""
    body = {
        "prompt": req.prompt,
        "duration": str(int(round(req.seconds))),
        "aspect_ratio": req.aspect_ratio,
        "resolution": req.resolution,
        "generate_audio": req.want_audio,
    }
    if req.first_frame:
        body["image_url"] = _data_uri(req.first_frame)
        if req.last_frame:
            body["end_image_url"] = _data_uri(req.last_frame)
        return f"{version.base}/image-to-video", body
    images = req.ref_images[: version.max_ref_images]
    if images:
        tags = []
        for i in range(len(images)):
            label = req.ref_labels[i] if i < len(req.ref_labels) else ""
            tags.append(f"@Image{i + 1}" + (f" is {label}" if label else ""))
        body["prompt"] += f" References: {'; '.join(tags)}."
        body["image_urls"] = [_data_uri(p) for p in images]
        return f"{version.base}/reference-to-video", body
    return f"{version.base}/text-to-video", body


class FalSeedanceVideo:
    def __init__(self, name: str = "seedance-fal"):
        self.name = name
        self.version = VERSIONS[name]
        self.model = self.version.base
        self.caps = Capabilities(
            durations=[float(x) for x in range(4, self.version.max_seconds + 1)],
            resolutions=list(self.version.usd_per_second),
            max_ref_images=self.version.max_ref_images,
            kinds={"ref2v", "i2v", "t2v", "frames2v"},
            native_audio=True,
            usd_per_second=self.version.usd_per_second,
        )

    def available(self) -> bool:
        return bool(env("FAL_KEY"))

    def _req(self, url: str, body: dict | None = None) -> dict:
        if not url.startswith(QUEUE + "/"):  # the key goes to fal's queue and nowhere else
            raise ProviderError(f"unexpected fal URL: {url[:100]}")
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
        r.add_header("Authorization", f"Key {env('FAL_KEY')}")
        r.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(r, timeout=120) as resp:
            return json.loads(resp.read())

    def _download(self, url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=300) as resp:
            return resp.read()

    def _submit(self, model: str, body: dict) -> dict:
        try:
            sub = self._req(f"{QUEUE}/{model}", body)
            return {k: sub[k] for k in ("request_id", "status_url", "response_url")}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise ProviderError(f"fal rejected the request: HTTP {e.code} {detail}") from e
        except (KeyError, ValueError, http.client.HTTPException) as e:
            raise ProviderError(f"unexpected fal submit response: {e!r}") from e

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        if not self.available():
            raise ProviderError("set FAL_KEY")
        model, body = build_call(self.version, req)
        digest = hashlib.sha256((model + json.dumps(body, sort_keys=True)).encode()).hexdigest()
        job_file = out.with_name(f".{out.stem}.fal-job")
        job = json.loads(job_file.read_text(encoding="utf-8")) if job_file.exists() else {}
        if job.get("digest") != digest:
            job = {"digest": digest, "model": model, **self._submit(model, body)}
            job_file.write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")
        try:
            res = self._wait(job)
            data = self._download(res["video"]["url"])
        except NotReady:
            raise
        except ProviderError:  # the job itself failed: nothing left to resume
            job_file.unlink()
            raise
        except (OSError, http.client.HTTPException, ValueError, KeyError) as e:
            # OSError covers URLError/HTTPError/timeouts. The job is still ours; keep it.
            raise NotReady(f"fal job {job['request_id']} submitted but not fetched ({e!r}); run `gen` "
                           f"again to resume it, or delete {job_file} to give it up") from e
        out.write_bytes(data)
        job_file.unlink()
        return VideoResult(path=out, model=model, seconds=float(body["duration"]),
                           cost_usd=self.caps.cost(float(body["duration"]), req.resolution),
                           raw={"request_id": job["request_id"], "seed": res.get("seed"),
                                "refs_sent": len(body.get("image_urls", []))})

    def _wait(self, job: dict) -> dict:
        deadline = time.time() + WAIT_SECONDS
        while True:
            st = self._req(job["status_url"])
            if st.get("error") or st.get("status") in {"FAILED", "ERROR"}:
                raise ProviderError(f"fal job failed: {st.get('error_type') or ''} {st.get('error') or st}"[:500])
            if st.get("status") == "COMPLETED":
                break
            if time.time() >= deadline:
                raise NotReady(f"fal job {job['request_id']} still {st.get('status')}; "
                               "run `gen` again later to resume it (no second charge)")
            time.sleep(POLL_SECONDS)
        try:
            return self._req(job["response_url"])
        except urllib.error.HTTPError as e:
            if e.code in {400, 404, 422}:  # e.g. blocked by the content checker
                detail = e.read().decode("utf-8", "replace")[:300]
                raise ProviderError(f"fal job failed: HTTP {e.code} {detail}") from e
            raise
