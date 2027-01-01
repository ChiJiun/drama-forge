"""Per-shot SFX layer (built-in procedural presets + custom files) and multi-segment BGM stitching.

Everything runs with Python stdlib + ffmpeg so projects work offline out of the box:
  - Shot.sfx_cues: [{"sound": "preset:ding", "start": 0.05, "gain_db": -6.0}, ...]
  - Episode.bgm_segments: [{"file": "audio/bgm_tense.mp3", "start_shot": "S01", "end_shot": "S13"}, ...]
    (use file="silence" for an intentional dramatic music drop).
"""
from __future__ import annotations

import math
import random
import struct
import subprocess
import wave
from pathlib import Path

from .audio import shot_offsets
from .media import MediaError
from .project import Project
from .schema import BgmSegment, Episode

SAMPLE_RATE = 48000

SFX_PRESETS: dict[str, str] = {
    "ding": "crisp metallic system-settlement bell",
    "chime": "warm ascending two-tone reward chime",
    "buzz": "phone lockscreen haptic double vibration",
    "whoosh": "cinematic scene-transition air swoosh",
    "impact": "dramatic plot-twist sub-bass boom + hit",
    "glitch": "sci-fi / system-error digital stutter",
    "heartbeat": "tense double-thump low heartbeat",
    "click": "sharp UI / badge scan / shutter click",
    "splash": "heavy metallic plunge + echoing water splash",
    "keys": "cascading metallic key bunch clatter",
    "footstep": "rhythmic crisp staircase running footsteps",
    "boom": "deep cinematic trailer sub-drop + resonant tail",
}

AMBIENCE_PRESETS: dict[str, str] = {
    "indoor": "soft warm interior room tone (pink-filtered air)",
    "office": "quiet office HVAC + subtle fluorescent hum",
    "wind": "subtle outdoor / rooftop night breeze",
    "hum": "low sterile hospital / sci-fi room hum",
    "city": "distant urban street / night traffic bed",
}


def is_preset(sound: str) -> bool:
    return sound.strip().lower().startswith("preset:")


def preset_name(sound: str) -> str:
    return sound.strip().split(":", 1)[1].strip().lower()


def is_ambience_preset(sound: str) -> bool:
    return sound.strip().lower().startswith("room:")


def ambience_preset_name(sound: str) -> str:
    return sound.strip().split(":", 1)[1].strip().lower()


def _run_ffmpeg(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-15:])
        raise MediaError(f"ffmpeg failed:\n{tail}")


def _write_stereo_wav(path: Path, samples: list[float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max((abs(x) for x in samples), default=1.0)
    scale = 0.88 / peak if peak > 0.88 else 1.0
    frames = bytearray()
    for x in samples:
        v = max(-32767, min(32767, int(round(x * scale * 32767))))
        frames += struct.pack("<hh", v, v)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(frames))
    return path


def synthesize_preset(name: str, dst: Path) -> Path:
    """Generate a clean 48kHz stereo WAV for a built-in SFX preset (cached on disk)."""
    key = name.strip().lower()
    if key not in SFX_PRESETS:
        raise MediaError(f"unknown SFX preset {name!r} (available: {', '.join(sorted(SFX_PRESETS))})")
    if dst.exists():
        return dst
    rng = random.Random(42 + sum(ord(c) for c in key))
    sr = SAMPLE_RATE
    out: list[float] = []

    if key == "ding":
        dur = 0.78
        for i in range(int(sr * dur)):
            t = i / sr
            att = min(1.0, t / 0.004)
            env1 = math.exp(-5.5 * t)
            env2 = math.exp(-9.5 * t)
            env3 = math.exp(-15.0 * t)
            val = att * (0.58 * env1 * math.sin(2 * math.pi * 880 * t)
                         + 0.28 * env2 * math.sin(2 * math.pi * 1760 * t)
                         + 0.14 * env3 * math.sin(2 * math.pi * 2637 * t))
            out.append(val)
    elif key == "chime":
        dur = 0.72
        for i in range(int(sr * dur)):
            t = i / sr
            v1 = min(1.0, t / 0.005) * math.exp(-6.5 * t) * math.sin(2 * math.pi * 659.25 * t)
            v2 = 0.0
            if t >= 0.11:
                t2 = t - 0.11
                v2 = min(1.0, t2 / 0.005) * math.exp(-5.2 * t2) * (
                    0.75 * math.sin(2 * math.pi * 987.77 * t2)
                    + 0.25 * math.sin(2 * math.pi * 1975.53 * t2)
                )
            out.append(0.55 * v1 + 0.60 * v2)
    elif key == "buzz":
        dur = 0.56
        for i in range(int(sr * dur)):
            t = i / sr
            pulse = 0.0
            for st, ln in ((0.0, 0.16), (0.24, 0.20)):
                if st <= t <= st + ln:
                    lt = t - st
                    ramp = min(1.0, lt / 0.015) * min(1.0, (ln - lt) / 0.02)
                    pulse = ramp
            carrier = 0.65 * math.sin(2 * math.pi * 145 * t) + 0.35 * math.sin(2 * math.pi * 290 * t)
            mod = 0.75 + 0.25 * math.sin(2 * math.pi * 32 * t)
            out.append(0.72 * pulse * mod * carrier)
    elif key == "whoosh":
        dur = 0.65
        lp = 0.0
        hp = 0.0
        prev_in = 0.0
        for i in range(int(sr * dur)):
            t = i / sr
            u = t / dur
            env = math.sin(math.pi * u) ** 1.6
            noise = rng.uniform(-1.0, 1.0)
            alpha = 0.04 + 0.22 * math.sin(math.pi * u)
            lp += alpha * (noise - lp)
            hp = 0.94 * (hp + lp - prev_in)
            prev_in = lp
            out.append(0.85 * env * hp)
    elif key == "impact":
        dur = 0.90
        phase = 0.0
        lp = 0.0
        for i in range(int(sr * dur)):
            t = i / sr
            freq = 38.0 + 95.0 * math.exp(-12.0 * t)
            phase += 2 * math.pi * freq / sr
            sub = math.exp(-3.6 * t) * math.sin(phase)
            noise = rng.uniform(-1.0, 1.0)
            lp += 0.25 * (noise - lp)
            hit = math.exp(-28.0 * t) * lp
            out.append(0.75 * sub + 0.55 * hit)
    elif key == "glitch":
        dur = 0.42
        hold = 0.0
        for i in range(int(sr * dur)):
            t = i / sr
            slice_idx = int(t / 0.035)
            gate = 1.0 if slice_idx % 2 == 0 or slice_idx in (3, 7) else 0.15
            if i % (12 + (slice_idx % 4) * 9) == 0:
                hold = rng.uniform(-1.0, 1.0)
            tone = 1.0 if math.sin(2 * math.pi * (420 + (slice_idx % 5) * 230) * t) >= 0 else -1.0
            env = min(1.0, t / 0.004) * min(1.0, max(0.0, (dur - t) / 0.03))
            out.append(0.55 * env * gate * (0.6 * hold + 0.4 * tone))
    elif key == "heartbeat":
        dur = 0.80
        for i in range(int(sr * dur)):
            t = i / sr
            val = 0.0
            for st, amp, f0 in ((0.0, 0.85, 58.0), (0.26, 0.65, 52.0)):
                if t >= st:
                    lt = t - st
                    env = min(1.0, lt / 0.012) * math.exp(-11.0 * lt)
                    val += amp * env * math.sin(2 * math.pi * f0 * lt)
            out.append(val)
    elif key == "click":
        dur = 0.16
        for i in range(int(sr * dur)):
            t = i / sr
            env = min(1.0, t / 0.001) * math.exp(-48.0 * t)
            tick = math.sin(2 * math.pi * 2200 * t) + 0.5 * math.sin(2 * math.pi * 4400 * t)
            out.append(0.75 * env * tick)
    elif key == "splash":
        dur = 1.25
        lp1 = lp2 = 0.0
        for i in range(int(sr * dur)):
            t = i / sr
            plunge = math.exp(-18.0 * t) * math.sin(2 * math.pi * (140 + 280 * math.exp(-22 * t)) * t)
            n = rng.uniform(-1.0, 1.0)
            lp1 += 0.28 * (n - lp1)
            lp2 += 0.07 * (n - lp2)
            spray = math.exp(-3.4 * max(0.0, t - 0.04)) * (0.65 * (lp1 - lp2) + 0.35 * lp2) * (1.0 if t >= 0.03 else 0.0)
            out.append(0.65 * plunge + 0.78 * spray)
    elif key == "keys":
        dur = 1.05
        hits = [(0.0, 3100, 1.0), (0.07, 4250, 0.85), (0.13, 2750, 0.9), (0.21, 5100, 0.75),
                (0.30, 3600, 0.8), (0.42, 4680, 0.65), (0.56, 3300, 0.5)]
        for i in range(int(sr * dur)):
            t = i / sr
            val = 0.0
            for st, f0, amp in hits:
                if t >= st:
                    lt = t - st
                    env = min(1.0, lt / 0.002) * math.exp(-16.0 * lt)
                    val += amp * env * (0.6 * math.sin(2 * math.pi * f0 * lt)
                                        + 0.4 * math.sin(2 * math.pi * (f0 * 1.47) * lt))
            out.append(0.35 * val)
    elif key == "footstep":
        dur = 2.60
        steps = [0.08, 0.42, 0.76, 1.10, 1.44, 1.78, 2.12]
        lp = 0.0
        for i in range(int(sr * dur)):
            t = i / sr
            n = rng.uniform(-1.0, 1.0)
            lp += 0.16 * (n - lp)
            val = 0.0
            for st in steps:
                if st <= t <= st + 0.14:
                    lt = t - st
                    thud = math.exp(-36.0 * lt) * math.sin(2 * math.pi * (92 + 55 * math.exp(-40 * lt)) * lt)
                    scuff = math.exp(-26.0 * lt) * lp
                    val += 0.72 * thud + 0.45 * scuff
            out.append(val)
    elif key == "boom":
        dur = 1.65
        phase = 0.0
        lp = 0.0
        for i in range(int(sr * dur)):
            t = i / sr
            freq = 32.0 + 78.0 * math.exp(-9.0 * t)
            phase += 2 * math.pi * freq / sr
            sub = math.exp(-2.1 * t) * math.sin(phase)
            n = rng.uniform(-1.0, 1.0)
            lp += 0.14 * (n - lp)
            crack = math.exp(-22.0 * t) * lp
            out.append(0.85 * sub + 0.45 * crack)
    return _write_stereo_wav(dst, out)


def resolve_sfx(project: Project, sound: str, cache_dir: Path) -> Path:
    if is_preset(sound):
        name = preset_name(sound)
        return synthesize_preset(name, cache_dir / f"preset_{name}.wav")
    p = project.resolve(sound)
    if p is None or not p.exists():
        raise MediaError(f"SFX audio file not found: {sound}")
    return p


def build_sfx_track(project: Project, ep: Episode, total: float, bdir: Path) -> Path | None:
    """Mix all per-shot SfxCue entries into a single stereo 48kHz WAV, or None if none exist."""
    offs = shot_offsets(ep)
    cache_dir = bdir / "sfx_cache"
    items: list[tuple[float, Path, float]] = []
    for shot in ep.shots:
        for cue in shot.sfx_cues:
            wav = resolve_sfx(project, cue.sound, cache_dir)
            items.append((offs[shot.id] + cue.start, wav, cue.gain_db))
    if not items:
        return None
    dst = bdir / "sfx.wav"
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for _, wav, _ in items:
        cmd += ["-i", str(wav)]
    parts: list[str] = []
    for i, (at, _, gain_db) in enumerate(items):
        ms = max(0, int(round(at * 1000)))
        parts.append(f"[{i}:a]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,"
                     f"volume={gain_db:.2f}dB,adelay={ms}|{ms}[sx{i}]")
    mix = "".join(f"[sx{i}]" for i in range(len(items)))
    parts.append(f"{mix}amix=inputs={len(items)}:normalize=0:dropout_transition=0,"
                 f"aformat=channel_layouts=stereo,apad=whole_dur={total:.3f},atrim=0:{total:.3f}[out]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[out]", "-t", f"{total:.3f}", "-c:a", "pcm_s16le",
            "-ar", str(SAMPLE_RATE), "-ac", "2", str(dst)]
    _run_ffmpeg(cmd)
    return dst


def resolve_bgm_segments(ep: Episode) -> list[tuple[BgmSegment, float, float]]:
    """Return [(segment, start_sec, end_sec)] in episode timeline order."""
    if not ep.bgm_segments:
        return []
    offs = shot_offsets(ep)
    shot_map = {s.id: s for s in ep.shots}
    out: list[tuple[BgmSegment, float, float]] = []
    segs = ep.bgm_segments
    for idx, seg in enumerate(segs):
        start_s = offs[seg.start_shot]
        if seg.end_shot:
            end_s = offs[seg.end_shot] + shot_map[seg.end_shot].duration
        elif idx + 1 < len(segs):
            end_s = offs[segs[idx + 1].start_shot]
        else:
            end_s = ep.duration
        if end_s > start_s:
            out.append((seg, start_s, end_s))
    return out


def build_bgm_track(project: Project, ep: Episode, total: float, bdir: Path) -> tuple[Path, bool] | None:
    """Return (bgm_path, is_premixed) or None.

    When `ep.bgm_segments` is set, builds a stitched stereo 48kHz WAV (`bgm_mix.wav`) with
    per-segment gain and smooth fade-in / fade-out (and supports `"silence"` drops).
    When only `ep.bgm` is set, returns `(resolved_path, False)` for direct looping.
    """
    if ep.bgm_segments:
        resolved = resolve_bgm_segments(ep)
        active: list[tuple[BgmSegment, float, float, Path]] = []
        for seg, st, en in resolved:
            f = (seg.file or "").strip()
            if not f or f.lower() in {"silence", "none", "off"}:
                continue
            p = project.resolve(f)
            if p is None or not p.exists():
                raise MediaError(f"BGM segment file not found: {seg.file}")
            active.append((seg, st, en, p))
        if not active:
            return None
        dst = bdir / "bgm_mix.wav"
        cmd = ["ffmpeg", "-y", "-loglevel", "error",
               "-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate={SAMPLE_RATE}"]
        for _, _, _, p in active:
            cmd += ["-stream_loop", "-1", "-i", str(p)]
        parts = [f"[0:a]atrim=0:{total:.3f},aformat=channel_layouts=stereo[base]"]
        labels = ["[base]"]
        for i, (seg, st, en, _) in enumerate(active, start=1):
            dur = en - st
            gain = ep.bgm_gain_db if seg.gain_db is None else seg.gain_db
            fi = min(max(0.0, seg.fade_in), dur / 2)
            fo = min(max(0.0, seg.fade_out), dur / 2)
            fo_st = max(0.0, dur - fo)
            ms = max(0, int(round(st * 1000)))
            chain = (f"[{i}:a]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,"
                     f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,volume={gain:.2f}dB")
            if fi > 0.005:
                chain += f",afade=t=in:st=0:d={fi:.3f}"
            if fo > 0.005:
                chain += f",afade=t=out:st={fo_st:.3f}:d={fo:.3f}"
            chain += f",adelay={ms}|{ms}[bs{i}]"
            parts.append(chain)
            labels.append(f"[bs{i}]")
        parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0,"
                     f"aformat=channel_layouts=stereo,apad,atrim=0:{total:.3f}[out]")
        cmd += ["-filter_complex", ";".join(parts), "-map", "[out]", "-c:a", "pcm_s16le",
                "-ar", str(SAMPLE_RATE), "-ac", "2", str(dst)]
        _run_ffmpeg(cmd)
        return dst, True

    if ep.bgm:
        p = project.resolve(ep.bgm)
        if p is None or not p.exists():
            raise MediaError(f"BGM file not found: {ep.bgm}")
        return p, False
    return None


def synthesize_ambience_preset(name: str, dst: Path, *, duration: float = 4.0, target_rms: float = 0.16) -> Path:
    """Generate a seamless, RMS-normalized 48kHz stereo room-tone WAV (cached on disk)."""
    key = name.strip().lower()
    if key not in AMBIENCE_PRESETS:
        raise MediaError(f"unknown ambience preset {name!r} (available: {', '.join(sorted(AMBIENCE_PRESETS))})")
    if dst.exists() and dst.stat().st_size > 44:
        return dst
    rng = random.Random(101 + sum(ord(c) for c in key))
    sr = SAMPLE_RATE
    n = max(sr, int(sr * duration))
    # Simple Paul Kellet pink-noise filter + optional subtle room tone
    b0 = b1 = b2 = lp = 0.0
    raw: list[float] = []
    for i in range(n):
        t = i / sr
        white = rng.uniform(-1.0, 1.0)
        b0 = 0.99765 * b0 + white * 0.0990460
        b1 = 0.96300 * b1 + white * 0.2965164
        b2 = 0.57000 * b2 + white * 1.0526913
        pink = (b0 + b1 + b2 + white * 0.1848) * 0.12
        lp += 0.035 * (pink - lp)
        if key == "indoor":
            val = 0.55 * pink + 0.45 * lp
        elif key == "office":
            hum = 0.06 * math.sin(2 * math.pi * 60.0 * t) + 0.03 * math.sin(2 * math.pi * 120.0 * t)
            val = 0.45 * pink + 0.45 * lp + hum
        elif key == "wind":
            swell = 0.65 + 0.35 * math.sin(2 * math.pi * 0.25 * t)
            val = swell * (0.30 * pink + 0.70 * lp)
        elif key == "hum":
            hum = 0.14 * math.sin(2 * math.pi * 60.0 * t) + 0.07 * math.sin(2 * math.pi * 120.0 * t)
            val = 0.25 * pink + 0.55 * lp + hum
        else:  # city
            mod = 0.8 + 0.2 * math.sin(2 * math.pi * 0.5 * t)
            val = mod * (0.35 * pink + 0.65 * lp)
        raw.append(val)
    # Equal-power crossfade the tail into the head so `-stream_loop -1` has zero clicks or dips
    xf = min(int(sr * 0.25), n // 4)
    for i in range(xf):
        w = i / xf
        raw[i] = raw[i] * math.sin(0.5 * math.pi * w) + raw[n - xf + i] * math.cos(0.5 * math.pi * w)
    samples = raw[:n - xf]
    rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))
    if rms > 1e-6:
        gain = target_rms / rms
        peak = max(abs(s) for s in samples)
        if peak * gain > 0.85:
            gain = 0.85 / peak
        samples = [s * gain for s in samples]
    return _write_stereo_wav(dst, samples)


def resolve_ambience(project: Project, sound: str, cache_dir: Path) -> Path:
    if is_ambience_preset(sound):
        name = ambience_preset_name(sound)
        return synthesize_ambience_preset(name, cache_dir / f"amb_{name}.wav")
    p = project.resolve(sound)
    if p is None or not p.exists():
        raise MediaError(f"ambience audio file not found: {sound}")
    return p


def build_ambience_track(project: Project, ep: Episode, total: float, bdir: Path) -> Path | None:
    """Stitch continuous per-location room tone across shots so cuts never drop into dead digital silence."""
    offs = shot_offsets(ep)
    cache_dir = bdir / "sfx_cache"
    spans: list[tuple[str, float, float, float]] = []  # (amb_spec, gain_db, start_s, end_s)
    for s in ep.shots:
        loc = project.bible.location(s.location)
        amb = (loc.ambience or "").strip()
        if not amb:
            continue
        st = offs[s.id]
        en = st + s.duration
        if spans and spans[-1][0] == amb and abs(spans[-1][1] - loc.ambience_gain_db) < 0.01 and abs(spans[-1][3] - st) < 0.02:
            prev_amb, prev_gain, prev_st, _ = spans[-1]
            spans[-1] = (prev_amb, prev_gain, prev_st, en)
        else:
            spans.append((amb, loc.ambience_gain_db, st, en))
    if not spans:
        return None
    dst = bdir / "ambience.wav"
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate={SAMPLE_RATE}"]
    for amb, _, _, _ in spans:
        wav = resolve_ambience(project, amb, cache_dir)
        cmd += ["-stream_loop", "-1", "-i", str(wav)]
    parts = [f"[0:a]atrim=0:{total:.3f},aformat=channel_layouts=stereo[base]"]
    labels = ["[base]"]
    for i, (_, gain_db, st, en) in enumerate(spans, start=1):
        dur = max(0.05, en - st)
        fade = min(0.35, dur / 2)
        fo_st = max(0.0, dur - fade)
        ms = max(0, int(round(st * 1000)))
        parts.append(
            f"[{i}:a]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,"
            f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,volume={gain_db:.2f}dB,"
            f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={fo_st:.3f}:d={fade:.3f},"
            f"adelay={ms}|{ms}[am{i}]"
        )
        labels.append(f"[am{i}]")
    parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0,"
                 f"aformat=channel_layouts=stereo,apad,atrim=0:{total:.3f}[out]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[out]", "-c:a", "pcm_f32le",
            "-ar", str(SAMPLE_RATE), "-ac", "2", str(dst)]
    _run_ffmpeg(cmd)
    return dst
