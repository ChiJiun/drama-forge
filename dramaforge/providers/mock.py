"""Offline mock providers: ffmpeg-made placeholder clips, stills and tones.

They let the whole pipeline (route -> generate -> review -> TTS -> subtitles ->
assemble -> spec check) run with no API key and no cost, which is how the agent
dry-runs a new episode's timing before spending money.
"""
from __future__ import annotations

import colorsys
import hashlib
from pathlib import Path

from ..media import run
from .base import Capabilities, ImageRequest, TTSRequest, VideoRequest, VideoResult

RES = {"360p": (360, 640), "480p": (480, 854), "720p": (720, 1280), "1080p": (1080, 1920)}


def _color(key: str) -> str:
    h = int(hashlib.md5(key.encode()).hexdigest()[:4], 16) / 0xFFFF
    r, g, b = colorsys.hsv_to_rgb(h, 0.45, 0.35)
    return f"0x{int(r*255):02x}{int(g*255):02x}{int(b*255):02x}"


class MockVideo:
    name = "mock"
    model = "mock-video-1"
    caps = Capabilities(
        durations=[float(x) for x in range(1, 16)],
        resolutions=list(RES),
        max_ref_images=99,
        kinds={"t2v", "i2v", "ref2v", "frames2v", "extend", "still"},
        native_audio=True,
        usd_per_second={k: 0.0 for k in RES},
    )

    def available(self) -> bool:
        return True

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        w, h = RES.get(req.resolution, RES["720p"])
        label = f"EP{req.episode:02d} {req.shot_id}  {req.label}".replace(":", " ")
        run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={_color(req.shot_id + req.prompt)}:s={w}x{h}:r=24:d={req.seconds}",
            "-f", "lavfi", "-i", f"anoisesrc=color=brown:amplitude=0.02:d={req.seconds}:r=48000",
            "-vf", (f"drawtext=text='MOCK':x='mod(t*{w//2}\\,w)':y=h*0.5:fontsize={max(20, w//10)}:fontcolor=white@0.6,drawtext=text='{label}':x=(w-tw)/2:y=h*0.12:fontsize={max(18, w//18)}:fontcolor=white,"
                    f"drawtext=text='%{{pts\\:hms}}':x=(w-tw)/2:y=h*0.2:fontsize={max(14, w//24)}:fontcolor=white@0.7"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out),
        ])
        return VideoResult(path=out, model=self.model, seconds=req.seconds, cost_usd=0.0)


class MockImage:
    name = "mock"
    model = "mock-image-1"

    def available(self) -> bool:
        return True

    def generate(self, req: ImageRequest, out: Path) -> Path:
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", f"color=c={_color(req.prompt)}:s=1080x1920:d=1", "-frames:v", "1", str(out)])
        return out


class MockTTS:
    name = "mock"
    model = "mock-tts-1"
    CHARS_PER_SECOND = 4.5  # typical Mandarin speaking rate

    def available(self) -> bool:
        return True

    def synthesize(self, req: TTSRequest, out: Path) -> Path:
        seconds = max(0.6, len(req.text) / self.CHARS_PER_SECOND)
        freq = 180 + int(hashlib.md5(req.voice.encode()).hexdigest()[:2], 16)
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", f"sine=frequency={freq}:duration={seconds:.2f}:sample_rate=24000",
             "-af", "volume=0.25", "-ac", "1", str(out)])
        return out
