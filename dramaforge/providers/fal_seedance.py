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

A submitted job is paid for even if we stop waiting. So a job file (`.t01.fal-job`) is
written next to the take *before* submitting. generate.py removes it once the clip is
reviewed, logged and selected; only a job fal reports as failed is dropped here. While it
exists the money counts against the budget and `gen` collects that job (`collect`)
instead of buying another one for the shot.

Not exercised against the live API yet: try one shot before a whole episode.
Pure stdlib (urllib); images are sent as data URIs.
"""
from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from .base import AccountError, Capabilities, NotReady, ProviderError, SubmitUnclear, VideoRequest, VideoResult, env

QUEUE = "https://queue.fal.run"
POLL_SECONDS = 5
WAIT_SECONDS = 15 * 60
MAX_COLLECTS = 3  # failed collections before `next` hands the job to a person


@dataclass(frozen=True)
class Version:
    base: str  # fal model path without the endpoint
    max_seconds: int
    max_ref_images: int
    usd_per_second: dict[str, float]  # its keys are the supported resolutions, low to high
    i2v_aspect_auto: bool = False  # image-to-video only accepts "auto" (follows the first frame)


VERSIONS = {
    "seedance-fal": Version("bytedance/seedance-2.0", 15, 9,
                            {"480p": 0.145, "720p": 0.3034, "1080p": 0.682, "4k": 1.566}),
    "seedance-fast-fal": Version("bytedance/seedance-2.0/fast", 15, 9,
                                 {"480p": 0.116, "720p": 0.2419}),
    "seedance-2.5-fal": Version("bytedance/seedance-2.5", 30, 30,
                                {"480p": 0.2205, "720p": 0.473, "1080p": 1.164, "4k": 1.84}, i2v_aspect_auto=True),
    "seedance-2.6-fal": Version("bytedance/seedance-2.6", 30, 30,
                                {"720p": 0.518, "1080p": 1.274, "4k": 2.036}, i2v_aspect_auto=True),
}


def _data_uri(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(path).read_bytes()).decode()


def job_path(out: Path) -> Path:
    return out.with_name(f".{out.stem}.fal-job")


def read_job(path: Path) -> dict:
    """{} for an unreadable file: treated like a job whose fate is unknown."""
    try:
        job = json.loads(path.read_text(encoding="utf-8"))
        return job if isinstance(job, dict) else {}
    except ValueError:
        return {}


def write_job(path: Path, job: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def job_stuck(job: dict) -> bool:
    """Only a person can settle it: we don't know if fal took it, or fal no longer has it."""
    return not job.get("status_url") or bool(job.get("lost"))


def job_blocked(out: Path, job: dict) -> bool:
    """Collecting it again right now would not help (`gen` still tries when asked to)."""
    if job.get("saved") and out.exists():
        return False
    return job_stuck(job) or not env("FAL_KEY") or job.get("collects", 0) >= MAX_COLLECTS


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
        if version.i2v_aspect_auto:
            body["aspect_ratio"] = "auto"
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
            raise NotReady(f"unexpected fal URL: {url[:100]}")
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
        r.add_header("Authorization", f"Key {env('FAL_KEY')}")
        r.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(r, timeout=120) as resp:
            return json.loads(resp.read())

    def _download(self, url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=300) as resp:
            return resp.read()

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        if not self.available():
            raise AccountError("set FAL_KEY")
        job_file = job_path(out)
        if job_file.exists():  # never pay for a second job while one is open
            return self.collect(out)
        model, body = build_call(self.version, req)
        frames = [p for p in (req.first_frame, req.last_frame) if p]
        job = {"provider": self.name, "model": model, "request": asdict(req),
               "cost_usd": self.caps.cost(req.seconds, req.resolution),
               "sent_prompt": body["prompt"],
               "sent_refs": frames if req.first_frame else req.ref_images[: len(body.get("image_urls", []))]}
        write_job(job_file, job)
        sub = {}
        try:
            sub = self._req(f"{QUEUE}/{model}", body)
            job.update({k: sub[k] for k in ("request_id", "status_url", "response_url")})
            write_job(job_file, job)
        except Exception as e:
            if _surely_not_accepted(e):
                job_file.unlink()
                detail = e.read().decode("utf-8", "replace")[:300] if isinstance(e, urllib.error.HTTPError) else ""
                if isinstance(e, urllib.error.HTTPError) and e.code in {401, 402, 403}:
                    raise AccountError(f"fal refused the key or the balance is used up: {e} {detail}") from e
                if not isinstance(e, urllib.error.HTTPError) or e.code == 429:
                    raise AccountError(f"can't reach fal or it is refusing requests for now, nothing was sent: {e}") from e
                raise ProviderError(f"fal did not take the request: {e} {detail}") from e
            raise SubmitUnclear(self._stuck_message(job_file, f"no clear answer from fal ({e!r})"
                                                    + (f", request {sub['request_id']}" if sub.get("request_id") else ""))) from e
        return self.collect(out)

    @staticmethod
    def _stuck_message(job_file: Path, why: str) -> str:
        return (f"{why}; this job may have been charged. Check fal.ai's request history, "
                f"then delete {job_file} to generate the shot again")

    def collect(self, out: Path) -> VideoResult:
        """Wait for the open job of this take and save its clip. Never submits anything.
        The job file stays: the caller removes it when the take is fully recorded."""
        job_file = job_path(out)
        job = read_job(job_file)
        if job.get("saved") and out.exists():
            return self._result(job, out)
        if job_stuck(job):
            raise NotReady(self._stuck_message(job_file, "fal no longer has this job" if job.get("lost")
                                               else "it is unknown whether fal accepted this job"))
        if not self.available():
            raise NotReady(f"set FAL_KEY to collect fal job {job['request_id']}")
        try:
            res = self._wait(job)
            data = self._download(res["video"]["url"])
            tmp = out.with_name(f".{out.name}.part")
            tmp.write_bytes(data)
            os.replace(tmp, out)
            job.update(saved=True, seed=res.get("seed"))
            write_job(job_file, job)
        except NotReady:
            self._count_collect(job_file, job)
            raise
        except ProviderError:  # fal reports the job itself failed: nothing left to collect
            job_file.unlink()
            raise
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in {404, 410}:
                write_job(job_file, {**job, "lost": True})
                raise NotReady(self._stuck_message(job_file, f"fal no longer has this job (HTTP {e.code})")) from e
            self._count_collect(job_file, job)
            raise NotReady(f"fal job {job['request_id']} not collected yet ({e!r}); run `gen` again, it won't be "
                           f"charged twice. If this keeps happening, delete {job_file} to give the job up") from e
        return self._result(job, out)

    @staticmethod
    def _result(job: dict, out: Path) -> VideoResult:
        return VideoResult(path=out, model=job["model"], seconds=job["request"]["seconds"], cost_usd=job["cost_usd"],
                           raw={"request_id": job["request_id"], "seed": job.get("seed")},
                           sent_prompt=job["sent_prompt"], sent_refs=job["sent_refs"])

    @staticmethod
    def _count_collect(job_file: Path, job: dict) -> None:
        try:
            write_job(job_file, {**job, "collects": job.get("collects", 0) + 1})
        except OSError:
            pass  # only a counter; the job file itself is still there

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
                               "run `gen` again later to collect it (no second charge)")
            time.sleep(POLL_SECONDS)
        try:
            return self._req(job["response_url"])
        except urllib.error.HTTPError as e:
            if e.code in {400, 422}:  # e.g. blocked by the content checker
                detail = e.read().decode("utf-8", "replace")[:300]
                raise ProviderError(f"fal job failed: HTTP {e.code} {detail}") from e
            raise


def _surely_not_accepted(e: Exception) -> bool:
    if isinstance(e, urllib.error.HTTPError):
        return 400 <= e.code < 500 and e.code != 408
    # a bad certificate ends the handshake, before the request goes out
    return isinstance(e, urllib.error.URLError) and isinstance(
        e.reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError))
