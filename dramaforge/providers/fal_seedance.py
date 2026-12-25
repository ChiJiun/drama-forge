"""Seedance 2.0 reference-to-video on fal.ai (needs FAL_KEY).

Used as the "hard shot" fallback: big motion, complex camera moves, up to 9
reference images (@Image1..@Image9), 4-15 s, 9:16, 480p-4k. Billing is per video
token (about US$0.014 per 1k tokens at 480p-1080p without video references); we
log the token count fal returns when it returns one and leave the dollar figure to
the project's `prices` override.

Pure stdlib (urllib); reference images are sent as data URIs.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import time
import urllib.request
from pathlib import Path

from .base import Capabilities, ProviderError, VideoRequest, VideoResult, env

QUEUE = "https://queue.fal.run"


def _data_uri(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(path).read_bytes()).decode()


class FalSeedanceVideo:
    name = "seedance-fal"
    model = env("FAL_SEEDANCE_ENDPOINT") or "bytedance/seedance-2.0/reference-to-video"
    caps = Capabilities(
        durations=[float(x) for x in range(4, 16)],
        resolutions=["480p", "720p", "1080p", "4k"],
        max_ref_images=9,
        kinds={"ref2v", "i2v", "t2v"},
        native_audio=True,
        usd_per_second={},  # token-billed; set "seedance-fal:720p" in project.json prices
    )

    def available(self) -> bool:
        return bool(env("FAL_KEY"))

    def _req(self, url: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
        r.add_header("Authorization", f"Key {env('FAL_KEY')}")
        r.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(r, timeout=120) as resp:
            return json.loads(resp.read())

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        if not self.available():
            raise ProviderError("set FAL_KEY")
        images = []
        if req.first_frame:
            images.append(req.first_frame)
        images += req.ref_images
        images = images[: self.caps.max_ref_images]
        if not images:
            raise ProviderError("Seedance reference-to-video needs at least one image")
        tags = " ".join(f"@Image{i}" for i in range(1, len(images) + 1))
        body = {
            "prompt": f"{req.prompt} References: {tags}.",
            "image_urls": [_data_uri(p) for p in images],
            "duration": str(int(round(req.seconds))),
            "aspect_ratio": req.aspect_ratio,
            "resolution": req.resolution,
            "generate_audio": req.want_audio,
        }
        sub = self._req(f"{QUEUE}/{self.model}", body)
        status_url, response_url = sub["status_url"], sub["response_url"]
        deadline = time.time() + 15 * 60
        while time.time() < deadline:
            st = self._req(status_url)
            if st.get("status") == "COMPLETED":
                break
            if st.get("status") in {"FAILED", "ERROR"}:
                raise ProviderError(f"fal job failed: {st}")
            time.sleep(5)
        else:
            raise ProviderError("fal job timed out")
        res = self._req(response_url)
        url = res["video"]["url"]
        with urllib.request.urlopen(url, timeout=300) as resp:
            out.write_bytes(resp.read())
        return VideoResult(path=out, model=self.model, seconds=req.seconds, cost_usd=None,
                           raw={"request_id": sub.get("request_id"), "seed": res.get("seed")})
