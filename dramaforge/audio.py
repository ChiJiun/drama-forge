"""Voice-over (TTS per line) and Traditional Chinese subtitles (ASS, burned in)."""
from __future__ import annotations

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


def write_ass(cues: list[Cue], spec: OutputSpec, path: Path) -> Path:
    per_line = max(8, (spec.width - 2 * 60) // spec.subtitle_font_size)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {spec.width}
PlayResY: {spec.height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Dialogue,{spec.subtitle_font},{spec.subtitle_font_size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,1,2,60,60,{spec.subtitle_margin_v},1
Style: Caption,{spec.subtitle_font},{int(spec.subtitle_font_size * 1.1)},&H0080F0FF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,2,0,1,4,1,8,60,60,{int(spec.height * 0.18)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = [f"Dialogue: 0,{_ts(c.start)},{_ts(c.end)},{c.style},,0,0,0,,{wrap_cjk(_esc(c.text), per_line)}"
            for c in cues if c.end > c.start]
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
