"""Google Flow hand-off status: pending cards, inbox matches, one batch sheet.

`dramaforge flow PROJECT` writes handoff/BATCH.md with every pending card in shot
order, so a browser agent (or you) can work through a whole episode in one Flow
session, and lists inbox files that don't match any card (usually a typo in the
file name).
"""
from __future__ import annotations

import json
from pathlib import Path

from .project import Project

VIDEO_EXT = {".mp4", ".mov", ".webm"}


def _take_exists(project: Project, card: dict) -> bool:
    # card name: epNN_SHOT_tNN
    name = card["card"]
    ep, rest = name.split("_", 1)
    shot, take = rest.rsplit("_", 1)
    d = project.p("takes", ep, shot)
    return any((d / f"{take}{ext}").exists() for ext in VIDEO_EXT)


def flow_status(project: Project) -> dict:
    h = project.p("handoff")
    cards = []
    for f in sorted(h.glob("ep*_*.json")):
        c = json.loads(f.read_text(encoding="utf-8"))
        c["_done"] = _take_exists(project, c)
        c["_in_inbox"] = any((h / "inbox" / f"{c['card']}{ext}").exists() for ext in VIDEO_EXT)
        cards.append(c)
    names = {c["card"] for c in cards}
    stray = [p.name for p in sorted((h / "inbox").glob("*")) if p.suffix.lower() in VIDEO_EXT
             and p.stem not in names]
    pending = [c for c in cards if not c["_done"]]
    lines = ["# Google Flow 批次工作表", "",
             f"待生成 {sum(1 for c in pending if not c['_in_inbox'])} 張、已下載待收件 "
             f"{sum(1 for c in pending if c['_in_inbox'])} 張。做完一張就把影片存成指定檔名放進 `handoff/inbox/`，"
             "全部做完執行 `dramaforge gen`。", ""]
    for c in pending:
        if c["_in_inbox"]:
            continue
        s = c["settings"]
        lines += [f"## {c['card']}", "",
                  f"- {s['mode']} · {s['aspect_ratio']} · {s['duration_seconds']} 秒 · {s['resolution']}",
                  *[f"- 附檔（{f['role']}）：`{f['path']}`" for f in c["files"]],
                  f"- 存成：`{c['save_result_as']}`", "", "```", c["prompt"], "```", ""]
    (h / "BATCH.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"cards": cards, "pending": pending, "stray": stray, "batch": h / "BATCH.md"}
