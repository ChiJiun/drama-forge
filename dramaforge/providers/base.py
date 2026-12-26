"""Provider adapter interfaces.

A provider is anything that turns a request into a file on disk: a cloud API
(Gemini Omni Flash, Seedance on fal, ...), a manual/browser hand-off (Google Flow),
or the offline mock used for tests and dry runs.

Each provider declares `Capabilities`; the router uses them to pick the cheapest
provider that can do a shot (duration, refs, first/last frame, 9:16).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class ProviderError(RuntimeError):
    pass


class AccountError(ProviderError):
    """Key refused, balance used up or service out of reach: every other shot would fail too."""


class ChargedError(ProviderError):
    """Sent, and charged as far as anyone can tell, but there is no clip: count the cost and stop the run,
    or a download problem buys every shot of the episode without getting one."""


class NotReady(ProviderError):
    """Raised by hand-off providers when the job was queued but no file exists yet."""


class SubmitUnclear(NotReady):
    """No clear answer to a paid submit: the next shot would most likely end the same way."""


def sent_path(out: Path) -> Path:
    """Note left before a paid request that can't be collected again later. `gen` removes it once the
    ledger has the cost, so a run that is killed while waiting still leaves the money on record."""
    return out.with_name(f".{out.stem}.sent")


def resolution_lines(resolution: str) -> int:
    return 2160 if resolution.lower() == "4k" else int(resolution.rstrip("p"))


@dataclass
class Capabilities:
    durations: list[float]  # allowed generation lengths in seconds (sorted)
    aspect_ratios: list[str] = field(default_factory=lambda: ["9:16"])
    resolutions: list[str] = field(default_factory=lambda: ["720p"])
    max_ref_images: int = 0
    kinds: set[str] = field(default_factory=lambda: {"t2v"})
    native_audio: bool = False
    usd_per_second: dict[str, float] = field(default_factory=dict)  # by resolution
    # subscription credits (Google Flow): per second by resolution; seconds past
    # `credits_double_after` cost double (Flow: 11-15 s of a 15 s Omni clip)
    credits_per_second: dict[str, float] = field(default_factory=dict)
    credits_double_after: float | None = None

    def fit_duration(self, seconds: float) -> float | None:
        for d in self.durations:
            if d + 1e-6 >= seconds:
                return d
        return None

    def fit_resolution(self, resolution: str) -> str | None:
        """The requested resolution, or the next one up this provider has (never lower)."""
        want = resolution_lines(resolution)
        return min((r for r in self.resolutions if resolution_lines(r) >= want), key=resolution_lines, default=None)

    def credits(self, seconds: float, resolution: str) -> float | None:
        rate = self.credits_per_second.get(resolution)
        if rate is None:
            return None
        cut = self.credits_double_after
        if cut is not None and seconds > cut:
            return rate * cut + 2 * rate * (seconds - cut)
        return rate * seconds

    def cost(self, seconds: float, resolution: str) -> float | None:
        rate = self.usd_per_second.get(resolution)
        return None if rate is None else round(rate * seconds, 4)


@dataclass
class VideoRequest:
    episode: int
    shot_id: str
    prompt: str
    seconds: float
    aspect_ratio: str = "9:16"
    resolution: str = "720p"
    kind: str = "t2v"
    ref_images: list[str] = field(default_factory=list)
    ref_labels: list[str] = field(default_factory=list)  # who/what each ref image shows, same order
    first_frame: str | None = None
    last_frame: str | None = None
    want_audio: bool = True
    seed: int | None = None
    label: str = ""
    replaces: str | None = None  # selected take this one is meant to replace (`gen --force`)
    takes: int = 1  # good takes the shot should end up with (Flow cards keep it)


@dataclass
class VideoResult:
    path: Path
    model: str
    seconds: float
    cost_usd: float | None = None
    raw: dict = field(default_factory=dict)
    # what really went out, when the adapter changed or left out part of the request (for the ledger)
    sent_prompt: str | None = None
    sent_refs: list[str] | None = None


@dataclass
class ImageRequest:
    prompt: str
    aspect_ratio: str = "9:16"
    ref_images: list[str] = field(default_factory=list)
    label: str = ""


@dataclass
class TTSRequest:
    text: str
    voice: str
    style: str = ""
    language: str = "zh-TW"


class VideoProvider(Protocol):
    name: str
    model: str
    caps: Capabilities

    def available(self) -> bool: ...
    def generate(self, req: VideoRequest, out: Path) -> VideoResult: ...


class ImageProvider(Protocol):
    name: str
    model: str

    def available(self) -> bool: ...
    def generate(self, req: ImageRequest, out: Path) -> Path: ...


class TTSProvider(Protocol):
    name: str
    model: str

    def available(self) -> bool: ...
    def synthesize(self, req: TTSRequest, out: Path) -> Path: ...  # writes WAV


def env(name: str) -> str | None:
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else None
