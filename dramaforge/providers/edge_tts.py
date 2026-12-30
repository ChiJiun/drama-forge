"""Free Microsoft Edge Neural TTS (Taiwan Mandarin default, zero GPU / zero API key).

Install once: `pip install edge-tts`

Writes a 24 kHz mono WAV via ffmpeg so it drops cleanly into `audio.py` alongside
`elevenlabs` and `gemini-tts`. Defaults to Taiwan Mandarin (`zh-TW-HsiaoChenNeural`),
with convenient aliases (`male` / `yunjhe`, `female` / `hsiaochen`, `hsiaoyu` / `system`)
or any full Edge voice name (e.g. `zh-TW-YunJheNeural`).
"""
from __future__ import annotations

import asyncio
import importlib.util
import re
from pathlib import Path

from ..media import run
from .base import ProviderError, TTSRequest, env

DEFAULT_VOICE = "zh-TW-HsiaoChenNeural"

VOICE_ALIASES: dict[str, str] = {
    "narrator": "zh-TW-HsiaoChenNeural",
    "default": "zh-TW-HsiaoChenNeural",
    "female": "zh-TW-HsiaoChenNeural",
    "hsiaochen": "zh-TW-HsiaoChenNeural",
    "female2": "zh-TW-HsiaoYuNeural",
    "hsiaoyu": "zh-TW-HsiaoYuNeural",
    "system": "zh-TW-HsiaoYuNeural",
    "male": "zh-TW-YunJheNeural",
    "yunjhe": "zh-TW-YunJheNeural",
}

_RATE_RE = re.compile(r"rate\s*=\s*([+-]?\d+%)", re.I)
_PITCH_RE = re.compile(r"pitch\s*=\s*([+-]?\d+Hz)", re.I)


def resolve_voice(voice: str) -> str:
    v = (voice or "").strip()
    if not v:
        return env("EDGE_TTS_VOICE") or DEFAULT_VOICE
    low = v.lower()
    if low in VOICE_ALIASES:
        return VOICE_ALIASES[low]
    if "-" in v:
        return v
    return env("EDGE_TTS_VOICE") or DEFAULT_VOICE


def parse_style(style: str) -> tuple[str, str]:
    """Map Chinese/English delivery cues or explicit `rate=... pitch=...` to Edge TTS prosody."""
    s = (style or "").strip()
    rate = "+0%"
    pitch = "+0Hz"
    if not s:
        return rate, pitch
    if m := _RATE_RE.search(s):
        rate = m.group(1)
    elif any(k in s for k in ("急", "快", "慌", "fast", "urgent")):
        rate = "+10%"
    elif any(k in s for k in ("慢", "低沉", "沉重", "虛弱", "slow", "soft")):
        rate = "-8%"
    if m := _PITCH_RE.search(s):
        pitch = m.group(1)
    elif any(k in s for k in ("激動", "高亢", "驚", "excited")):
        pitch = "+4Hz"
    elif any(k in s for k in ("低沉", "冷", "平靜", "系統", "播報", "calm")):
        pitch = "-2Hz"
    return rate, pitch


class EdgeTTS:
    name = "edge-tts"
    paid = False
    model = "microsoft-edge-neural-zh-TW"

    def available(self) -> bool:
        return importlib.util.find_spec("edge_tts") is not None

    def synthesize(self, req: TTSRequest, out: Path) -> Path:
        if not self.available():
            raise ProviderError("edge-tts is not installed; run: pip install edge-tts")
        import edge_tts

        voice = resolve_voice(req.voice)
        rate, pitch = parse_style(req.style)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp_mp3 = out.with_suffix(".edge_tmp.mp3")

        async def _save() -> None:
            comm = edge_tts.Communicate(req.text, voice=voice, rate=rate, pitch=pitch)
            await comm.save(str(tmp_mp3))

        try:
            try:
                asyncio.run(_save())
            except RuntimeError:
                loop = asyncio.new_event_loop()
                try:
                    loop.run_until_complete(_save())
                finally:
                    loop.close()
            if not tmp_mp3.exists() or tmp_mp3.stat().st_size == 0:
                raise ProviderError("edge-tts produced an empty audio file")
            run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(tmp_mp3),
                "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le",
                str(out),
            ])
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"edge-tts failed: {e}") from e
        finally:
            if tmp_mp3.exists():
                tmp_mp3.unlink()
        return out
