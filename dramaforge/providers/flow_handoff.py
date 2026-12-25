"""Google Flow hand-off provider.

Google Flow (labs.google/flow) has no public API. Two ways to use it from here:

1. API path  -- use `gemini-omni` (same Omni Flash model family, billed per second
   on the Gemini API). Fully automatic.
2. Flow path -- spend the Google AI subscription's Flow credits. This provider
   writes a *job card* per take (prompt, settings, reference files) to
   `handoff/`, and raises NotReady. A browser agent (e.g. Claude in Chrome on the
   user's own, already signed-in Chrome) or the user pastes the card into Flow,
   downloads the result into `handoff/inbox/` with the card's file name, and the
   next `dramaforge gen` ingests it, logs it in the ledger, and moves on.

The job card is deliberately boring JSON + Markdown so any agent can follow it,
and so the card itself is a process file for the contest.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from .base import Capabilities, NotReady, VideoRequest, VideoResult

FLOW_MODEL_LABEL = "Google Flow / Omni Flash 1.2"


class FlowHandoffVideo:
    name = "flow"
    model = FLOW_MODEL_LABEL
    caps = Capabilities(
        durations=[float(x) for x in range(3, 16)],
        resolutions=["720p", "1080p"],
        max_ref_images=6,
        kinds={"t2v", "i2v", "ref2v", "frames2v", "extend"},
        native_audio=True,
        usd_per_second={"720p": 0.0, "1080p": 0.0},  # paid by subscription credits
    )

    def __init__(self, project_root: Path):
        self.root = project_root
        self.handoff = project_root / "handoff"
        self.inbox = self.handoff / "inbox"
        self.inbox.mkdir(parents=True, exist_ok=True)

    def available(self) -> bool:
        return True

    def card_name(self, req: VideoRequest, out: Path) -> str:
        return f"ep{req.episode:02d}_{req.shot_id}_{out.stem}"

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        name = self.card_name(req, out)
        for ext in (".mp4", ".mov", ".webm"):
            got = self.inbox / f"{name}{ext}"
            if got.exists():
                shutil.move(str(got), out.with_suffix(ext))
                return VideoResult(path=out.with_suffix(ext), model=self.model,
                                   seconds=req.seconds, cost_usd=0.0,
                                   raw={"ingested_from": str(got.relative_to(self.root))})
        self._write_card(name, req)
        raise NotReady(f"Flow job card waiting: handoff/{name}.md -> drop result in handoff/inbox/{name}.mp4")

    def _write_card(self, name: str, req: VideoRequest) -> None:
        assets = self.handoff / "assets" / name
        assets.mkdir(parents=True, exist_ok=True)
        files = []
        for role, p in ([("first_frame", req.first_frame), ("last_frame", req.last_frame)]
                        + [("reference", r) for r in req.ref_images]):
            if p and Path(p).exists():
                dst = assets / f"{role}_{Path(p).name}"
                shutil.copy2(p, dst)
                files.append({"role": role, "path": str(dst.relative_to(self.root))})
        card = {
            "card": name,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tool": "Google Flow",
            "model": "Omni Flash 1.2",
            "settings": {"aspect_ratio": req.aspect_ratio, "duration_seconds": int(round(req.seconds)),
                         "resolution": req.resolution, "mode": req.kind},
            "prompt": req.prompt,
            "files": files,
            "save_result_as": f"handoff/inbox/{name}.mp4",
        }
        (self.handoff / f"{name}.json").write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n",
                                                   encoding="utf-8")
        lines = [
            f"# Flow job {name}",
            "",
            f"- Mode: {req.kind}  |  Aspect: {req.aspect_ratio}  |  Length: {int(round(req.seconds))} s  |  Quality: {req.resolution}",
            "- Model: Omni Flash 1.2 (visible watermark off; personal account)",
            "",
            "## Files to attach",
            *[f"- {f['role']}: `{f['path']}`" for f in files],
            "",
            "## Prompt (paste as-is)",
            "",
            "```",
            req.prompt,
            "```",
            "",
            f"Download the result and save it as `handoff/inbox/{name}.mp4`, then run `dramaforge gen`.",
            "Keep the Flow project page: it is the platform-side record of this generation.",
        ]
        (self.handoff / f"{name}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
