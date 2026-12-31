"""Provider registry.

Add a provider: write a class with `name`, `model`, `caps` (video), `available()`
and `generate()`/`synthesize()`, then register it below.
"""
from __future__ import annotations

from pathlib import Path

from .base import ProviderError
from .edge_tts import EdgeTTS
from .elevenlabs import ElevenLabsTTS
from .f5_tts import F5TTSProvider
from .fal_seedance import VERSIONS as SEEDANCE_VERSIONS
from .fal_seedance import FalSeedanceVideo
from .flow_handoff import HANDOFF, FlowHandoffImage, FlowHandoffVideo, GeminiAppImage, GeminiAppVideo
from .gemini import GeminiImage, GeminiOmniVideo, GeminiTTS
from .mock import MockImage, MockTTS, MockVideo
from .textcard import TextCardVideo


def video_provider(name: str, project_root: Path):
    table = {
        "mock": MockVideo,
        "textcard": TextCardVideo,
        "gemini-omni": GeminiOmniVideo,
        "flow": lambda: FlowHandoffVideo(project_root),
        "gemini-app": lambda: GeminiAppVideo(project_root),
        **{n: (lambda n=n: FalSeedanceVideo(n)) for n in SEEDANCE_VERSIONS},
    }
    if name not in table:
        raise ProviderError(f"unknown video provider {name!r}; known: {sorted(table)}")
    return table[name]()


def image_provider(name: str, project_root: Path | None = None):
    table = {"mock": MockImage, "gemini-image": GeminiImage,
             "flow": lambda: FlowHandoffImage(project_root or Path(".")),
             "gemini-app": lambda: GeminiAppImage(project_root or Path("."))}
    if name not in table:
        raise ProviderError(f"unknown image provider {name!r}; known: {sorted(table)}")
    return table[name]()


def tts_provider(name: str):
    table = {"mock": MockTTS, "edge-tts": EdgeTTS, "f5-tts": F5TTSProvider, "gemini-tts": GeminiTTS, "elevenlabs": ElevenLabsTTS}
    if name not in table:
        raise ProviderError(f"unknown TTS provider {name!r}; known: {sorted(table)}")
    return table[name]()


def workflow_family(name: str) -> list[str]:
    """"seedance" means any Seedance version; every other workflow is one provider name."""
    if name == "seedance":
        return list(SEEDANCE_VERSIONS)
    if name not in VIDEO_PROVIDERS:
        raise ProviderError(f"unknown workflow {name!r}; use seedance or one of {VIDEO_PROVIDERS}")
    return [name]


VIDEO_PROVIDERS = ["mock", "gemini-omni", *SEEDANCE_VERSIONS, "flow", "gemini-app"]
IMAGE_PROVIDERS = ["mock", "gemini-image", "flow", "gemini-app"]
TTS_PROVIDERS = ["mock", "edge-tts", "f5-tts", "gemini-tts", "elevenlabs"]
