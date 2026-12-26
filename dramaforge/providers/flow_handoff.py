"""Hand-off providers (video + images): Google Flow and the Gemini app, no API, no per-call charge.

Google Flow (labs.google/flow) has no public API. These providers write a *job
card* per generation to `handoff/` and raise NotReady. A browser agent (e.g.
Claude in Chrome in the user's own, signed-in Chrome) or the user works through
`handoff/BATCH.md`, downloads results, and `dramaforge flow ingest --from
~/Downloads` matches the downloads to the cards (no renaming needed). The next
`dramaforge gen` / `refs` picks them up and logs them.

Credit model (Google Flow Help, read Dec 2026; check Flow's Settings for today's):
  Omni Flash 1.2  360p: 1 credit/s, 720p: 3 credits/s, seconds 11-15 cost double
  Upscale to 720p/1080p: 0 credits for clips up to 10 s
So the cheapest good path is: generate at 360p, pick, then upscale to 1080p free.

Everything a card needs is on this machine, so moving to another Google account or from Flow
to the Gemini app only rewrites the open cards (`dramaforge workflow`); clips already made stay.
Gemini app limits (Gemini Apps Help, read Dec 2026): up to 5 images, 3-10 s (Ultra 15 s),
landscape unless a portrait image is attached.
"""
from __future__ import annotations

import filecmp
import json
import shutil
import time
from dataclasses import replace
from pathlib import Path

from .base import Capabilities, ImageRequest, NotReady, VideoRequest, VideoResult

FLOW_MODEL_LABEL = "Google Flow / Omni Flash 1.2"
VIDEO_EXT = (".mp4", ".mov", ".webm")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")

MODE_HELP = {
    "t2v": "Text to video",
    "ref2v": "Ingredients to video (attach the reference images as ingredients)",
    "i2v": "Frames to video (attach first frame only)",
    "frames2v": "Frames to video (attach first and last frame)",
    "extend": "Extend the previous clip",
}


def account_of(root: Path) -> str:
    """The label of the account in use (project.json `account`); never a login."""
    f = root / "project.json"
    return json.loads(f.read_text(encoding="utf-8")).get("account", "") if f.exists() else ""


def _write_card(root: Path, name: str, card: dict, md_lines: list[str]) -> None:
    h = root / "handoff"
    h.mkdir(parents=True, exist_ok=True)
    card = {"card": name, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "account": account_of(root), **card}
    existing = h / f"{name}.json"
    if existing.exists():  # keep the original creation time so ingest ordering is stable
        card["created"] = json.loads(existing.read_text(encoding="utf-8")).get("created", card["created"])
    existing.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (h / f"{name}.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")


def _copy_assets(root: Path, name: str, items: list[tuple[str, str | None]]) -> list[dict]:
    assets = root / "handoff" / "assets" / name
    assets.mkdir(parents=True, exist_ok=True)
    files = []
    for role, p in items:
        if p and Path(p).exists():
            dst = assets / f"{role}_{Path(p).name}"
            if not dst.exists() or not filecmp.cmp(p, dst, shallow=False):  # the sheet was made again
                shutil.copy2(p, dst)
            files.append({"role": role, "path": dst.relative_to(root).as_posix()})
    return files


def _take_from_inbox(inbox: Path, name: str, exts: tuple[str, ...]) -> Path | None:
    for ext in exts:
        got = inbox / f"{name}{ext}"
        if got.exists():
            return got
    return None


class FlowHandoffVideo:
    name = "flow"
    model = FLOW_MODEL_LABEL
    tool = "Google Flow"
    caps = Capabilities(
        durations=[float(x) for x in range(3, 16)],
        resolutions=["360p", "720p"],
        max_ref_images=6,
        kinds={"t2v", "i2v", "ref2v", "frames2v", "extend"},
        native_audio=True,
        usd_per_second={"360p": 0.0, "720p": 0.0},  # paid by subscription credits
        credits_per_second={"360p": 1.0, "720p": 3.0},
        credits_double_after=10.0,
    )

    def __init__(self, project_root: Path, upscale_to: str | None = "1080p"):
        self.root = project_root
        self.inbox = project_root / "handoff" / "inbox"
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.upscale_to = upscale_to

    def available(self) -> bool:
        return True

    def card_name(self, req: VideoRequest, out: Path) -> str:
        return f"ep{req.episode:02d}_{req.shot_id}_{out.stem}"

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        name = self.card_name(req, out)
        got = _take_from_inbox(self.inbox, name, VIDEO_EXT)
        if got is not None:
            dst = out.with_suffix(got.suffix)
            try:
                shutil.move(str(got), dst)
            except OSError as e:  # file still open: wait, don't fall through to a paid provider
                raise NotReady(f"can't move {got.name} yet ({e}); close it and run `gen` again") from e
            return self.filed(req, dst)
        self._card(name, req)
        raise NotReady(f"{self.tool} card waiting: handoff/{name}.md (see handoff/BATCH.md)")

    def filed(self, req: VideoRequest, out: Path) -> VideoResult:
        """The result for a clip that is in the takes folder already."""
        path = next(p for e in VIDEO_EXT if (p := out.with_suffix(e)).exists())
        f = self.root / "handoff" / f"{self.card_name(req, out)}.json"
        card = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        return VideoResult(path=path, model=self.model, seconds=req.seconds, cost_usd=0.0,
                           sent_prompt=card.get("prompt"),
                           raw={"ingested_from": f"handoff/inbox/{self.card_name(req, out)}{path.suffix}",
                                "account": card.get("account", ""),
                                "flow_credits": self.caps.credits(req.seconds, req.resolution)})

    def prompt_for(self, req: VideoRequest) -> str:
        return req.prompt

    def _card(self, name: str, req: VideoRequest) -> None:
        secs = int(round(req.seconds))
        files = _copy_assets(self.root, name,
                             [("first_frame", req.first_frame), ("last_frame", req.last_frame)]
                             + [("reference", r) for r in req.ref_images])
        credits = self.caps.credits(secs, req.resolution)
        prompt = self.prompt_for(req)
        settings = {"aspect_ratio": req.aspect_ratio, "duration_seconds": secs,
                    "resolution": req.resolution, "mode": req.kind, "credits": credits}
        _write_card(self.root, name, {
            "type": "video", "provider": self.name, "tool": self.tool, "model": self.model,
            "settings": settings, "prompt": prompt, "files": files,
            "save_result_as": f"handoff/inbox/{name}.mp4",
            "replaces": req.replaces, "takes": req.takes,
        }, [
            f"# {self.tool} video {name}",
            "",
            f"- {MODE_HELP.get(req.kind, req.kind)}",
            f"- Model Omni Flash 1.2 · Aspect {req.aspect_ratio} · {secs} s · {req.resolution}"
            + (f" · ≈{credits:.0f} credits" if credits else ""),
            "- Visible watermark off (personal account setting)",
            "",
            "## Attach",
            *([f"- {f['role']}: `{f['path']}`" for f in files] or ["- (nothing)"]),
            *(["", "If this Flow mode won't take ingredients next to a first frame, attach the first frame only."]
              if req.first_frame and req.ref_images else []),
            "",
            "## Prompt (paste as-is)",
            "",
            "```",
            prompt,
            "```",
            "",
            "Download the clip (no upscale yet). `dramaforge flow ingest --from <Downloads>` files it.",
        ])


class GeminiAppVideo(FlowHandoffVideo):
    """The same cards, worked in the Gemini app. It has no ingredient names, so the prompt says who is
    on which image, and the length and the format are asked for in words."""

    name = "gemini-app"
    model = "Gemini app / Omni"
    tool = "Gemini app"
    caps = Capabilities(
        durations=[float(x) for x in range(3, 11)],
        resolutions=["720p"],  # not documented; whatever the app gives is reviewed like any clip
        max_ref_images=5,
        kinds={"t2v", "i2v", "ref2v"},
        native_audio=True,
        usd_per_second={"720p": 0.0},
    )

    def _card(self, name: str, req: VideoRequest) -> None:
        room = self.caps.max_ref_images - bool(req.first_frame)
        super()._card(name, replace(req, ref_images=req.ref_images[:room], ref_labels=req.ref_labels[:room]))

    def prompt_for(self, req: VideoRequest) -> str:
        shown = (["the first frame of the video"] if req.first_frame else []) + req.ref_labels
        who = "".join(f"Image {i} is {label}. " for i, label in enumerate(shown, 1))
        return f"Create a {int(round(req.seconds))}-second vertical {req.aspect_ratio} video. {who}{req.prompt}"


class FlowHandoffImage:
    """Character sheets / location plates / first frames made in Flow's image tool."""

    name = "flow"
    model = "Google Flow / image"
    tool = "Google Flow"

    def __init__(self, project_root: Path):
        self.root = project_root
        self.inbox = project_root / "handoff" / "inbox"
        self.inbox.mkdir(parents=True, exist_ok=True)

    def available(self) -> bool:
        return True

    def generate(self, req: ImageRequest, out: Path) -> Path:
        name = f"img_{out.stem}"
        got = _take_from_inbox(self.inbox, name, IMAGE_EXT)
        if got is not None:
            dst = out.with_suffix(got.suffix) if got.suffix.lower() != out.suffix.lower() else out
            shutil.move(str(got), dst)
            if dst != out:  # keep the path bible.json expects
                from ..media import run
                run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(dst), str(out)])
            return out
        files = _copy_assets(self.root, name, [("reference", r) for r in req.ref_images])
        _write_card(self.root, name, {
            "type": "image", "provider": self.name, "tool": self.tool, "model": "image",
            "settings": {"aspect_ratio": req.aspect_ratio, "mode": "image",
                         "duration_seconds": 0, "resolution": "-", "credits": None},
            "prompt": req.prompt, "files": files,
            "save_result_as": f"handoff/inbox/{name}.png", "target": out.relative_to(self.root).as_posix(),
        }, [
            f"# {self.tool} image {name}",
            "",
            f"- Image · Aspect {req.aspect_ratio} · pick the best of the batch",
            "",
            "## Prompt (paste as-is)",
            "",
            "```",
            req.prompt,
            "```",
        ])
        raise NotReady(f"{self.tool} image card waiting: handoff/{name}.md")


class GeminiAppImage(FlowHandoffImage):
    name = "gemini-app"
    model = "Gemini app / image"
    tool = "Gemini app"


HANDOFF = {"flow": FlowHandoffVideo, "gemini-app": GeminiAppVideo}
