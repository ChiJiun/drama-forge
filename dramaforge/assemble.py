"""Edit assembly with ffmpeg: normalize clips -> concat -> mix -> burn subtitles.

Output matches the contest spec: H.264 (yuv420p) MP4, 1080x1920, 24 fps, AAC,
Traditional Chinese subtitles burned into the picture.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .audio import synthesize_episode, write_ass, write_srt
from .ledger import Ledger
from .media import MediaError, letterbox, require_ffmpeg, summary
from .project import Project
from .schema import Episode, OutputSpec
from .sfx import build_bgm_track, build_sfx_track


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

    # 3) voice-over + subtitles
    cues = synthesize_episode(project, ep, log=log)
    vo = build_vo_track(cues, total, bdir / "vo.wav")
    ass = write_ass(cues, spec, bdir / "subs.ass")
    write_srt(cues, bdir / "subs.srt")

    # 4) optional SFX layer + single or multi-segment BGM, then final mix + burn-in
    out = project.p("out", f"ep{ep.number:02d}_final.mp4")
    sfx_wav = build_sfx_track(project, ep, total, bdir)
    bgm_info = build_bgm_track(project, ep, total, bdir)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", picture.name, "-i", vo.name]
    next_idx = 2
    bgm_idx: int | None = None
    bgm_premixed = False
    if bgm_info is not None:
        bgm_path, bgm_premixed = bgm_info
        if not bgm_premixed:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", str(bgm_path)]
        bgm_idx = next_idx
        next_idx += 1
    sfx_idx: int | None = None
    if sfx_wav is not None:
        cmd += ["-i", str(sfx_wav)]
        sfx_idx = next_idx
        next_idx += 1

    sub_filter = f"ass={ass.name}" + (f":fontsdir={fontsdir}" if fontsdir else "")
    has_vo = any(c.audio is not None for c in cues)
    fc = [f"[0:v]{sub_filter}[v]"]
    mix_labels: list[str] = []

    if has_vo:
        split = 3 if bgm_idx is not None else 2
        fc += [f"[1:a]asplit={split}[vo]" + "".join(f"[sc{i}]" for i in range(split - 1)),
               "[0:a]volume=-6dB[nat0]",
               "[nat0][sc0]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=350[nat]"]
        mix_labels += ["[vo]", "[nat]"]
        if bgm_idx is not None:
            gain_part = "" if bgm_premixed else f",volume={ep.bgm_gain_db}dB"
            fc += [f"[{bgm_idx}:a]aresample=48000,aformat=channel_layouts=stereo{gain_part},"
                   f"atrim=0:{total:.3f}[bg0]",
                   "[bg0][sc1]sidechaincompress=threshold=0.03:ratio=8:attack=15:release=500[bg]"]
            mix_labels.append("[bg]")
    elif bgm_idx is not None:
        # Native-dialogue episode with BGM: keep native audio full-scale and duck BGM against it
        gain_part = "" if bgm_premixed else f",volume={ep.bgm_gain_db}dB"
        fc += ["[0:a]asplit=2[nat][sc0]",
               f"[{bgm_idx}:a]aresample=48000,aformat=channel_layouts=stereo{gain_part},"
               f"atrim=0:{total:.3f}[bg0]",
               "[bg0][sc0]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=450[bg]"]
        mix_labels += ["[nat]", "[bg]"]
    else:
        fc.append("[0:a]aformat=channel_layouts=stereo[nat]")
        mix_labels.append("[nat]")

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
