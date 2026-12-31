"""Open Higgsfield API video provider (needs HF_KEY or HF_CREDENTIALS, pay-as-you-go).

One adapter, multiple models on https://api.higgsfield.ai:
  - higgsfield-happy-wan     (alibaba/happy-wan)
  - higgsfield-seedance-2.5  (bytedance/seedance-2.5)
  - higgsfield-seedance-2.0  (bytedance/seedance-2.0)
  - higgsfield-kling-4.0     (kling-video/v4.0)
  - higgsfield-magi-2        (sand/magi-2)

Authentication:
  export HF_KEY="YOUR_KEY_ID:YOUR_KEY_SECRET"
  (or HF_CREDENTIALS; sent as `Authorization: Key <value>`).
  Optional override: HIGGSFIELD_BASE_URL (default https://api.higgsfield.ai).

Flow:
  1. POST <base>/<model>/<endpoint> -> {request_id, status, status_url, cancel_url}
  2. Poll GET <status_url> while status in ("queued", "in_progress")
  3. On "completed", download video.url atomically to `out`.
  4. On "failed" / "nsfw" / "canceled", Higgsfield does not charge -> remove sent note & raise ProviderError.

Pricing defaults are approximate list USD/s from open.higgsfield.ai (2026-12);
override exact rates in project.json `prices` (e.g. "higgsfield-happy-wan:720p": 0.10).
Not exercised against the live API yet: test one shot (`gen --shots S01`) first.
Pure stdlib (urllib); local images are encoded as data URIs, while http(s) URLs are passed through.
"""
from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import os
import posixpath
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .base import (
    AccountError,
    Capabilities,
    ChargedError,
    ProviderError,
    VideoRequest,
    VideoResult,
    env,
    sent_path,
)

DEFAULT_BASE_URL = "https://api.higgsfield.ai"
POLL_SECONDS = 5
WAIT_SECONDS = 15 * 60
POLL_ERROR_LIMIT = 5


@dataclass(frozen=True)
class ModelSpec:
    base: str
    min_seconds: int
    max_seconds: int
    max_ref_images: int
    usd_per_second: dict[str, float]
    native_audio: bool = True
    supports_audio_flag: bool = True
    i2v_omit_aspect: bool = False


MODELS: dict[str, ModelSpec] = {
    "higgsfield-happy-wan": ModelSpec(
        base="alibaba/happy-wan",
        min_seconds=2,
        max_seconds=45,
        max_ref_images=4,
        usd_per_second={"480p": 0.05, "720p": 0.10, "1080p": 0.20},
        native_audio=True,
        supports_audio_flag=True,
    ),
    "higgsfield-seedance-2.5": ModelSpec(
        base="bytedance/seedance-2.5",
        min_seconds=4,
        max_seconds=30,
        max_ref_images=9,
        usd_per_second={"480p": 0.0824, "720p": 0.1177, "1080p": 0.2354},
        native_audio=True,
        supports_audio_flag=True,
    ),
    "higgsfield-seedance-2.0": ModelSpec(
        base="bytedance/seedance-2.0",
        min_seconds=4,
        max_seconds=15,
        max_ref_images=9,
        usd_per_second={"480p": 0.08, "720p": 0.15, "1080p": 0.30, "4k": 0.60},
        native_audio=True,
        supports_audio_flag=True,
    ),
    "higgsfield-kling-4.0": ModelSpec(
        base="kling-video/v4.0",
        min_seconds=3,
        max_seconds=30,
        max_ref_images=4,
        usd_per_second={"720p": 0.1257, "1080p": 0.1257},
        native_audio=False,
        supports_audio_flag=False,
        i2v_omit_aspect=True,
    ),
    "higgsfield-magi-2": ModelSpec(
        base="sand/magi-2",
        min_seconds=4,
        max_seconds=30,
        max_ref_images=0,
        usd_per_second={"1080p": 0.08},
        native_audio=True,
        supports_audio_flag=True,
    ),
}


def _api_key() -> str | None:
    return env("HF_KEY") or env("HF_CREDENTIALS")


def _base_url() -> str:
    return (env("HIGGSFIELD_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _image_ref(path_or_url: str) -> str:
    if path_or_url.startswith(("http://", "https://", "data:")):
        return path_or_url
    mime = mimetypes.guess_type(path_or_url)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(path_or_url).read_bytes()).decode()


def _surely_not_accepted(e: Exception) -> bool:
    if isinstance(e, urllib.error.HTTPError):
        return 400 <= e.code < 500 and e.code != 408
    return isinstance(e, urllib.error.URLError) and isinstance(
        e.reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError)
    )


def build_call(spec: ModelSpec, req: VideoRequest) -> tuple[str, dict]:
    """Convert VideoRequest -> (endpoint_path, JSON body). No network."""
    body: dict = {
        "prompt": req.prompt,
        "duration": int(round(req.seconds)),
        "resolution": req.resolution,
    }
    if spec.supports_audio_flag:
        body["generate_audio"] = bool(req.want_audio)
    if req.seed is not None:
        body["seed"] = int(req.seed)

    if req.first_frame:
        body["image_url"] = _image_ref(req.first_frame)
        if req.last_frame:
            body["end_image_url"] = _image_ref(req.last_frame)
        if not spec.i2v_omit_aspect:
            body["aspect_ratio"] = req.aspect_ratio
        return f"{spec.base}/image-to-video", body

    body["aspect_ratio"] = req.aspect_ratio
    images = req.ref_images[: spec.max_ref_images] if spec.max_ref_images > 0 else []
    if images:
        tags = []
        for i in range(len(images)):
            label = req.ref_labels[i] if i < len(req.ref_labels) else ""
            tags.append(f"@Image{i + 1}" + (f" is {label}" if label else ""))
        body["prompt"] += f" References: {'; '.join(tags)}."
        body["image_urls"] = [_image_ref(p) for p in images]
        return f"{spec.base}/reference-to-video", body

    return f"{spec.base}/text-to-video", body


class HiggsfieldVideo:
    def __init__(self, name: str = "higgsfield-happy-wan"):
        if name not in MODELS:
            raise ProviderError(f"unknown Higgsfield model {name!r}; known: {sorted(MODELS)}")
        self.name = name
        self.spec = MODELS[name]
        self.model = self.spec.base
        kinds = {"t2v", "i2v", "frames2v"}
        if self.spec.max_ref_images > 0:
            kinds.add("ref2v")
        self.caps = Capabilities(
            durations=[float(x) for x in range(self.spec.min_seconds, self.spec.max_seconds + 1)],
            resolutions=list(self.spec.usd_per_second),
            max_ref_images=self.spec.max_ref_images,
            kinds=kinds,
            native_audio=self.spec.native_audio,
            usd_per_second=self.spec.usd_per_second,
        )

    def available(self) -> bool:
        return bool(_api_key())

    def _req(self, url: str, body: dict | None = None) -> dict:
        base = _base_url()
        pb = urllib.parse.urlparse(base)
        pu = urllib.parse.urlparse(url)
        norm_path = posixpath.normpath(pu.path or "/")
        base_path = (pb.path or "").rstrip("/")
        allowed_host = (pu.hostname == pb.hostname) or (
            pb.hostname is not None and pb.hostname.endswith("higgsfield.ai")
            and pu.hostname is not None and (pu.hostname == "higgsfield.ai" or pu.hostname.endswith(".higgsfield.ai"))
        )
        if (pu.scheme != pb.scheme or pu.username or pu.password or not allowed_host
                or (pu.port != pb.port and pu.hostname == pb.hostname)
                or (base_path and not norm_path.startswith(base_path + "/")) or ".." in (pu.path or "").split("/")):
            raise ProviderError(f"unexpected Higgsfield URL: {url[:100]}")
        key = _api_key()
        if not key:
            raise AccountError("set HF_KEY (or HF_CREDENTIALS) to use Higgsfield API")
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
        r.add_header("Authorization", f"Key {key}")
        r.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(r, timeout=120) as resp:
            return json.loads(resp.read())

    def _download(self, url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=300) as resp:
            return resp.read()

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        if not self.available():
            raise AccountError("set HF_KEY (or HF_CREDENTIALS)")
        endpoint, body = build_call(self.spec, req)
        frames = [p for p in (req.first_frame, req.last_frame) if p]
        sent_refs = frames if req.first_frame else req.ref_images[: len(body.get("image_urls", []))]
        cost = self.caps.cost(req.seconds, req.resolution)
        out.parent.mkdir(parents=True, exist_ok=True)
        note_path = sent_path(out)
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note = {
            "provider": self.name,
            "model": endpoint,
            "prompt": body["prompt"],
            "refs": sent_refs,
            "request": {"resolution": req.resolution, "seconds": req.seconds},
            "cost_usd": cost,
        }
        note_path.write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")

        base = _base_url()
        try:
            sub = self._req(f"{base}/{endpoint}", body)
        except Exception as e:
            if _surely_not_accepted(e):
                note_path.unlink(missing_ok=True)
                detail = e.read().decode("utf-8", "replace")[:300] if isinstance(e, urllib.error.HTTPError) else ""
                if isinstance(e, urllib.error.HTTPError) and e.code in {401, 402, 403}:
                    raise AccountError(f"Higgsfield refused the key or balance is empty: {e} {detail}") from e
                if not isinstance(e, urllib.error.HTTPError) or e.code == 429:
                    raise AccountError(f"Higgsfield unreachable or rate-limited (nothing charged): {e} {detail}") from e
                raise ProviderError(f"Higgsfield rejected the request: {e} {detail}") from e
            raise ChargedError(
                f"Higgsfield submit unclear ({e!r}); check Higgsfield dashboard before retrying"
            ) from e

        request_id = sub.get("request_id")
        status_url = sub.get("status_url") or (f"{base}/requests/{request_id}/status" if request_id else None)
        if not request_id or not status_url:
            raise ChargedError(f"Higgsfield returned incomplete submission payload: {sub!r}"[:400])

        note["request_id"] = request_id
        note["status_url"] = status_url
        note_path.write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")

        final = self._poll(request_id, status_url, note_path)
        video_url = (final.get("video") or {}).get("url")
        if not video_url:
            raise ChargedError(f"Higgsfield request {request_id} completed without video.url: {final!r}"[:400])

        tmp = out.with_name(f".{out.name}.part")
        try:
            data = self._download(video_url)
            tmp.write_bytes(data)
            os.replace(tmp, out)
        except Exception as e:
            tmp.unlink(missing_ok=True)
            raise ChargedError(
                f"Higgsfield request {request_id} completed but download failed ({e!r}); "
                f"clip is still available on Higgsfield dashboard"
            ) from e

        return VideoResult(
            path=out,
            model=endpoint,
            seconds=req.seconds,
            cost_usd=cost,
            raw={"request_id": request_id, "status_url": status_url},
            sent_prompt=body["prompt"],
            sent_refs=sent_refs,
        )

    def _poll(self, request_id: str, status_url: str, note_path: Path) -> dict:
        deadline = time.time() + WAIT_SECONDS
        errors = 0
        while True:
            try:
                st = self._req(status_url)
                errors = 0
            except (OSError, http.client.HTTPException, ValueError) as e:
                errors += 1
                if errors >= POLL_ERROR_LIMIT or time.time() >= deadline:
                    raise ChargedError(
                        f"Higgsfield request {request_id} polling failed ({e!r}); check dashboard"
                    ) from e
                time.sleep(POLL_SECONDS)
                continue

            status = str(st.get("status", "")).lower()
            if status == "completed":
                return st
            if status in {"failed", "nsfw", "canceled", "cancelled"}:
                note_path.unlink(missing_ok=True)
                err = st.get("error") or status
                raise ProviderError(f"Higgsfield request {request_id} {status} (not charged): {err}"[:400])
            if time.time() >= deadline:
                raise ChargedError(
                    f"Higgsfield request {request_id} timed out while {status or 'running'}; check dashboard"
                )
            time.sleep(POLL_SECONDS)
