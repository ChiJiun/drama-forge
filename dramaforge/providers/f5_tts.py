"""Free local zero-shot voice cloning via F5-TTS (MIT/Apache, zero API key).

Install once: `pip install f5-tts`

Pass a reference WAV path in `voice` (e.g. `gta/refs/voice_azhe.wav`), with an
optional sibling `.txt` file containing its exact transcript (`voice_azhe.txt`).
Optional pacing in `style`: `speed=1.10` or `rate=+10%`.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from ..media import run
from .base import ProviderError, TTSRequest

_SPEED_RE = re.compile(r"speed\s*=\s*([\d.]+)", re.I)
_RATE_RE = re.compile(r"rate\s*=\s*([+-]?\d+)%", re.I)

_MODEL = None


def _get_model():
    global _MODEL
    if _MODEL is None:
        import soundfile as sf
        import torch
        import torchaudio

        def _sf_load(uri, *args, **kwargs):
            data, sr = sf.read(str(uri), dtype="float32", always_2d=True)
            return torch.from_numpy(data.T.copy()), sr

        torchaudio.load = _sf_load
        from f5_tts.api import F5TTS
        _MODEL = F5TTS(model="F5TTS_v1_Base")
    return _MODEL


def _parse_speed(style: str) -> float:
    s = (style or "").strip()
    if m := _SPEED_RE.search(s):
        return max(0.5, min(2.0, float(m.group(1))))
    if m := _RATE_RE.search(s):
        return max(0.5, min(2.0, 1.0 + int(m.group(1)) / 100.0))
    return 1.0


class F5TTSProvider:
    name = "f5-tts"
    paid = False
    model = "F5TTS_v1_Base"

    def available(self) -> bool:
        return importlib.util.find_spec("f5_tts") is not None

    def synthesize(self, req: TTSRequest, out: Path) -> Path:
        if not self.available():
            raise ProviderError("f5-tts is not installed; run: pip install f5-tts")
        ref_wav = Path((req.voice or "").strip())
        if not ref_wav.exists():
            raise ProviderError(f"f5-tts reference audio not found: {ref_wav}")
        ref_txt_path = ref_wav.with_suffix(".txt")
        ref_text = ref_txt_path.read_text(encoding="utf-8").strip() if ref_txt_path.exists() else ""
        speed = _parse_speed(req.style)

        out.parent.mkdir(parents=True, exist_ok=True)
        raw_wav = out.with_suffix(".f5_tmp.wav")
        try:
            tts = _get_model()
            tts.infer(
                ref_file=str(ref_wav),
                ref_text=ref_text,
                gen_text=req.text,
                file_wave=str(raw_wav),
                speed=speed,
                remove_silence=False,
            )
            if not raw_wav.exists() or raw_wav.stat().st_size == 0:
                raise ProviderError("f5-tts produced an empty audio file")
            run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(raw_wav),
                "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le",
                str(out),
            ])
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"f5-tts failed: {e}") from e
        finally:
            if raw_wav.exists():
                raw_wav.unlink()
        return out
