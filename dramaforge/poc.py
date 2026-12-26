"""Technical PoC report: does the pipeline hold up against Flova-style platforms?

`dramaforge poc PROJECT [-e 1]` builds the episode (timing the assembly), then
writes out/poc_report.html + out/poc_metrics.json with evidence for each benchmark:

  1 角色一致性   reference sheet next to a frame from every shot the character is in
  2 鏡頭接續     last frame of A next to first frame of B (+ SSIM, 1.0 = identical)
  3 口型         6-frame strip of each on-camera (native) line + loudness of its audio
  4 節奏         lines that fit their shot, caption reading time, total vs target
  5 速度與成本   card -> ingested turnaround, retries, Flow credits, assembly seconds
  6 規格         contest spec check of the final MP4

Measurements are automatic; the 1-5 scores for identity and lip-sync are yours
(or a vision model's): fill poc/SCORECARD.md while looking at the report.
"""
from __future__ import annotations

import base64
import html
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from .assemble import assemble_episode, check_spec
from .audio import READ_RATE, shot_offsets, synthesize_episode
from .ledger import Ledger
from .media import MediaError, extract_frame, run, summary
from .project import Project
from .schema import Episode


def _img64(path: Path, width: int = 160) -> str | None:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "t.jpg"
        try:
            run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-vf", f"scale={width}:-2",
                 "-q:v", "4", str(out)])
        except (MediaError, OSError):
            return None
        return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()


def _frame64(video: Path, t: float, width: int = 160) -> str | None:
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "f.png"
        try:
            extract_frame(video, t, f)
        except (MediaError, OSError):
            return None
        return _img64(f, width)


def ssim(a: Path, b: Path) -> float | None:
    """SSIM of two stills after scaling both to 360x640."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b), "-filter_complex",
         "[0:v]scale=360:640,format=gray[x];[1:v]scale=360:640,format=gray[y];[x][y]ssim",
         "-f", "null", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"All:([\d.]+)", proc.stderr)
    return round(float(m.group(1)), 3) if m else None


def mean_volume(video: Path, start: float, dur: float) -> float | None:
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(video),
         "-af", "volumedetect", "-vn", "-f", "null", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"mean_volume: (-?[\d.]+) dB", proc.stderr)
    return float(m.group(1)) if m else None


def _ts(s: str | None) -> float | None:
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S")) if s else None
    except ValueError:
        return None


def poc_report(project: Project, ep: Episode, *, rebuild: bool = True, log=print) -> dict:
    b = project.bible
    spec = project.config.spec
    metrics: dict = {"episode": ep.number, "shots": len(ep.shots), "duration": ep.duration}
    missing = [s.id for s in ep.shots if not s.selected_take]
    if missing:
        raise MediaError(f"PoC needs a selected take for every shot; missing {', '.join(missing)}")

    # 5/6: assemble with timing, spec check
    out = project.p("out", f"ep{ep.number:02d}_final.mp4")
    if rebuild or not out.exists():
        t0 = time.time()
        out = assemble_episode(project, ep, log=lambda *_: None)
        metrics["assembly_seconds"] = round(time.time() - t0, 1)
    metrics["spec_problems"] = check_spec(out, spec)

    takes = {s.id: project.resolve(s.selected_take) for s in ep.shots}
    sections: list[str] = []

    # 1 identity
    rows = []
    for c in b.characters:
        appears = [s for s in ep.shots if c.id in s.characters]
        if not appears:
            continue
        refs = [project.resolve(r) for r in c.ref_images if project.resolve(r).exists()]
        cells = "".join(f'<td><img src="{_img64(r)}"><div class=m>ref {r.stem}</div></td>' for r in refs[:3])
        for s in appears:
            img = _frame64(takes[s.id], s.trim_start + s.duration / 2)
            cells += f'<td><img src="{img}"><div class=m>{s.id} {s.size}</div></td>'
        rows.append(f"<tr><th>{html.escape(c.name)}</th>{cells}</tr>")
    sections.append("<h2>1 角色一致性</h2><p class=m>左邊是定裝圖，右邊是每個鏡頭中間那一格。"
                    "看臉、髮型、眼鏡、服裝顏色、辨識特徵是否同一人。</p><table>" + "".join(rows) + "</table>")

    # 2 continuity
    cont = []
    rows = []
    for s in ep.shots:
        if not s.continue_from:
            continue
        prev = next(x for x in ep.shots if x.id == s.continue_from)
        with tempfile.TemporaryDirectory() as td:
            a = extract_frame(takes[prev.id], prev.trim_start + prev.duration - 1 / spec.fps, Path(td) / "a.png")
            bb = extract_frame(takes[s.id], s.trim_start, Path(td) / "b.png")
            score = ssim(a, bb)
            rows.append(f'<tr><td><img src="{_img64(a)}"><div class=m>{prev.id} 最後一格</div></td>'
                        f'<td><img src="{_img64(bb)}"><div class=m>{s.id} 第一格</div></td>'
                        f"<td>SSIM <b>{score}</b></td></tr>")
        cont.append({"from": prev.id, "to": s.id, "ssim": score})
    metrics["continuity"] = cont
    sections.append("<h2>2 鏡頭接續</h2><p class=m>SSIM 越接近 1 越像同一個畫面延續；0.6 以上通常看不出跳動，"
                    "低於 0.4 會明顯跳。</p><table>" + "".join(rows) + "</table>" if rows else
                    "<h2>2 鏡頭接續</h2><p>這集沒有 continue_from 的鏡頭。</p>")

    # 3 lip-sync
    rows = []
    lips = []
    for s in ep.shots:
        native = [ln for ln in s.lines if ln.mode == "native"]
        if not native:
            continue
        start = s.trim_start + native[0].start
        span = min(s.duration - native[0].start, max(1.0, len(native[0].text) / READ_RATE))
        frames = "".join(f'<td><img src="{_frame64(takes[s.id], start + span * k / 5, 110)}"></td>'
                         for k in range(6))
        vol = mean_volume(takes[s.id], start, span) if summary(takes[s.id]).get("has_audio") else None
        lips.append({"shot": s.id, "text": native[0].text, "mean_volume_db": vol})
        rows.append(f"<tr><th>{s.id}<div class=m>{html.escape(native[0].text)}</div>"
                    f"<div class=m>音量 {vol} dB</div></th>{frames}</tr>")
    metrics["lipsync"] = lips
    sections.append("<h2>3 口型（原生中文對白）</h2><p class=m>六格平均分布在台詞期間，看嘴型有沒有跟著動；"
                    "到 out/ 開成片聽口音與咬字。音量低於 -40 dB 多半是沒有說話聲。</p><table>"
                    + "".join(rows) + "</table>")

    # 4 pacing
    cues = synthesize_episode(project, ep, log=lambda *_: None)
    offs = shot_offsets(ep)
    over = []
    for c in cues:
        s = next(x for x in ep.shots if x.id == c.shot)
        end = offs[s.id] + s.duration
        if c.voice_end > end + 0.25:
            over.append({"shot": s.id, "text": c.text, "over_s": round(c.voice_end - end, 2)})
    metrics["pacing"] = {"lines": len(cues), "lines_over_cut": over,
                         "total": ep.duration, "target": spec.target_seconds,
                         "avg_shot_seconds": round(ep.duration / len(ep.shots), 2)}
    sections.append(f"<h2>4 節奏</h2><p>{len(cues)} 句台詞／字卡，{len(over)} 句超出鏡頭；"
                    f"平均每鏡 {metrics['pacing']['avg_shot_seconds']} 秒；總長 {ep.duration} 秒"
                    f"（目標 {spec.target_seconds}）。</p>")

    # 5 speed & cost
    rows_l = Ledger(project.root).entries()
    vids = [r for r in rows_l if r["kind"] == "video" and r.get("episode") == ep.number]
    cards = {}
    for f in project.p("handoff").glob("ep*.json"):
        try:
            c = json.loads(f.read_text(encoding="utf-8"))
            cards[c["card"]] = _ts(c.get("created"))
        except (json.JSONDecodeError, KeyError):
            pass
    turn = []
    for r in vids:
        if r.get("output"):
            parts = Path(r["output"]).parts  # takes/epNN/SHOT/tNN.mp4
            name = f"{parts[1]}_{parts[2]}_{Path(parts[3]).stem}"
            if name in cards and cards[name] and _ts(r["ts"]):
                turn.append(_ts(r["ts"]) - cards[name])
    per_shot = {}
    for r in vids:
        per_shot[r["shot"]] = per_shot.get(r["shot"], 0) + 1
    credits = sum((r.get("extra") or {}).get("flow_credits") or 0 for r in vids)
    metrics["speed_cost"] = {
        "generations": len(vids),
        "generations_per_shot": round(len(vids) / max(1, len(ep.shots)), 2),
        "failed_auto_review": sum(1 for r in vids if (r.get("extra") or {}).get("review")),
        "flow_credits": credits,
        "median_card_to_ingest_min": round(sorted(turn)[len(turn) // 2] / 60, 1) if turn else None,
        "assembly_seconds": metrics.get("assembly_seconds"),
    }
    sc = metrics["speed_cost"]
    sections.append(f"<h2>5 速度與成本</h2><p>生成 {sc['generations']} 次（每鏡 {sc['generations_per_shot']}），"
                    f"自動審片擋下 {sc['failed_auto_review']} 次，用掉 {credits:.0f} 點 Flow 額度；"
                    f"工作卡到收件中位數 {sc['median_card_to_ingest_min']} 分鐘；組片 {sc['assembly_seconds']} 秒。</p>")
    sections.append("<h2>6 規格</h2><p>" + ("通過" if not metrics["spec_problems"] else
                                         "；".join(metrics["spec_problems"])) + "</p>")

    page = f"""<!DOCTYPE html><html lang="zh-Hant"><meta charset="utf-8"><title>PoC {html.escape(project.config.title)}</title>
<style>body{{font-family:system-ui,"Noto Sans TC",sans-serif;margin:24px;color:#222}}td,th{{padding:4px;vertical-align:top;text-align:left}}
img{{border-radius:4px}}.m{{color:#777;font-size:12px}}h2{{margin-top:32px}}</style>
<h1>技術 PoC：{html.escape(project.config.title)}</h1>
<p class=m>成片：out/{out.name}　評分表：poc/SCORECARD.md</p>{''.join(sections)}</html>"""
    project.p("out", "poc_report.html").write_text(page, encoding="utf-8")
    project.p("out", "poc_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n",
                                                    encoding="utf-8")
    log("  wrote out/poc_report.html, out/poc_metrics.json")
    return metrics
