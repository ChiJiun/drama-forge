"""Storyboard review page (Flova's storyboard view): one self-contained HTML file.

For each shot: a thumbnail (middle of the selected take, else first frame, else the
location plate, else an inline 9:16 composition wireframe SVG), plain-Chinese shot-size
labels, timing, 90s pacing timeline bar, `env_motion` & `spoken_text` status, lines,
chosen provider, review notes and take count.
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
from .schema import Episode, SchemaError, Shot, validate_episode

SIZE_ZH: dict[str, tuple[str, str]] = {
    "ECU": ("大特寫", "只拍眼睛、嘴唇或手指小細節，情緒最強烈"),
    "CU": ("特寫", "頭肩入鏡，放大單一情緒與金句"),
    "MCU": ("胸上近景", "對話主力鏡位，看清眼神與微表情"),
    "MS": ("腰上中景", "看得到手部動作與兩人互動距離"),
    "MLS": ("膝上中遠景", "帶出前後站位與周圍環境關係"),
    "LS": ("全身遠景", "交代空間尺度、行走移動與懸殊對比"),
    "ELS": ("大遠景", "奇觀開場、俯拍全貌、極端渺小感"),
    "OTS": ("過肩視角", "從一人肩後看另一人，強化對話臨場感"),
    "POV": ("主觀視角", "模擬角色雙眼親眼看到的畫面"),
    "INSERT": ("物件／字卡特寫", "鎖定手機、道具或系統文字介面"),
}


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


def _sketch_svg(shot: Shot, loc_name: str) -> str:
    """Inline 9:16 composition wireframe SVG when no thumbnail image exists yet."""
    w, h = 180, 320
    cx, cy = 90, 125
    r_map = {"ECU": 46, "CU": 36, "MCU": 28, "MS": 22, "MLS": 17, "LS": 13, "ELS": 8}
    r = r_map.get(shot.size, 22)
    if shot.size == "INSERT":
        subj = f'<rect x="42" y="96" width="96" height="64" rx="6" fill="none" stroke="#facc15" stroke-width="2.5"/>'
    else:
        sw = int(r * 1.9)
        subj = (f'<circle cx="{cx}" cy="{cy - 10}" r="{r}" fill="none" stroke="#60a5fa" stroke-width="2.5"/>'
                f'<path d="M {cx - sw} {cy + r + 28} Q {cx} {cy + r - 12} {cx + sw} {cy + r + 28}" '
                f'fill="none" stroke="#60a5fa" stroke-width="2.5"/>')
        if len(shot.characters) >= 2 or shot.size == "OTS":
            cx2 = 42 if shot.size == "OTS" else 136
            r2 = max(7, int(r * 0.72))
            subj += f'<circle cx="{cx2}" cy="{cy + 4}" r="{r2}" fill="none" stroke="#c084fc" stroke-width="2"/>'

    cam = (shot.camera or "").lower()
    arrow = ""
    if any(k in cam for k in ("push-in", "push in", "推")):
        arrow = '<text x="90" y="54" text-anchor="middle" fill="#38bdf8" font-size="11">↘ 推近 ↙</text>'
    elif any(k in cam for k in ("pull-back", "pull back", "拉")):
        arrow = '<text x="90" y="54" text-anchor="middle" fill="#38bdf8" font-size="11">↖ 拉遠 ↗</text>'
    elif any(k in cam for k in ("pan", "tracking", "橫移", "跟拍", "left to right")):
        arrow = '<text x="90" y="54" text-anchor="middle" fill="#38bdf8" font-size="11">───▶ 橫移</text>'
    elif any(k in cam for k in ("tilt up", "上搖")):
        arrow = '<text x="90" y="54" text-anchor="middle" fill="#38bdf8" font-size="11">▲ 上搖</text>'

    safe_y = int(h * (1.0 - 520.0 / 1920.0))  # ~233px
    zh_label = SIZE_ZH.get(shot.size, (shot.size, ""))[0]
    return (
        f'<svg class="sketch" viewBox="0 0 {w} {h}" width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg">'
        f'<rect width="{w}" height="{h}" rx="6" fill="#141824"/>'
        f'<rect width="{w}" height="28" rx="6" fill="#0f172a"/>'
        f'<text x="8" y="18" fill="#f1f5f9" font-size="11" font-weight="700">{html.escape(shot.id)} · {html.escape(zh_label)}</text>'
        f'{arrow}{subj}'
        f'<text x="90" y="216" text-anchor="middle" fill="#94a3b8" font-size="10">{html.escape(loc_name[:14])}</text>'
        f'<rect x="10" y="{safe_y}" width="{w - 20}" height="{h - safe_y - 10}" fill="rgba(239,68,68,0.10)" '
        f'stroke="#ef4444" stroke-width="1.2" stroke-dasharray="4 3"/>'
        f'<text x="90" y="{safe_y + 18}" text-anchor="middle" fill="#fca5a5" font-size="10">字幕安全區（勿放重點）</text>'
        f'</svg>'
    )


def _pacing_bar_html(ep: Episode) -> str:
    if not ep.shots:
        return ""
    total = max(ep.duration, 1e-6)
    blocks = []
    for s in ep.shots:
        pct = (s.duration / total) * 100.0
        if s.kind == "still":
            cls, kind_label = "seg-still", "字卡"
        elif any(ln.mode == "native" for ln in s.lines):
            cls, kind_label = "seg-native", "原生對白"
        elif any(ln.mode == "vo" for ln in s.lines):
            cls, kind_label = "seg-vo", "旁白/VO"
        else:
            cls, kind_label = "seg-act", "純動作"
        hero = " · 720p Hero" if s.resolution == "720p" else ""
        tip = f"{s.id} ({s.duration:.1f}s · {SIZE_ZH.get(s.size, (s.size, ''))[0]} · {kind_label}{hero})"
        blocks.append(
            f'<div class="pseg {cls}" style="width:{pct:.3f}%" title="{html.escape(tip)}">'
            f'<span>{html.escape(s.id)}</span></div>'
        )
    bgm_html = ""
    if ep.bgm_segments:
        ids = [s.id for s in ep.shots]
        idx_map = {sid: i for i, sid in enumerate(ids)}
        bgm_blocks = []
        for i, seg in enumerate(ep.bgm_segments):
            st_i = idx_map.get(seg.start_shot, 0)
            if seg.end_shot and seg.end_shot in idx_map:
                en_i = idx_map[seg.end_shot]
            elif i + 1 < len(ep.bgm_segments) and ep.bgm_segments[i + 1].start_shot in idx_map:
                en_i = max(st_i, idx_map[ep.bgm_segments[i + 1].start_shot] - 1)
            else:
                en_i = len(ep.shots) - 1
            dur = sum(s.duration for s in ep.shots[st_i : en_i + 1])
            pct = (dur / total) * 100.0
            is_sil = (seg.file or "").strip().lower() in {"silence", "none", "off"}
            lbl = "靜音停拍" if is_sil else Path(seg.file).stem
            bgm_blocks.append(
                f'<div class="bseg {"bseg-sil" if is_sil else "bseg-mus"}" style="width:{pct:.3f}%" '
                f'title="{html.escape(seg.start_shot)}–{html.escape(ep.shots[en_i].id)}: {html.escape(lbl)}">'
                f'{html.escape(lbl[:16])}</div>'
            )
        bgm_html = f'<div class="bgmbar">{"".join(bgm_blocks)}</div>'
    return (
        '<div class="pacing">'
        '<div class="pacing-head"><b>整集節奏條（0s → '
        f'{ep.duration:.1f}s）</b>'
        '<span class="legend"><i class="dot seg-native"></i>原生對白 '
        '<i class="dot seg-vo"></i>旁白/VO '
        '<i class="dot seg-act"></i>純動作 '
        '<i class="dot seg-still"></i>靜態字卡</span></div>'
        f'<div class="pbar">{"".join(blocks)}</div>{bgm_html}</div>'
    )


def build_board(project: Project, ep: Episode) -> Path:
    b = project.bible
    char_by_id = {c.id: c for c in b.characters}
    loc_by_id = {x.id: x for x in b.locations}
    rows = []
    t = 0.0
    total_cost = 0.0
    for s in ep.shots:
        loc = loc_by_id.get(s.location)
        loc_name = loc.name if loc else f"[missing:{s.location}]"
        img = None
        if s.selected_take:
            img = _thumb(project.resolve(s.selected_take), s.trim_start + s.duration / 2)
        elif s.first_frame and project.resolve(s.first_frame).exists():
            img = _thumb(project.resolve(s.first_frame), None)
        elif loc is not None:
            plates = [project.resolve(r) for r in loc.ref_images]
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
        res_use = s.resolution or project.config.draft_resolution
        try:
            ch = choose(project, ep.number, s, res_use)
            prov_label = ch.provider or "—"
            total_cost += ch.est_cost or 0.0
        except SchemaError:
            prov_label = "—"

        line_items = []
        for ln in s.lines:
            if ln.speaker == "narrator":
                sp_name = "旁白"
            else:
                sp = char_by_id.get(ln.speaker)
                sp_name = sp.name if sp else f"[missing:{ln.speaker}]"
            spoken_html = (
                f'<div class="spoken">發音引導：{html.escape(ln.spoken_text)}</div>'
                if ln.spoken_text else ""
            )
            line_items.append(
                f'<li><b>{html.escape(sp_name)}</b> <span class="m">{html.escape(ln.mode)}</span> '
                f'{html.escape(ln.text)}{spoken_html}</li>'
            )
        lines = "".join(line_items)
        who = "、".join(char_by_id[c].name if c in char_by_id else f"[missing:{c}]" for c in s.characters)
        zh_name, zh_desc = SIZE_ZH.get(s.size, (s.size, ""))

        raw_env = s.env_motion if s.env_motion is not None else (loc.env_motion if loc else "")
        eff_env = (raw_env or "").strip()
        if s.kind == "still" or s.size == "INSERT" or eff_env.lower() in {"none", "off"}:
            env_badge = ""
        elif eff_env:
            env_badge = f'<div class="env-ok">動態背景：{html.escape(eff_env)}</div>'
        else:
            env_badge = '<div class="env-warn">⚠ 未設背景動態（易變靜止貼圖）</div>'

        hero_badge = '<span class="hero">720p Hero</span>' if s.resolution == "720p" else ""
        thumb_html = f'<img src="{img}">' if img else _sketch_svg(s, loc_name)

        rows.append(f"""
<tr><td class=img>{thumb_html}</td>
<td><div class=id>{html.escape(s.id)} {hero_badge}</div><div>{t:05.1f}s → {t + s.duration:05.1f}s</div>
<div><b>{s.duration}s</b> · <span title="{html.escape(zh_desc)}">{html.escape(s.size)}（{html.escape(zh_name)}）</span></div>
<div class=m>{html.escape(s.kind)}{' ← ' + html.escape(s.continue_from) if s.continue_from else ''}</div></td>
<td><div>{html.escape(loc_name)}{' · ' + html.escape(who) if who else ''}</div>
<div class=act>{html.escape(s.action)}</div>{f'<div class=act><b>文字：{html.escape(s.notes)}</b></div>' if s.kind == "still" else ""}
{env_badge}
<div class=m>{html.escape(s.camera)}{' · 音：' + html.escape(s.sfx) if s.sfx else ''}</div>
<ul>{lines}</ul></td>
<td><div>{html.escape(prov_label)} <span class=m>({html.escape(res_use)})</span></div><div class=m>{len(takes)} takes</div>
<div class=m>{'✔ ' + html.escape(Path(s.selected_take).stem) if s.selected_take else '未選'}</div>
{''.join(f'<div class=warn>{html.escape(r)}</div>' for r in review)}</td></tr>""")
        t += s.duration

    cast = []
    for name, it in [("角色", c) for c in b.characters] + [("場景", x) for x in b.locations]:
        src = next((p for r in it.ref_images if (p := project.resolve(r)).exists()), None)
        img = _thumb(src, None) if src else None
        extra = f'<div class="env-ok">動態：{html.escape(it.env_motion)}</div>' if getattr(it, "env_motion", "") else ""
        cast.append(f"<div class=card>{f'<img src={chr(34)}{img}{chr(34)}>' if img else '<div class=none>還沒有圖</div>'}"
                    f"<b>{name}：{html.escape(it.name)}</b><div class=m>{html.escape(it.description)}</div>{extra}</div>")
    probs = validate_episode(ep, b, project.config.spec) + lint_episode(project, ep)
    spec = project.config.spec
    ok = spec.min_seconds <= ep.duration <= spec.max_seconds
    animatic_file = project.p("out", f"ep{ep.number:02d}_animatic.mp4")
    animatic_banner = (
        f'<div class="animatic-bar">🎬 已產出 0 點數有聲動態分鏡：<a href="{html.escape(animatic_file.name)}">{html.escape(animatic_file.name)}</a>（建議先看過 90 秒節奏再核准生成）</div>'
        if animatic_file.exists()
        else f'<div class="animatic-bar">💡 還沒看過動態節奏？可先執行 <code>python -m dramaforge animatic {html.escape(project.root.name)} -e {ep.number}</code>（0 點數）</div>'
    )
    page = f"""<!DOCTYPE html><html lang="zh-Hant"><meta charset="utf-8">
<title>{html.escape(project.config.title)} 第{ep.number}集 分鏡</title>
<style>
body{{font-family:system-ui,"Noto Sans TC",sans-serif;margin:24px;color:#222}}
table{{border-collapse:collapse;width:100%}}td{{border-top:1px solid #ddd;padding:8px;vertical-align:top;font-size:14px}}
td.img{{width:190px}}img,.sketch{{width:180px;border-radius:6px;display:block}}
.id{{font-size:20px;font-weight:700}}.m{{color:#666;font-size:12px}}.act{{margin:4px 0}}.warn{{color:#b45309;font-size:12px}}
.cast{{display:flex;flex-wrap:wrap;gap:16px;margin:16px 0}}.card{{width:180px;font-size:14px}}.none{{color:#999;padding:24px 0}}
ul{{margin:4px 0;padding-left:18px}}.bad{{color:#b91c1c}}.good{{color:#15803d}}
.hero{{background:#fef08a;color:#854d0e;font-size:11px;padding:1px 6px;border-radius:4px;vertical-align:middle}}
.env-ok{{color:#0f766e;background:#f0fdfa;border:1px solid #99f6e4;border-radius:4px;padding:2px 6px;font-size:12px;margin:4px 0}}
.env-warn{{color:#c2410c;background:#fff7ed;border:1px solid #fed7aa;border-radius:4px;padding:2px 6px;font-size:12px;margin:4px 0}}
.spoken{{color:#1d4ed8;font-size:12px;margin-top:2px}}
.animatic-bar{{background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;padding:8px 12px;margin:10px 0;font-size:13px}}
.pacing{{margin:14px 0 18px}}.pacing-head{{display:flex;justify-content:space-between;align-items:center;font-size:13px;margin-bottom:6px;flex-wrap:wrap;gap:8px}}
.pbar{{display:flex;height:28px;border-radius:6px;overflow:hidden;border:1px solid #cbd5e1}}
.pseg{{display:flex;align-items:center;justify-content:center;font-size:10px;font-weight:700;color:#fff;border-right:1px solid rgba(255,255,255,.35);overflow:hidden;white-space:nowrap}}
.seg-native{{background:#2563eb}}.seg-vo{{background:#7c3aed}}.seg-act{{background:#16a34a}}.seg-still{{background:#d97706}}
.legend{{font-size:12px;color:#555}}.dot{{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 3px 0 10px;vertical-align:middle}}
.bgmbar{{display:flex;height:18px;margin-top:4px;border-radius:4px;overflow:hidden;border:1px solid #e2e8f0}}
.bseg{{font-size:10px;display:flex;align-items:center;justify-content:center;overflow:hidden;white-space:nowrap;border-right:1px solid #fff}}
.bseg-mus{{background:#e0e7ff;color:#3730a3}}.bseg-sil{{background:#f1f5f9;color:#64748b}}
</style>
<h1>{html.escape(project.config.title)}・第 {ep.number} 集〈{html.escape(ep.title)}〉</h1>
<p>{len(ep.shots)} 鏡 · 總長 <b class={'good' if ok else 'bad'}>{ep.duration:.1f} 秒</b>（規定 {spec.min_seconds:.0f}–{spec.max_seconds:.0f}）
 · 草稿估價 US${total_cost:.2f}（{project.config.draft_resolution}，每鏡 1 次）</p>
{animatic_banner}
{_pacing_bar_html(ep)}
{('<h3>要注意（2V 防雷體檢與規格）</h3><ul>' + ''.join(f'<li class=warn>{html.escape(p)}</li>' for p in probs) + '</ul>') if probs else ''}
<div class=cast>{''.join(cast)}</div>
<table>{''.join(rows)}</table></html>"""
    out = project.p("out", f"ep{ep.number:02d}_board.html")
    out.write_text(page, encoding="utf-8")
    return out
