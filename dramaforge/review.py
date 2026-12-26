"""Looking at takes, and the user's go-aheads.

`review_take` (generate.py) catches what a program can measure. Garbled writing, wrong faces,
extra fingers and logos need eyes: `sheet` puts frames of a take above the reference images it
has to match, in one picture an agent or a person can look at, and `record_look` keeps the
verdict. A failed take is unpicked, so the next `gen` makes a new one.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path

from .generate import _continuity_path
from .media import extract_frame, run
from .project import Project
from .prompts import build_request
from .schema import Episode, SchemaError, Shot, load_json

FRAME_W, FRAME_H, REF_H, MAX_FRAMES = 360, 640, 400, 5


def _name(n: int, shot: Shot) -> str:
    """The upscaled copy of a take (t01_1080p) is the same take."""
    return f"ep{n:02d}_{shot.id}_{Path(shot.selected_take).stem.split('_')[0]}"


def _look_file(project: Project, n: int, shot: Shot) -> Path:
    return project.p("log", "reviews", _name(n, shot) + ".json")


def _wanted(project: Project, n: int, shot: Shot) -> str:
    """Changes when the shot, its characters or its location are described differently, or the shot
    it goes on from has another take."""
    text = build_request(project, n, shot, project.config.draft_resolution).prompt
    if shot.continue_from and (cont := _continuity_path(project, project.load_episode(n), shot)):
        prev = cont[1]  # the shot before was picked again: do the two still join up?
        text += f"|{prev.id} {Path(prev.selected_take).stem.split('_')[0]}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def not_looked_at(project: Project, ep: Episode) -> list[str]:
    """Picked takes without a verdict, or with one from before the shot was described differently."""
    out = []
    for s in ep.shots:
        if s.selected_take:
            f = _look_file(project, ep.number, s)
            if not f.exists() or load_json(f).get("wanted") != _wanted(project, ep.number, s):
                out.append(s.id)
    return out


def _card_request(project: Project, take: str | Path) -> dict | None:
    """The request a text card was made from; None for any other take."""
    side = project.resolve(take).with_suffix(".json")
    meta = load_json(side) if side.exists() else {}
    return {**meta["request"], "review": meta.get("review")} if meta.get("provider") == "textcard" else None


def outdated_cards(project: Project, ep: Episode) -> list[str]:
    """Picked text cards whose writing, picture or length was changed since: remaking them is free."""
    out = []
    for s in ep.shots:
        if s.kind == "still" and s.selected_take and (made := _card_request(project, s.selected_take)):
            now = build_request(project, ep.number, s, "1080p")
            if (made["prompt"], made["first_frame"]) != (now.prompt, now.first_frame) or made["seconds"] < s.duration - 0.05:
                out.append(s.id)
    return out


def refused_cards(project: Project, ep: Episode) -> list[str]:
    """Unpicked text cards that failed the look and would come out exactly the same again."""
    out = []
    for s in ep.shots:
        if s.kind != "still" or s.selected_take:
            continue
        now = build_request(project, ep.number, s, "1080p")
        for f in project.takes_dir(ep.number, s.id).glob("t*.json"):
            made = _card_request(project, f)
            if made and made["review"] and (made["prompt"], made["first_frame"]) == (now.prompt, now.first_frame):
                out.append(s.id)
                break
    return out


def failed_looks(project: Project, n: int, shot: Shot) -> int:
    files = project.p("log", "reviews").glob(f"ep{n:02d}_{shot.id}_t*.json")
    return sum(load_json(f)["verdict"] == "fail" for f in files)


def frame_times(shot: Shot) -> list[float]:
    """Start, middle, end, and just after each line starts, within the part the edit uses."""
    d = shot.duration
    times = {0.1, d / 2, d - 0.15, *(ln.start + 0.4 for ln in shot.lines)}
    keep = sorted(t for t in times if 0 <= t < d)
    while len(keep) > MAX_FRAMES:  # drop the one closest to its neighbour, never the first or last
        i = min(range(1, len(keep) - 1), key=lambda i: keep[i + 1] - keep[i - 1])
        keep.pop(i)
    return [shot.trim_start + t for t in keep]


def sheet(project: Project, ep: Episode, shot: Shot) -> Path:
    b = project.bible
    refs = [r for cid in shot.characters for r in b.character(cid).ref_images] + b.location(shot.location).ref_images
    refs = [p for r in refs if (p := project.resolve(r)).exists()][:4]
    out = project.p("log", "reviews", _name(ep.number, shot) + ".jpg")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        take = project.resolve(shot.selected_take)
        frames = [extract_frame(take, t, Path(td) / f"{i}.png") for i, t in enumerate(frame_times(shot))]
        width = FRAME_W * max(len(frames), 4)
        chains = [f"[{i}:v]scale={FRAME_W}:{FRAME_H}:force_original_aspect_ratio=decrease,"
                  f"pad={FRAME_W}:{FRAME_H}:-1:-1,setsar=1,format=yuv420p[f{i}]" for i in range(len(frames))]
        chains.append("".join(f"[f{i}]" for i in range(len(frames)))
                      + f"hstack=inputs={len(frames)},pad={width}:{FRAME_H}:0:0[top]")
        if refs:
            each = width // len(refs)
            chains += [f"[{len(frames) + i}:v]scale={each}:{REF_H}:force_original_aspect_ratio=decrease,"
                       f"pad={each}:{REF_H}:-1:-1,setsar=1,format=yuv420p[r{i}]" for i in range(len(refs))]
            row = "".join(f"[r{i}]" for i in range(len(refs)))
            row += f"hstack=inputs={len(refs)}" if len(refs) > 1 else "null"
            chains += [f"{row},pad={width}:{REF_H}:0:0[low]", "[top][low]vstack[v]"]
        else:
            chains.append("[top]null[v]")
        cmd = ["ffmpeg", "-y", "-loglevel", "error"]
        for f in [*frames, *refs]:
            cmd += ["-i", str(f)]
        run([*cmd, "-filter_complex", ";".join(chains), "-map", "[v]", "-frames:v", "1", "-q:v", "3", str(out)])
    return out


def expected(project: Project, shot: Shot) -> str:
    """What the frames should show, for whoever looks at them."""
    b = project.bible
    who = "、".join(f"{b.character(c).name}（{b.character(c).description}）" for c in shot.characters) or "無"
    text = f"；文字要一字不差：{shot.notes}" if shot.kind == "still" else "；不該有看得懂或亂碼的字"
    return f"動作：{shot.action or '—'}；人物：{who}{text}"


def record_look(project: Project, ep: Episode, shot: Shot, verdict: str, note: str) -> None:
    if not shot.selected_take:
        raise SchemaError(f"{shot.id} has no selected take to review")
    if verdict == "fail" and not note:
        raise SchemaError("a failed take needs --note saying what is wrong")
    f = _look_file(project, ep.number, shot)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"take": shot.selected_take, "verdict": verdict, "note": note,
                             "wanted": _wanted(project, ep.number, shot),
                             "ts": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")
    if verdict == "pass":
        return
    side = project.resolve(shot.selected_take).with_suffix(".json")
    meta = load_json(side) if side.exists() else {}
    meta["review"] = (meta.get("review") or []) + [f"look: {note}"]
    side.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    base = side.with_name(side.stem.split("_")[0] + ".json")
    if base != side and base.exists():  # the original of an upscaled take must not count as good either
        original = load_json(base)
        original["review"] = (original.get("review") or []) + [f"look: {note}"]
        base.write_text(json.dumps(original, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    shot.selected_take, shot.trim_start = None, 0.0
    project.save_episode(ep)


# --------------------------------------------------------------------- go-aheads
def _final_mark(project: Project, n: int) -> str:
    st = project.p("out", f"ep{n:02d}_final.mp4").stat()
    return f"{st.st_size}-{st.st_mtime_ns}"


def approve(project: Project, n: int, what: str) -> None:
    if what == "final" and not project.p("out", f"ep{n:02d}_final.mp4").exists():
        raise SchemaError(f"ep{n:02d} is not built yet")
    f = project.p("log", "approvals.json")
    data = load_json(f) if f.exists() else {}
    data.setdefault(f"ep{n:02d}", {})[what] = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "file": _final_mark(project, n) if what == "final" else None}
    f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def approved(project: Project, n: int, what: str) -> bool:
    """A finished episode that was built again has to be watched again."""
    f = project.p("log", "approvals.json")
    mark = (load_json(f) if f.exists() else {}).get(f"ep{n:02d}", {}).get(what)
    return mark is not None and (what != "final" or mark["file"] == _final_mark(project, n))
