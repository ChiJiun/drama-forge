"""Voice-over (TTS per line) and Traditional Chinese subtitles (ASS, burned in)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .ledger import Ledger
from .media import audio_duration
from .project import Project
from .providers import tts_provider
from .providers.base import ProviderError, TTSRequest
from .schema import Episode, OutputSpec

READ_RATE = 4.5  # chars/second used to time captions that have no audio


@dataclass
class Cue:
    start: float
    end: float
    text: str
    style: str  # "Dialogue" | "Caption"
    audio: Path | None = None
    shot: str = ""
    voice_end: float = 0.0  # absolute time the voice (or reading time) actually ends


def shot_offsets(ep: Episode) -> dict[str, float]:
    t, out = 0.0, {}
    for s in ep.shots:
        out[s.id] = t
        t += s.duration
    return out


def _voice_for(project: Project, speaker: str) -> tuple[str, str]:
    """(provider, voice) for a speaker; narrator falls back to project TTS default."""
    if speaker != "narrator":
        v = project.bible.character(speaker).voice
        if v.get("provider") and v.get("voice"):
            return v["provider"], v["voice"]
    return project.config.tts_providers[0], "narrator"


def _voice_line(project: Project, ep: Episode, shot, i: int, ln) -> tuple[str, str, Path, Path, str, bool]:
    """(provider, voice, wav, its key file, key, already recorded) for line i of a shot."""
    prov_name, voice = _voice_for(project, ln.speaker)
    wav = project.audio_dir(ep.number) / f"{shot.id}_L{i + 1:02d}.wav"
    meta = wav.with_suffix(".txt")
    spoken = (ln.spoken_text or ln.text).strip()
    key = f"{prov_name}|{voice}|{ln.style}|{spoken}"
    return prov_name, voice, wav, meta, key, wav.exists() and meta.exists() and meta.read_text(encoding="utf-8") == key


def _voice_order(project: Project, first: str) -> list[str]:
    return [first] + [p for p in project.config.tts_providers if p != first]


def paid_lines(project: Project, ep: Episode) -> list[str]:
    """The service, once per voice line that still has to be recorded with one that charges."""
    out = []
    for shot in ep.shots:
        for i, ln in enumerate(sorted(shot.lines, key=lambda ln: ln.start)):
            if ln.mode != "vo":
                continue
            first, *_, recorded = _voice_line(project, ep, shot, i, ln)
            maker = next((t for n in _voice_order(project, first) if (t := tts_provider(n)).available()), None)
            if not recorded and getattr(maker, "paid", False):
                out.append(maker.name)
    return out


def synthesize_episode(project: Project, ep: Episode, log=print) -> list[Cue]:
    """Create WAVs for `vo` lines (cached by text+voice) and return timed cues."""
    ledger = Ledger(project.root)
    offs = shot_offsets(ep)
    cues: list[Cue] = []
    for shot in ep.shots:
        shot_end = offs[shot.id] + shot.duration
        lines = sorted(shot.lines, key=lambda ln: ln.start)
        for i, ln in enumerate(lines):
            # Only the opening VO line may J-cut across the shot boundary;
            # mid-shot VO lines never jump backward over an earlier line.
            lead = shot.j_cut if (i == 0 and ln.mode == "vo") else 0.0
            start = max(0.0, offs[shot.id] + ln.start - lead)
            nxt = offs[shot.id] + lines[i + 1].start if i + 1 < len(lines) else shot_end
            if cues and cues[-1].shot != shot.id and cues[-1].end > start:
                cues[-1].end = max(cues[-1].start + 0.2, start)
            if ln.mode == "vo":
                prov_name, voice, wav, meta, key, recorded = _voice_line(project, ep, shot, i, ln)
                if not recorded:
                    last_err = None
                    for name in _voice_order(project, prov_name):
                        prov = tts_provider(name)
                        if not prov.available():
                            continue
                        v = voice if name == prov_name else "narrator"
                        spoken = (ln.spoken_text or ln.text).strip()
                        try:
                            prov.synthesize(TTSRequest(text=spoken, voice=v, style=ln.style), wav)
                        except (ProviderError, OSError) as e:
                            last_err = e
                            continue
                        meta.write_text(key, encoding="utf-8")
                        ledger.record(kind="tts", episode=ep.number, shot=shot.id, tool=name,
                                      model=prov.model, prompt=spoken, refs=[], output=wav,
                                      seconds=audio_duration(wav),
                                      extra={"voice": v, "style": ln.style, "speaker": ln.speaker})
                        break
                    else:
                        raise ProviderError(f"{shot.id} line {i + 1}: no TTS provider worked ({last_err})")
                dur = audio_duration(wav)
                end = start + dur
                if end > shot_end + 0.25:
                    log(f"  warning {shot.id} line {i + 1}: voice runs {end - shot_end:.2f}s past the shot")
                voice_end = end
                if i + 1 < len(lines):  # don't let a subtitle sit over the next line
                    end = min(end, max(nxt, start + 0.8))
                cues.append(Cue(start, end, ln.text, "Dialogue", wav, shot.id, voice_end))
            else:
                est = max(1.2, len(ln.text) / READ_RATE)
                cues.append(Cue(start, min(start + est, nxt), ln.text,
                                "Caption" if ln.mode == "caption" else "Dialogue",
                                None, shot.id, start + est))
    return cues


# ----------------------------------------------------------------- subtitles
def _ts(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def wrap_cjk(text: str, width: int) -> str:
    """Break long lines for a 1080-px-wide frame: balance line lengths, prefer punctuation, avoid 1-2 char orphans."""
    text = text.strip()
    if len(text) <= width:
        return text
    punct = "，。！？；、…"
    no_start = punct + "」』）》〉】〕”’"
    # First split into natural clauses at punctuation
    clauses: list[str] = []
    cur = ""
    for ch in text:
        cur += ch
        if ch in punct:
            clauses.append(cur)
            cur = ""
    if cur:
        clauses.append(cur)

    # Greedily pack clauses into lines, splitting any single overlong clause evenly
    lines: list[str] = []
    buf = ""
    for cl in clauses:
        if buf and len(buf) + len(cl) <= width:
            buf += cl
            continue
        if buf:
            lines.append(buf)
            buf = ""
        if len(cl) <= width:
            buf = cl
        else:
            # Split an overlong clause into balanced chunks instead of leaving a 1-2 char orphan
            n = (len(cl) + width - 1) // width
            step = (len(cl) + n - 1) // n
            idx = 0
            while idx < len(cl):
                end = min(len(cl), idx + step)
                # Avoid starting the next line with punctuation or splitting ASCII words/digits
                while end < len(cl) and (cl[end] in no_start or (cl[end - 1].isascii() and cl[end].isascii() and cl[end].isalnum())):
                    end += 1
                lines.append(cl[idx:end])
                idx = end
    if buf:
        lines.append(buf)

    # Rebalance last two lines if the final line is a tiny orphan (<=2 chars without punctuation)
    if len(lines) >= 2 and len(lines[-1].rstrip(punct)) <= 2:
        combined = lines[-2] + lines[-1]
        if len(combined) <= width:
            lines[-2:] = [combined]
        else:
            mid = (len(combined) + 1) // 2
            while mid < len(combined) and combined[mid] in no_start:
                mid += 1
            if 0 < mid < len(combined):
                lines[-2:] = [combined[:mid], combined[mid:]]
    return r"\N".join(lines)


def _esc(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")


_HIGHLIGHT_RE = re.compile(
    r"([＋+－-]?[0-9,]+(?:\s*[萬億元間歲個分鐘秒%])?|"
    r"[零一二兩三四五六七八九十百千萬]+(?:萬|億|元|間|歲|分|分鐘|秒|年|支|個|次|倍)?|"
    r"NPC|TS MC HOTDOG|地獄級)"
)


def _highlight_cjk(text: str) -> str:
    """Highlight key numbers/amounts/terms in warm gold while keeping other text crisp white."""
    def _sub(m: re.Match[str]) -> str:
        tok = m.group(1)
        # Skip single standalone Chinese numerals like "一個" or "一" unless paired with a unit/multi-char number
        if len(tok) == 1 and not tok.isdigit():
            return tok
        if tok in {"一個", "一次", "一點", "一下", "一樣", "一起", "一切", "一直", "第一", "兩位"}:
            return tok
        return r"{\c&H0048D6FF&}" + tok + r"{\c&H00FFFFFF&}"
    return _HIGHLIGHT_RE.sub(_sub, text)


def _rbox_path(w: int, h: int, r: int = 20) -> str:
    k = round(r * 0.45)
    return (f"m {r} 0 l {w - r} 0 b {w - k} 0 {w} {k} {w} {r} l {w} {h - r} "
            f"b {w} {h - k} {w - k} {h} {w - r} {h} l {r} {h} b {k} {h} 0 {h - k} 0 {h - r} "
            f"l 0 {r} b 0 {k} {k} 0 {r} 0")


def _hud_ass_rows(ep: Episode, spec: OutputSpec) -> list[str]:
    """Render Shot.hud_overlays as sleek animated vector HUD cards directly inside the ASS track."""
    offs = shot_offsets(ep)
    W, H = spec.width, spec.height
    font = spec.subtitle_font
    rows: list[str] = []
    base_layer = 20

    for shot in ep.shots:
        overlays = getattr(shot, "hud_overlays", None) or []
        if not overlays:
            continue
        shot_off = offs[shot.id]
        for ov in overlays:
            t0 = max(0.0, shot_off + ov.start)
            t1 = min(shot_off + shot.duration, t0 + max(0.4, ov.duration))
            if t1 <= t0 + 0.1 or not ov.lines:
                continue
            st, en = _ts(t0), _ts(t1)
            style = (ov.style or "alert").lower()
            pos = (ov.position or "top").lower()
            y_base = 170 if pos == "top" else (380 if pos == "upper" else (H // 2 - 180))
            fade = r"\fad(160,220)"

            def add_box(layer: int, x: int, y: int, w: int, h: int, color: str, *, alpha: str = "18",
                        blur: int = 0, r: int = 22, slide: int = -28) -> None:
                move = f"\\move({x},{y + slide},{x},{y},0,200)" if slide else f"\\pos({x},{y})"
                rows.append(
                    f"Dialogue: {layer},{st},{en},HUD,,0,0,0,,"
                    f"{{\\an7{move}{fade}\\p1\\bord0\\shad0\\1c&H{color}&\\1a&H{alpha}&\\blur{blur}}}"
                    f"{_rbox_path(w, h, r)}"
                )

            def add_txt(layer: int, x: int, y: int, text: str, size: int, color: str, *,
                        align: int = 5, bold: bool = True, slide: int = -28) -> None:
                move = f"\\move({x},{y + slide},{x},{y},0,200)" if slide else f"\\pos({x},{y})"
                rows.append(
                    f"Dialogue: {layer},{st},{en},HUD,,0,0,0,,"
                    f"{{\\an{align}{move}{fade}\\fn{font}\\fs{size}\\b{1 if bold else 0}\\bord3\\shad2"
                    f"\\1a&H00&\\3a&H20&\\1c&H{color}&\\3c&H080604&}}{_esc(text)}"
                )

            if style == "stat":
                # Sleek game-stat bars: e.g. ["智力:92", "努力:98"]
                card_w, card_x = 900, (W - 900) // 2
                row_h = 94
                card_h = 52 + len(ov.lines) * row_h
                add_box(base_layer, card_x + 4, y_base + 14, card_w, card_h, "000000", alpha="50", blur=16, r=24)
                add_box(base_layer + 1, card_x - 3, y_base - 3, card_w + 6, card_h + 6, "48D2FF", alpha="20", r=26)
                add_box(base_layer + 2, card_x, y_base, card_w, card_h, "120E0A", alpha="0C", r=24)
                for idx, raw in enumerate(ov.lines):
                    ry = y_base + 26 + idx * row_h
                    m = re.match(r"^([^:：]+)[:：]\s*(\d+(?:\.\d+)?)", raw.strip())
                    if m:
                        label, val = m.group(1).strip(), max(0.0, min(100.0, float(m.group(2))))
                        add_txt(base_layer + 4, card_x + 42, ry + 47, label, 58, "FFFFFF", align=4)
                        bar_x, bar_y, bar_w, bar_h = card_x + 215, ry + 26, 495, 38
                        fill_w = max(28, int(round(bar_w * (val / 100.0))))
                        add_box(base_layer + 3, bar_x, bar_y, bar_w, bar_h, "3A342C", alpha="15", r=16)
                        add_box(base_layer + 4, bar_x, bar_y, fill_w, bar_h, "48D8FF", alpha="00", r=16)
                        add_txt(base_layer + 5, card_x + card_w - 40, ry + 47, f"{int(val)}", 64, "58E0FF", align=6)
                    else:
                        add_txt(base_layer + 4, W // 2, ry + 47, raw, 54, "FFFFFF", align=5)
                continue

            if style == "toast":
                # Modern dark iOS/smartphone push notification sliding down from top
                card_w, card_x = 940, (W - 940) // 2
                card_h = 92 + len(ov.lines) * 78
                joined = " ".join(ov.lines)
                dot_col = "72F068" if ("+" in joined or "＋" in joined) else "48D2FF"
                add_box(base_layer, card_x + 4, y_base + 14, card_w, card_h, "000000", alpha="48", blur=18, r=38, slide=-120)
                add_box(base_layer + 1, card_x - 2, y_base - 2, card_w + 4, card_h + 4, "686058", alpha="40", r=40, slide=-120)
                add_box(base_layer + 2, card_x, y_base, card_w, card_h, "1E1A16", alpha="0A", r=38, slide=-120)
                add_box(base_layer + 3, card_x + 38, y_base + 34, 30, 30, dot_col, alpha="00", r=9, slide=-120)
                add_txt(base_layer + 4, card_x + 84, y_base + 49, "即時通知", 38, "D8D2CA", align=4, bold=True, slide=-120)
                for idx, line in enumerate(ov.lines):
                    col = "7CFF70" if ("+" in line or "＋" in line) else ("7884FF" if ("-" in line or "－" in line) else "FFFFFF")
                    sz = 64 if idx == 0 else 50
                    add_txt(base_layer + 5, card_x + 44, y_base + 122 + idx * 76, line, sz, col, align=4, bold=True, slide=-120)
                continue

            if style == "badge":
                # Sleek semiconductor / corporate scan badge pill
                card_w, card_x = 880, (W - 880) // 2
                card_h = 200 if len(ov.lines) >= 2 else 130
                add_box(base_layer, card_x + 4, y_base + 12, card_w, card_h, "000000", alpha="50", blur=16, r=24)
                add_box(base_layer + 1, card_x, y_base, card_w, card_h, "1C140E", alpha="0A", r=24)
                add_box(base_layer + 2, card_x, y_base, 16, card_h, "58D0FF", alpha="00", r=6)
                if len(ov.lines) >= 2:
                    add_txt(base_layer + 3, card_x + 52, y_base + 68, ov.lines[0], 64, "FFFFFF", align=4, bold=True)
                    add_txt(base_layer + 3, card_x + 52, y_base + 142, "  ".join(ov.lines[1:]), 48, "58D8FF", align=4, bold=True)
                else:
                    add_txt(base_layer + 3, W // 2, y_base + 65, ov.lines[0], 58, "FFFFFF", align=5, bold=True)
                continue

            # Default: "alert" (crimson) or "reward" (gold) cinematic dark-glass HUD banner
            is_alert = style == "alert" or any(k in " ".join(ov.lines) for k in ("負債", "地獄", "警告", "扣除", "鎖定"))
            accent = "5A5AFF" if is_alert else "52D4FF"  # BGR bright crimson or luminous gold
            pill_bg = "22143A" if is_alert else "182A38"
            card_w, card_x = 940, (W - 940) // 2
            eyebrow = ov.lines[0] if len(ov.lines) >= 2 else ""
            body = ov.lines[1:] if eyebrow else ov.lines
            card_h = (106 if eyebrow else 48) + len(body) * 86 + 38
            add_box(base_layer, card_x + 4, y_base + 14, card_w, card_h, "000000", alpha="45", blur=18, r=26)
            add_box(base_layer + 1, card_x - 3, y_base - 3, card_w + 6, card_h + 6, accent, alpha="18", r=28)
            add_box(base_layer + 2, card_x, y_base, card_w, card_h, "120D0A", alpha="0B", r=26)
            add_box(base_layer + 3, card_x, y_base, card_w, 10, accent, alpha="00", r=4)
            y_cur = y_base + 30
            if eyebrow:
                pw = min(500, max(280, int(len(eyebrow) * 52 + 80)))
                add_box(base_layer + 4, W // 2 - pw // 2, y_cur, pw, 62, pill_bg, alpha="08", r=31)
                add_txt(base_layer + 5, W // 2, y_cur + 31, eyebrow, 44, accent, align=5, bold=True)
                y_cur += 84
            for idx, line in enumerate(body):
                is_tag = idx == len(body) - 1 and len(body) >= 2 and len(line) <= 6
                col = accent if is_tag else "FFFFFF"
                sz = 58 if is_tag else 64
                add_txt(base_layer + 5, W // 2, y_cur + 42 + idx * 84, line, sz, col, align=5, bold=True)
    return rows


def write_ass(cues: list[Cue], spec: OutputSpec, path: Path, *, ep: Episode | None = None) -> Path:
    per_line = min(14, max(8, (spec.width - 2 * 90) // spec.subtitle_font_size))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {spec.width}
PlayResY: {spec.height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Dialogue,{spec.subtitle_font},{spec.subtitle_font_size},&H00FFFFFF,&H000000FF,&H000A0806,&H78000000,-1,0,0,0,100,100,1,0,1,5,2,2,72,72,{spec.subtitle_margin_v},1
Style: Caption,{spec.subtitle_font},{int(spec.subtitle_font_size * 1.1)},&H0080F0FF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,2,0,1,4,2,8,60,60,{int(spec.height * 0.16)},1
Style: HUD,{spec.subtitle_font},48,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for c in cues:
        if c.end <= c.start:
            continue
        wrapped = wrap_cjk(_esc(c.text), per_line)
        if c.style == "Dialogue" and getattr(spec, "subtitle_highlight", True):
            wrapped = _highlight_cjk(wrapped)
        rows.append(f"Dialogue: 10,{_ts(c.start)},{_ts(c.end)},{c.style},,0,0,0,,{wrapped}")
    if ep is not None:
        rows.extend(_hud_ass_rows(ep, spec))
    path.write_text(head + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def write_srt(cues: list[Cue], path: Path) -> Path:
    def ts(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    blocks = [f"{i}\n{ts(c.start)} --> {ts(c.end)}\n{c.text}\n" for i, c in enumerate(cues, 1)]
    path.write_text("\n".join(blocks), encoding="utf-8")
    return path


def fit_durations(project: Project, ep: Episode, *, tail: float = 0.35, step: float = 0.25,
                  log=print) -> list[tuple[str, float, float]]:
    """Lengthen shots whose voice/caption runs past the cut.

    Synthesizes (or reuses cached) TTS, then for each shot computes the time the last
    line actually ends (+ `tail` after a recorded voice) and rounds the shot duration up to `step`. Returns
    [(shot, old, new)] for shots that changed. Never shortens a shot.
    """
    cues = synthesize_episode(project, ep, log=lambda *_: None)
    offs = shot_offsets(ep)
    changed = []
    for s in ep.shots:
        # a recorded voice needs its tail; a line the video model speaks itself is timed inside the shot
        ends = [c.voice_end - offs[s.id] + (tail if c.audio else 0) for c in cues if c.shot == s.id]
        if not ends:
            continue
        need = max(ends)
        if need > s.duration + 0.02:
            new = round(-(-need // step) * step, 2)
            changed.append((s.id, s.duration, new))
            s.duration = new  # cue times were computed from the original offsets above
    return changed
