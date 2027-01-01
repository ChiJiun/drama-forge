"""Edit assembly with ffmpeg: normalize clips -> concat -> mix -> burn subtitles.

Output matches the contest spec: H.264 (yuv420p) MP4, 1080x1920, 24 fps, AAC,
Traditional Chinese subtitles burned into the picture.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .audio import shot_offsets, synthesize_episode, write_ass, write_srt
from .ledger import Ledger
from .media import MediaError, letterbox, require_ffmpeg, summary
from .project import Project
from .schema import Episode, OutputSpec
from .sfx import build_ambience_track, build_bgm_track, build_sfx_track

_COLOR_GRADE_FILTERS: dict[str, str] = {
    "none": "",
    "film_neutral": "eq=contrast=1.04:saturation=0.96:gamma=1.01,colorbalance=rs=-0.01:gs=0.0:bs=0.02:rh=0.01:gh=0.0:bh=-0.01",
    "cinema_warm": "eq=contrast=1.06:saturation=0.95:gamma=1.02,colorbalance=rs=0.02:gs=0.0:bs=-0.02:rm=0.02:gm=0.01:bm=-0.02:rh=0.03:gh=0.01:bh=-0.02",
    "cinema_cool": "eq=contrast=1.06:saturation=0.92:gamma=1.0,colorbalance=rs=-0.02:gs=0.01:bs=0.03:rm=-0.01:gm=0.0:bm=0.02:rh=-0.01:gh=0.0:bh=0.02",
    "noir_teal": "eq=contrast=1.10:saturation=0.88:gamma=0.98,colorbalance=rs=-0.03:gs=0.01:bs=0.04:rm=-0.01:gm=0.0:bm=0.02:rh=0.03:gh=0.01:bh=-0.02",
}


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-20:])
        raise MediaError(f"ffmpeg failed:\n{tail}")


def normalize_clip(src: Path, dst: Path, *, start: float, duration: float, spec: OutputSpec,
                   keep_audio: bool) -> Path:
    """Crop-to-fill 9:16, conform fps, trim, and give every clip a stereo 48k track."""
    has_audio = summary(src).get("has_audio", False) and keep_audio
    W, H = spec.width, spec.height
    lb = letterbox(src, start=start, duration=duration)
    if lb:
        # Bars baked in: crop them off, fit the picture, and fill the rest with a
        # blurred, darkened copy so the frame stays full 9:16 without cutting faces.
        w, h, x, y = lb
        vf = (f"crop={w}:{h}:{x}:{y},split[a][b];"
              f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"gblur=sigma=40,eq=brightness=-0.12[bg];"
              f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={spec.fps},setsar=1,format=yuv420p")
    else:
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={W}:{H},fps={spec.fps},setsar=1,format=yuv420p")
    vf += f",tpad=stop_mode=clone:stop_duration={duration:.3f}"  # a clip that is too short: hold its last frame
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(src)]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    cmd += ["-t", f"{duration:.3f}", "-vf", vf]
    if has_audio:
        fade_d = min(0.015, duration / 4)
        fade_out_st = max(0.0, duration - fade_d)
        cmd += ["-af", (f"aresample=48000,aformat=channel_layouts=stereo,apad,atrim=0:{duration:.3f},"
                        f"afade=t=in:st=0:d={fade_d:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f}"),
                "-map", "0:v:0", "-map", "0:a:0"]
    else:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-r", str(spec.fps),
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(dst.with_suffix(".mov"))]
    _run(cmd)
    return dst.with_suffix(".mov")


def build_vo_track(cues, total: float, dst: Path) -> Path:
    voiced = [c for c in cues if c.audio is not None]
    if not voiced:
        _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
              "anullsrc=channel_layout=stereo:sample_rate=48000", "-t", f"{total:.3f}", str(dst)])
        return dst
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for c in voiced:
        cmd += ["-i", str(c.audio)]
    parts = []
    for i, c in enumerate(voiced):
        ms = int(round(c.start * 1000))
        parts.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,adelay={ms}|{ms}[v{i}]")
    mix = "".join(f"[v{i}]" for i in range(len(voiced)))
    parts.append(f"{mix}amix=inputs={len(voiced)}:normalize=0:dropout_transition=0,"
                 f"apad=whole_dur={total:.3f},atrim=0:{total:.3f}[out]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[out]", "-t", f"{total:.3f}", "-c:a", "pcm_s16le", str(dst)]
    _run(cmd)
    return dst


def build_native_audio_track(project: Project, ep: Episode, total: float, bdir: Path) -> Path | None:
    """Build an overlapping 32-bit float native-audio track when any shot uses `l_cut > 0`."""
    if not any(s.l_cut > 0 and s.keep_native_audio for s in ep.shots):
        return None
    offs = shot_offsets(ep)
    items: list[tuple[float, Path, float, float, float, float]] = []  # (at, src, trim_start, dur, fi, fo)
    for s in ep.shots:
        if not s.keep_native_audio or not s.selected_take:
            continue
        src = project.resolve(s.selected_take)
        info = summary(src)
        if not info.get("has_audio", False):
            continue
        clip_dur = float(info.get("duration", 0.0))
        if s.trim_start >= clip_dur - 0.05:
            continue
        avail = max(0.0, clip_dur - s.trim_start)
        want = min(s.duration + max(0.0, s.l_cut), avail, max(0.0, total - offs[s.id]))
        if want <= 0.05:
            continue
        actual_tail = max(0.0, want - s.duration)
        fi = min(0.015, want / 4.0)
        fo = min(0.15, actual_tail / 2.0) if actual_tail > 0.03 else min(0.015, want / 4.0)
        if fi + fo > want:
            scale = (want * 0.99) / (fi + fo)
            fi *= scale
            fo *= scale
        items.append((offs[s.id], src, s.trim_start, want, fi, fo))
    dst = bdir / "native_lcut.wav"
    if not items:
        _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
              "anullsrc=channel_layout=stereo:sample_rate=48000", "-t", f"{total:.3f}",
              "-c:a", "pcm_f32le", str(dst)])
        return dst
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    for _, src, _, _, _, _ in items:
        cmd += ["-i", str(src)]
    parts = [f"[0:a]atrim=0:{total:.3f},aformat=channel_layouts=stereo[base]"]
    labels = ["[base]"]
    for i, (at, _, ts, dur, fi, fo) in enumerate(items, start=1):
        fo_st = max(0.0, dur - fo)
        ms = max(0, int(round(at * 1000)))
        parts.append(
            f"[{i}:a]atrim=start={ts:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS,"
            f"aresample=48000,aformat=channel_layouts=stereo,"
            f"afade=t=in:st=0:d={fi:.3f},afade=t=out:st={fo_st:.3f}:d={fo:.3f},"
            f"adelay={ms}|{ms}[nl{i}]"
        )
        labels.append(f"[nl{i}]")
    parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0,"
                 f"aformat=channel_layouts=stereo,apad,atrim=0:{total:.3f}[out]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[out]", "-c:a", "pcm_f32le",
            "-ar", "48000", "-ac", "2", str(dst)]
    _run(cmd)
    return dst


def held_seconds(project: Project, shot) -> float:
    """How long the last frame has to stand still because the clip is too short for its shot (0: not at all)."""
    try:
        short = shot.trim_start + shot.duration - summary(project.resolve(shot.selected_take))["duration"]
    except MediaError:  # an unreadable clip is for `build` to report
        return 0.0
    return short if short > 0.15 else 0.0


def assemble_episode(project: Project, ep: Episode, *, fontsdir: str | None = None,
                     log=print) -> Path:
    require_ffmpeg()
    spec = project.config.spec
    bdir = project.build_dir(ep.number)
    missing = [s.id for s in ep.shots if not s.selected_take]
    if missing:
        raise MediaError(f"no selected take for: {', '.join(missing)} (run gen / select)")

    # 1) normalize every selected take
    clips = []
    for s in ep.shots:
        src = project.resolve(s.selected_take)
        if held := held_seconds(project, s):
            log(f"  {s.id}: the clip ends {held:.1f}s before the shot does; the last frame is held")
        clips.append(normalize_clip(src, bdir / f"{s.id}", start=s.trim_start, duration=s.duration,
                                    spec=spec, keep_audio=s.keep_native_audio))
    # 2) concat (all intermediates share codec params)
    lst = bdir / "concat.txt"
    lst.write_text("".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")
    picture = bdir / "picture.mov"
    _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst.name,
          "-c", "copy", picture.name], cwd=bdir)
    total = ep.duration

    # 3) voice-over + subtitles (with optional animated HUD overlays)
    cues = synthesize_episode(project, ep, log=log)
    vo = build_vo_track(cues, total, bdir / "vo.wav")
    ass = write_ass(cues, spec, bdir / "subs.ass", ep=ep)
    write_srt(cues, bdir / "subs.srt")

    # 4) optional L-cut native track, SFX layer, per-location room tone, and BGM, then final mix + grade + burn-in
    out = project.p("out", f"ep{ep.number:02d}_final.mp4")
    lcut_wav = build_native_audio_track(project, ep, total, bdir)
    sfx_wav = build_sfx_track(project, ep, total, bdir)
    amb_wav = build_ambience_track(project, ep, total, bdir)
    bgm_info = build_bgm_track(project, ep, total, bdir)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", picture.name, "-i", vo.name]
    next_idx = 2
    nat_src = "[0:a]"
    if lcut_wav is not None:
        cmd += ["-i", str(lcut_wav)]
        nat_src = f"[{next_idx}:a]"
        next_idx += 1
    bgm_idx: int | None = None
    bgm_premixed = False
    if bgm_info is not None:
        bgm_path, bgm_premixed = bgm_info
        if not bgm_premixed:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", str(bgm_path)]
        bgm_idx = next_idx
        next_idx += 1
    amb_idx: int | None = None
    if amb_wav is not None:
        cmd += ["-i", str(amb_wav)]
        amb_idx = next_idx
        next_idx += 1
    sfx_idx: int | None = None
    if sfx_wav is not None:
        cmd += ["-i", str(sfx_wav)]
        sfx_idx = next_idx
        next_idx += 1

    v_filters: list[str] = []
    if spec.lut_file:
        lut_path = project.resolve(spec.lut_file)
        if lut_path is None or not lut_path.exists():
            raise MediaError(f"LUT file not found: {spec.lut_file}")
        shutil.copy2(lut_path, bdir / "grade.cube")
        v_filters.append("lut3d=file=grade.cube")
    elif spec.color_grade and spec.color_grade != "none":
        grade_f = _COLOR_GRADE_FILTERS.get(spec.color_grade, "")
        if grade_f:
            v_filters.append(grade_f)
    if spec.film_grain > 0:
        v_filters.append(f"noise=alls={spec.film_grain}:allf=t+u")
    sub_filter = f"ass={ass.name}" + (f":fontsdir={fontsdir}" if fontsdir else "")
    v_filters.append(sub_filter)
    has_vo = any(c.audio is not None for c in cues)
    fc = [f"[0:v]{','.join(v_filters)}[v]"]
    mix_labels: list[str] = []

    if has_vo:
        # Keep native protagonist dialogue at full 0dB (only duck it during active VO bursts),
        # and duck BGM against BOTH VO and native dialogue so neither is ever buried by music.
        vo_chain = "[1:a]aresample=48000,aformat=channel_layouts=stereo"
        if spec.vo_reverb:
            vo_chain += ",aecho=0.8:0.86:32|64:0.16|0.08"
        vo_chain += ",asplit=3[vo][vo_sc_nat][vo_sc_mix]"
        fc += [
            vo_chain,
            f"{nat_src}aresample=48000,aformat=channel_layouts=stereo[nat_raw]",
            "[nat_raw][vo_sc_nat]sidechaincompress=threshold=0.04:ratio=4:attack=12:release=250[nat_ducked]",
        ]
        need_speech_bus = bgm_idx is not None or amb_idx is not None
        if need_speech_bus:
            bus_splits = (1 if bgm_idx is not None else 0) + (1 if amb_idx is not None else 0)
            fc += [
                "[nat_ducked]asplit=2[nat][nat_sc_mix]",
                "[vo_sc_mix][nat_sc_mix]amix=inputs=2:normalize=0:duration=first"
                + (f",asplit={bus_splits}" + "".join(f"[sp{i}]" for i in range(bus_splits))
                   if bus_splits > 1 else "[sp0]"),
            ]
        else:
            fc += ["[nat_ducked]anull[nat]", "[vo_sc_mix]anullsink"]
        mix_labels += ["[vo]", "[nat]"]
        sp_cursor = 0
        if bgm_idx is not None:
            gain_part = "" if bgm_premixed else f",volume={ep.bgm_gain_db}dB"
            fc += [f"[{bgm_idx}:a]aresample=48000,aformat=channel_layouts=stereo{gain_part},"
                   f"atrim=0:{total:.3f}[bg0]",
                   f"[bg0][sp{sp_cursor}]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=400[bg]"]
            mix_labels.append("[bg]")
            sp_cursor += 1
        if amb_idx is not None:
            fc += [f"[{amb_idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[amb0]",
                   f"[amb0][sp{sp_cursor}]sidechaincompress=threshold=0.03:ratio=3:attack=20:release=350[amb]"]
            mix_labels.append("[amb]")
    elif bgm_idx is not None:
        # Native-dialogue episode with BGM: keep native audio full-scale and duck BGM against it
        gain_part = "" if bgm_premixed else f",volume={ep.bgm_gain_db}dB"
        fc += [f"{nat_src}asplit=2[nat][sc0]",
               f"[{bgm_idx}:a]aresample=48000,aformat=channel_layouts=stereo{gain_part},"
               f"atrim=0:{total:.3f}[bg0]",
               "[bg0][sc0]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=450[bg]"]
        mix_labels += ["[nat]", "[bg]"]
        if amb_idx is not None:
            fc.append(f"[{amb_idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[amb]")
            mix_labels.append("[amb]")
    else:
        fc.append(f"{nat_src}aformat=channel_layouts=stereo[nat]")
        mix_labels.append("[nat]")
        if amb_idx is not None:
            fc.append(f"[{amb_idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[amb]")
            mix_labels.append("[amb]")

    if sfx_idx is not None:
        fc.append(f"[{sfx_idx}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[sfx]")
        mix_labels.append("[sfx]")

    if len(mix_labels) == 1:
        fc.append(f"{mix_labels[0]}aformat=channel_layouts=stereo,loudnorm=I=-16:TP=-1.5:LRA=11,"
                  f"aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[a]")
    else:
        fc.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:normalize=0:duration=first,"
                  f"aformat=channel_layouts=stereo,loudnorm=I=-16:TP=-1.5:LRA=11,"
                  f"aresample=48000,aformat=channel_layouts=stereo,atrim=0:{total:.3f}[a]")
    cmd += ["-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]",
            "-c:v", spec.video_codec, "-preset", spec.preset, "-crf", str(spec.crf), "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-profile:v", "high", "-r", str(spec.fps), "-c:a", "aac", "-b:a", spec.audio_bitrate,
            "-ar", "48000", "-movflags", "+faststart", "-t", f"{total:.3f}", "final.mp4"]
    _run(cmd, cwd=bdir)
    try:
        os.replace(bdir / "final.mp4", out)  # only a finished file counts as built
    except OSError as e:
        raise MediaError(f"can't replace {out}: close the player that has it open, then build again. "
                         f"The new cut is ready in {bdir / 'final.mp4'} ({e.strerror})") from e

    # 5) mark the takes that made the cut in the process log
    Ledger(project.root).mark_selected(
        {s.selected_take for s in ep.shots if s.selected_take}
        | {c.audio.resolve().relative_to(project.root).as_posix() for c in cues if c.audio})
    log(f"  wrote {out.relative_to(project.root)}")
    return out


def check_spec(path: Path, spec: OutputSpec) -> list[str]:
    info = summary(path)
    problems = []
    if info.get("vcodec") != "h264":
        problems.append(f"video codec {info.get('vcodec')} (need h264)")
    if (info.get("width"), info.get("height")) != (spec.width, spec.height):
        problems.append(f"size {info.get('width')}x{info.get('height')} (need {spec.width}x{spec.height})")
    if abs(info.get("fps", 0) - spec.fps) > 0.01:
        problems.append(f"fps {info.get('fps')} (need {spec.fps})")
    if info.get("pix_fmt") != "yuv420p":
        problems.append(f"pix_fmt {info.get('pix_fmt')} (need yuv420p)")
    d = info["duration"]
    if not (spec.min_seconds <= d <= spec.max_seconds):
        problems.append(f"duration {d:.2f}s (need {spec.min_seconds}-{spec.max_seconds}s)")
    if not info.get("has_audio"):
        problems.append("no audio track")
    return problems
