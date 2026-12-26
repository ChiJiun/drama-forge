"""ElevenLabs TTS (needs ELEVENLABS_API_KEY). Writes 24 kHz mono WAV.

`voice` is an ElevenLabs voice_id. Pick Mandarin voices by ear first: the contest
scores voice consistency, so each character keeps one voice for the whole series.
Check the plan's licence allows commercial/public use before the final render.
"""
from __future__ import annotations

import json
import urllib.request
import wave
from pathlib import Path

from .base import ProviderError, TTSRequest, env


class ElevenLabsTTS:
    name = "elevenlabs"
    paid = True
    model = env("ELEVENLABS_MODEL") or "eleven_multilingual_v2"

    def available(self) -> bool:
        return bool(env("ELEVENLABS_API_KEY"))

    def synthesize(self, req: TTSRequest, out: Path) -> Path:
        if not self.available():
            raise ProviderError("set ELEVENLABS_API_KEY")
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{req.voice}?output_format=pcm_24000"
        body = {"text": req.text, "model_id": self.model}
        r = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
        r.add_header("xi-api-key", env("ELEVENLABS_API_KEY") or "")
        r.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(r, timeout=120) as resp:
            pcm = resp.read()
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm)
        return out
