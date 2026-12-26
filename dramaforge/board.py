"""Storyboard review page (Flova's storyboard view): one self-contained HTML file.

For each shot: a thumbnail (middle of the selected take, else first frame, else the
location plate), timing, framing, action, lines, chosen provider, review notes and
take count. Thumbnails are embedded as base64 so the file can be sent or opened
anywhere without the project folder.
"""
from __future__ import annotations

import base64
import html
import json
import tempfile
from pathlib import Path

from .generate import existing_takes
from .lint import lint_episode
from .media import MediaError, extract_frame, run
from .project import Project
from .router import choose
from .schema import Episode, validate_episode


def _thumb(src: Path, t: float | None) -> str | None:
    with tempfile.TemporaryDirectory() as td:
        frame = Path(td) / "f.png"
        out = Path(td) / "t.jpg"
        try:
            if src.suffix.lower() in {".mp4", ".mov", ".webm"}:
                extract_frame(src, t or 0.0, frame)
            else:
                frame = src
            run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(frame), "-vf", "scale=180:-2",
                 "-q:v", "5", str(out)])
        except (MediaError, OSError):
            return None
        return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()


def build_board(project: Project, ep: Episode) -> Path:
    b = project.bible
    rows = []
    t = 0.0
    total_cost = 0.0
    for s in ep.shots:
        img = None
        if s.selected_take:
            img = _thumb(project.resolve(s.selected_take), s.trim_start + s.duration / 2)
        elif s.first_frame and project.resolve(s.first_frame).exists():
            img = _thumb(project.resolve(s.first_frame), None)
        else:
            plates = [project.resolve(r) for r in b.location(s.location).ref_images]
            plates = [p for p in plates if p.exists()]
            if plates:
                img = _thumb(plates[0], None)
        takes = existing_takes(project, ep.number, s)
        review = []
        if s.selected_take:
            side = project.resolve(s.selected_take).with_suffix(".json")
            if side.exists():
                meta = json.loads(side.read_text(encoding="utf-8"))
                review = meta.get("review", []) + [f"warn: {w}" for w in meta.get("warnings", [])]
        ch = choose(project, ep.number, s, project.config.draft_resolution)
        total_cost += ch.est_cost or 0.0
        lines = "".join(
            f"<li><b>{html.escape('旁白' if ln.speaker == 'narrator' else b.character(ln.speaker).name)}</b>"
            f" <span class=m>{ln.mode}</span> {html.escape(ln.text)}</li>" for ln in s.lines)
        who = "、".join(b.character(c).name for c in s.characters)
        rows.append(f"""
<tr><td class=img>{f'<img src="{img}">' if img else '<div class=ph>no image</div>'}</td>
<td><div class=id>{s.id}</div><div>{t:05.1f}s → {t + s.duration:05.1f}s</div><div><b>{s.duration}s</b> · {s.size}</div>
<div class=m>{html.escape(s.kind)}{' ← ' + s.continue_from if s.continue_from else ''}</div></td>
<td><div>{html.escape(b.location(s.location).name)}{' · ' + html.escape(who) if who else ''}</div>
<div class=act>{html.escape(s.action)}</div>{f'<div class=act><b>文字：{html.escape(s.notes)}</b></div>' if s.kind == "still" else ""}<div class=m>{html.escape(s.camera)}{' · 音：' + html.escape(s.sfx) if s.sfx else ''}</div>
<ul>{lines}</ul></td>
<td><div>{ch.provider or '—'}</div><div class=m>{len(takes)} takes</div>
<div class=m>{'✔ ' + Path(s.selected_take).stem if s.selected_take else '未選'}</div>
{''.join(f'<div class=warn>{html.escape(r)}</div>' for r in review)}</td></tr>""")
        t += s.duration
    cast = []
    for name, it in [("角色", c) for c in b.characters] + [("場景", x) for x in b.locations]:
        src = next((p for r in it.ref_images if (p := project.resolve(r)).exists()), None)
        img = _thumb(src, None) if src else None
        cast.append(f"<div class=card>{f'<img src={chr(34)}{img}{chr(34)}>' if img else '<div class=none>還沒有圖</div>'}"
                    f"<b>{name}：{html.escape(it.name)}</b><div class=m>{html.escape(it.description)}</div></div>")
    probs = validate_episode(ep, b, project.config.spec) + lint_episode(project, ep)
    spec = project.config.spec
    ok = spec.min_seconds <= ep.duration <= spec.max_seconds
    page = f"""<!DOCTYPE html><html lang="zh-Hant"><meta charset="utf-8">
<title>{html.escape(project.config.title)} 第{ep.number}集 分鏡</title>
<style>
body{{font-family:system-ui,"Noto Sans TC",sans-serif;margin:24px;color:#222}}
table{{border-collapse:collapse;width:100%}}td{{border-top:1px solid #ddd;padding:8px;vertical-align:top;font-size:14px}}
td.img{{width:190px}}img{{width:180px;border-radius:6px}}.ph{{width:180px;height:320px;background:#eee;display:flex;align-items:center;justify-content:center;color:#999}}
.id{{font-size:20px;font-weight:700}}.m{{color:#777;font-size:12px}}.act{{margin:4px 0}}.warn{{color:#b45309;font-size:12px}}
.cast{{display:flex;flex-wrap:wrap;gap:16px;margin:16px 0}}.card{{width:180px;font-size:14px}}.none{{color:#999;padding:24px 0}}
ul{{margin:4px 0;padding-left:18px}}.bad{{color:#b91c1c}}.good{{color:#15803d}}
</style>
<h1>{html.escape(project.config.title)}・第 {ep.number} 集〈{html.escape(ep.title)}〉</h1>
<p>{len(ep.shots)} 鏡 · 總長 <b class={'good' if ok else 'bad'}>{ep.duration:.1f} 秒</b>（規定 {spec.min_seconds:.0f}–{spec.max_seconds:.0f}）
 · 草稿估價 US${total_cost:.2f}（{project.config.draft_resolution}，每鏡 1 次）</p>
{('<h3>要注意</h3><ul>' + ''.join(f'<li class=warn>{html.escape(p)}</li>' for p in probs) + '</ul>') if probs else ''}
<div class=cast>{''.join(cast)}</div>
<table>{''.join(rows)}</table></html>"""
    out = project.p("out", f"ep{ep.number:02d}_board.html")
    out.write_text(page, encoding="utf-8")
    return out
