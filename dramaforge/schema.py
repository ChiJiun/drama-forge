"""Data model for a drama project.

Everything is plain JSON on disk so an agent (or a human) can read and edit it,
and so the whole project folder doubles as the contest's "process file" archive.

Files:
  project.json               ProjectConfig  (spec, provider policy, price table)
  bible.json                 Bible          (characters, locations, style)
  episodes/epXX.shots.json   Episode        (ordered shots)

Validation is hand-written (stdlib only) so the prototype runs without installs.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SHOT_SIZES = {"ECU", "CU", "MCU", "MS", "MLS", "LS", "ELS", "OTS", "POV", "INSERT"}
SHOT_KINDS = {"t2v", "i2v", "ref2v", "frames2v", "extend", "still"}
COLOR_GRADES = {"none", "film_neutral", "cinema_warm", "cinema_cool", "noir_teal"}


class SchemaError(ValueError):
    pass


# --------------------------------------------------------------------------- spec
@dataclass
class OutputSpec:
    width: int = 1080
    height: int = 1920
    fps: int = 24
    min_seconds: float = 81.0
    max_seconds: float = 99.0
    target_seconds: float = 90.0
    video_codec: str = "libx264"
    crf: int = 18
    preset: str = "slow"  # x264 preset for the final encode ("veryfast" for quick previews)
    audio_bitrate: str = "192k"
    subtitle_font: str = "Noto Sans TC"
    subtitle_font_size: int = 62
    subtitle_margin_v: int = 240  # px from bottom: safe bottom zone without covering actor hands/chest
    subtitle_highlight: bool = True  # highlight key numbers/amounts in warm gold on Dialogue cues
    vo_reverb: bool = False  # subtle celestial/hall reverb on VO track (great for system voices)
    color_grade: str = "none"  # global cinema grade preset applied before subtitles
    lut_file: str | None = None  # optional relative path to a .cube 3D LUT
    film_grain: int = 0  # subtle 35mm grain (0=off; 3-5 unifies AI shots without muddying detail)


@dataclass
class ProjectConfig:
    title: str
    language: str = "zh-Hant"
    spec: OutputSpec = field(default_factory=OutputSpec)
    # The first entry is the workflow in use, the rest are on standby (`dramaforge workflow`
    # switches); there is no automatic fallback. A shot can pin its own `provider`.
    # Default: Google Flow web app on the user's subscription credits (hand-off cards).
    video_providers: list[str] = field(default_factory=lambda: ["flow"])
    image_providers: list[str] = field(default_factory=lambda: ["flow"])
    tts_providers: list[str] = field(default_factory=lambda: ["mock"])
    route_strategy: str = "order"  # "order" | "cheapest"
    # Generation quality for takes vs. the final pick (e.g. 360p drafts, 720p finals)
    draft_resolution: str = "360p"
    final_resolution: str = "360p"  # Flow: generate at 360p (1 credit/s), then free upscale to 1080p
    takes_per_shot: int = 1
    auto_retry: int = 1  # extra generations when a take fails the automatic review
    expected_retries: float = 1.0  # extra generations per shot assumed by `plan` (re-rolls for quality)
    account: str = ""  # label of the Flow / Gemini app account in use, e.g. "帳號A"; not a login
    flow_credits_available: int | None = None  # credits you can spend before the deadline
    flow_upscale: str | None = "1080p"  # free Flow upscale for picked takes (<=10 s); None = ffmpeg only
    budget_usd: float | None = None
    # Stops of `next` on the way to the finished episode (`import` turns them on)
    confirm_storyboard: bool = False  # the user looks at the board before clips are generated
    visual_review: bool = False  # someone looks at frames of every picked take before `build`
    confirm_final: bool = False  # the user watches and listens to the finished episode
    # USD per second (video) / per image / per 1k chars (tts); used for cost estimates
    prices: dict[str, float] = field(default_factory=dict)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "ProjectConfig":
        d = dict(d)
        spec = OutputSpec(**d.pop("spec", {}))
        return ProjectConfig(spec=spec, **d)


# --------------------------------------------------------------------------- bible
@dataclass
class Character:
    id: str
    name: str
    # Fixed description block. Pasted verbatim into every prompt that features the
    # character; never paraphrase it per shot (this is what keeps identity stable).
    description: str
    ref_images: list[str] = field(default_factory=list)  # paths relative to project
    voice: dict[str, Any] = field(default_factory=dict)  # {"provider":..,"voice":..,"style":..}
    show_face: bool = True
    # Optional base character id (e.g. "c07") whose ref sheet locks the face when this
    # entry is an outfit/age variant of the same person.
    base_character: str | None = None
    # Performance/speaking manner kept separate from visual appearance so character sheets
    # and silent shots are not polluted by personality cues.
    personality: str = ""
    # Verbatim continuity-lock tokens (e.g. ["左耳銀色小耳釘", "深灰藍棉外套"]) injected into
    # every shot featuring this character so key props/wardrobe details never drift.
    lock_tokens: list[str] = field(default_factory=list)


@dataclass
class Location:
    id: str
    name: str
    description: str
    ref_images: list[str] = field(default_factory=list)
    ambience: str | None = None  # relative audio path or "room:indoor|office|wind|hum|city"
    ambience_gain_db: float = -28.0  # low-level continuous room tone to prevent dead silence
    # Default ambient background motion for moving shots in this location (prevents frozen backdrop look).
    env_motion: str = ""


@dataclass
class Bible:
    style: str  # global look: lens, grade, lighting, era. Appended to every prompt.
    negative: str = ""  # things to avoid (watermarks, text, logos...), appended as text
    # words that must never reach a prompt (real brands, real people...) -- checked by validate
    banned_terms: list[str] = field(default_factory=list)
    characters: list[Character] = field(default_factory=list)
    locations: list[Location] = field(default_factory=list)

    def character(self, cid: str) -> Character:
        for c in self.characters:
            if c.id == cid:
                return c
        raise SchemaError(f"unknown character id: {cid}")

    def location(self, lid: str) -> Location:
        for loc in self.locations:
            if loc.id == lid:
                return loc
        raise SchemaError(f"unknown location id: {lid}")

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Bible":
        return Bible(
            style=d["style"],
            negative=d.get("negative", ""),
            banned_terms=d.get("banned_terms", []),
            characters=[Character(**c) for c in d.get("characters", [])],
            locations=[Location(**loc) for loc in d.get("locations", [])],
        )


# --------------------------------------------------------------------------- shots
@dataclass
class Line:
    """One subtitle/voice line inside a shot."""
    speaker: str  # character id, or "narrator"
    text: str  # Traditional Chinese, as it should appear on screen
    start: float = 0.0  # seconds from the start of the shot
    # "vo" = synthesize with TTS and lay over picture (no lip-sync needed)
    # "native" = keep the video model's own dialogue audio, subtitle only
    # "caption" = on-screen text only (e.g. a written rule), no voice
    mode: str = "vo"
    style: str = ""  # delivery hint for TTS, e.g. "whisper, nervous"
    spoken_text: str = ""  # optional pronunciation override for video/TTS; subtitles still show `text`


@dataclass
class SfxCue:
    """One post-production sound effect overlaid on a shot."""
    sound: str  # "preset:ding" | "preset:buzz" | ... or relative path to audio file
    start: float = 0.0  # seconds from the start of the shot
    gain_db: float = -6.0


@dataclass
class HudOverlay:
    """Animated on-screen HUD / notification banner overlaid directly onto a moving shot."""
    lines: list[str]  # e.g. ["台灣伺服器", "陳志哲・家庭負債 230 萬", "地獄級"] or ["智力:92", "努力:98"]
    style: str = "alert"  # "alert" | "reward" | "stat" | "toast" | "badge"
    start: float = 0.2  # seconds from the start of the shot
    duration: float = 2.4  # seconds visible on screen
    position: str = "top"  # "top" | "upper" | "center"


@dataclass
class BgmSegment:
    """One BGM section spanning a contiguous range of shots (use file='silence' for a drop)."""
    file: str  # relative audio path, or "silence" for a dramatic music stop
    start_shot: str  # shot id where this segment begins
    end_shot: str | None = None  # inclusive end shot id (None = until next segment / episode end)
    gain_db: float | None = None  # None = inherit Episode.bgm_gain_db
    fade_in: float = 0.6
    fade_out: float = 0.8


@dataclass
class Shot:
    id: str  # e.g. "S03"
    duration: float  # seconds this shot occupies in the edit
    size: str  # SHOT_SIZES
    action: str  # what happens on screen (English or Chinese; prompt text)
    location: str  # location id
    characters: list[str] = field(default_factory=list)
    camera: str = ""  # movement / lens, e.g. "slow push-in, 35mm"
    kind: str = "ref2v"  # SHOT_KINDS
    gen_seconds: float | None = None  # how long to generate (>= duration); default = provider min that fits
    first_frame: str | None = None  # path to a still to start from
    last_frame: str | None = None
    lines: list[Line] = field(default_factory=list)
    sfx: str = ""  # ambience / sound cue for the video model
    sfx_cues: list[SfxCue] = field(default_factory=list)  # post-production overlaid SFX
    hud_overlays: list[HudOverlay] = field(default_factory=list)  # animated HUD banners overlaid on video
    keep_native_audio: bool = True  # mix the model's ambience under VO
    provider: str | None = None  # pin a provider for this shot
    resolution: str | None = None  # optional per-shot resolution override (e.g. "720p" for hero shots)
    # Continuity: start this shot from the frame where `continue_from` is cut.
    # The pipeline extracts that frame from the earlier shot's selected take and
    # uses it as first_frame, so action/lighting/wardrobe carry across the cut.
    continue_from: str | None = None
    # Override the location's default plate for this shot: "none" omits the plate (useful
    # for overhead/tight shots where a frontal plate locks the backdrop), or a relative path
    # to an angle-specific plate (e.g. "refs/l01_topdown.png").
    location_plate: str | None = None
    # Per-shot background motion override: None = inherit Location.env_motion, "none" = intentionally still.
    env_motion: str | None = None
    j_cut: float = 0.0  # seconds this shot's VO leads before the visual cut (e.g. 0.25-0.4)
    l_cut: float = 0.0  # seconds this shot's native audio trails past the visual cut into the next shot
    notes: str = ""
    # filled by the pipeline
    selected_take: str | None = None
    trim_start: float = 0.0

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Shot":
        d = dict(d)
        lines = [Line(**ln) for ln in d.pop("lines", [])]
        sfx_cues = [SfxCue(**c) for c in d.pop("sfx_cues", [])]
        hud_overlays = [HudOverlay(**h) for h in d.pop("hud_overlays", [])]
        return Shot(lines=lines, sfx_cues=sfx_cues, hud_overlays=hud_overlays, **d)


@dataclass
class Episode:
    number: int
    title: str
    shots: list[Shot]
    bgm: str | None = None  # path to a licensed / AI music file
    bgm_gain_db: float = -18.0
    bgm_segments: list[BgmSegment] = field(default_factory=list)  # optional multi-scene BGM switches

    @property
    def duration(self) -> float:
        return round(sum(s.duration for s in self.shots), 3)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Episode":
        return Episode(
            number=d["number"],
            title=d["title"],
            shots=[Shot.from_dict(s) for s in d["shots"]],
            bgm=d.get("bgm"),
            bgm_gain_db=d.get("bgm_gain_db", -18.0),
            bgm_segments=[BgmSegment(**seg) for seg in d.get("bgm_segments", [])],
        )


# --------------------------------------------------------------------------- io
def to_json(obj: Any) -> str:
    return json.dumps(asdict(obj), ensure_ascii=False, indent=2) + "\n"


def load_json(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def validate_episode(ep: Episode, bible: Bible, spec: OutputSpec) -> list[str]:
    """Return a list of human-readable problems (empty list = OK)."""
    problems: list[str] = []
    seen: set[str] = set()
    for s in ep.shots:
        where = f"ep{ep.number:02d}/{s.id}"
        if s.id in seen:
            problems.append(f"{where}: duplicate shot id")
        seen.add(s.id)
        if s.size not in SHOT_SIZES:
            problems.append(f"{where}: size {s.size!r} not in {sorted(SHOT_SIZES)}")
        if s.kind not in SHOT_KINDS:
            problems.append(f"{where}: kind {s.kind!r} not in {sorted(SHOT_KINDS)}")
        if s.duration <= 0:
            problems.append(f"{where}: duration must be > 0")
        if s.gen_seconds is not None and s.gen_seconds < s.duration:
            problems.append(f"{where}: gen_seconds < duration")
        if s.j_cut < 0:
            problems.append(f"{where}: j_cut must be >= 0")
        if s.l_cut < 0:
            problems.append(f"{where}: l_cut must be >= 0")
        try:
            bible.location(s.location)
        except SchemaError as e:
            problems.append(f"{where}: {e}")
        for cid in s.characters:
            try:
                bible.character(cid)
            except SchemaError as e:
                problems.append(f"{where}: {e}")
        if s.continue_from:
            ids = [x.id for x in ep.shots]
            if s.continue_from not in ids:
                problems.append(f"{where}: continue_from {s.continue_from!r} not in episode")
            elif ids.index(s.continue_from) >= ids.index(s.id):
                problems.append(f"{where}: continue_from must point to an earlier shot")
        text = " ".join([s.action, s.camera, s.sfx] + [ln.text for ln in s.lines]).lower()
        for term in bible.banned_terms:
            if term.lower() in text:
                problems.append(f"{where}: banned term {term!r}")
        if s.kind == "frames2v" and not (s.first_frame and s.last_frame):
            problems.append(f"{where}: frames2v needs first_frame and last_frame")
        if s.kind == "i2v" and not s.first_frame:
            problems.append(f"{where}: i2v needs first_frame")
        if s.kind == "still" and not (s.first_frame or re.search(r"^TEXT \S+ \[[^\]]*\] *\S", s.notes, re.M)):
            problems.append(f"{where}: still needs `TEXT T1 [載體/樣式] 內容` in notes, or a first_frame")
        for ln in s.lines:
            if ln.mode not in {"vo", "native", "caption"}:
                problems.append(f"{where}: line mode {ln.mode!r}")
            if ln.start < 0 or ln.start >= s.duration:
                problems.append(f"{where}: line start {ln.start} outside shot")
            if ln.speaker != "narrator":
                try:
                    bible.character(ln.speaker)
                except SchemaError as e:
                    problems.append(f"{where}: {e}")
        for cue in s.sfx_cues:
            if not cue.sound.strip():
                problems.append(f"{where}: sfx_cue sound must not be empty")
            if cue.start < 0 or cue.start >= s.duration:
                problems.append(f"{where}: sfx_cue start {cue.start} outside shot")
    ids = [x.id for x in ep.shots]
    for seg in ep.bgm_segments:
        if seg.start_shot not in ids:
            problems.append(f"ep{ep.number:02d}: bgm_segment start_shot {seg.start_shot!r} not in episode")
        elif seg.end_shot is not None:
            if seg.end_shot not in ids:
                problems.append(f"ep{ep.number:02d}: bgm_segment end_shot {seg.end_shot!r} not in episode")
            elif ids.index(seg.end_shot) < ids.index(seg.start_shot):
                problems.append(f"ep{ep.number:02d}: bgm_segment end_shot {seg.end_shot!r} before start_shot {seg.start_shot!r}")
    if spec.color_grade not in COLOR_GRADES:
        problems.append(f"spec: color_grade {spec.color_grade!r} not in {sorted(COLOR_GRADES)}")
    if not (0 <= spec.film_grain <= 20):
        problems.append(f"spec: film_grain {spec.film_grain} must be between 0 and 20")
    d = ep.duration
    if not (spec.min_seconds <= d <= spec.max_seconds):
        problems.append(
            f"ep{ep.number:02d}: total {d:.1f}s outside {spec.min_seconds}-{spec.max_seconds}s"
        )
    return problems
