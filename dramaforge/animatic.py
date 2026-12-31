"""0-credit voiced animatic generator (`out/epNN_animatic.mp4`).

Builds a playable 9:16 preview before spending a single video generation credit:
  1. Visual fallback chain per shot:
     - `still` shots -> rendered via TextCardVideo (0 credits)
     - existing `shot.first_frame` -> animated with ffmpeg zoompan (Ken Burns)
     - no image yet -> 9:16 director sketch card (blurred location plate or dark gradient,
       framing silhouette, camera motion cue, bottom subtitle safe-zone box, top HUD)
  2. Full-dialogue 0-credit voice preview (`voice_preview=True`):
     - synthesizes BOTH `vo` and `native` lines (preferring `spoken_text or text`) into an
       isolated cache `build/epNN/animatic_audio/` (never touches `audio/` or `ledger.jsonl`)
     - prefers free Taiwan Mandarin `edge-tts`, falls back gracefully to `mock` offline
  3. Mixes ambience, SFX cues, and BGM / BGM segments, burns Traditional Chinese ASS subtitles
     plus a compact top-left shot ID + timecode HUD.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from .assemble import build_vo_track
from .audio import READ_RATE, Cue, shot_offsets, write_ass
from .media import MediaError, audio_duration, require_ffmpeg
from .project import Project
from .providers import tts_provider
from .providers.base import ProviderError, TTSRequest, VideoRequest
from .providers.textcard import TextCardVideo
from .schema import Episode, OutputSpec, Shot
from .sfx import build_ambience_track, build_bgm_track, build_sfx_track

SIZE_ZH: dict[str, str] = {
    "ECU": "大特寫",
    "CU": "特寫",
    "MCU": "胸上近景",
    "MS": "腰上中景",
    "MLS": "膝上中遠景",
    "LS": "全身遠景",
    "ELS": "大遠景",
    "OTS": "過肩視角",
    "POV": "主觀視角",
    "INSERT": "物件/字卡",
}

_FEMALE_RE = re.compile(r"女|媽|姐|妹|阿姨|嬸|太太|小姐|少女|female|woman|girl|mother", re.I)
_MALE_RE = re.compile(r"男|爸|哥|弟|叔|伯|先生|少年|male|man|boy|father", re.I)


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-15:])
        raise MediaError(f"ffmpeg animatic failed:\n{tail}")


def _load_cjk_font(size: int):
    """Load a CJK-capable TrueType font for Pillow sketch cards, with safe fallback."""
    from PIL import ImageFont  # type: ignore
    bundled = Path(__file__).resolve().parent / "fonts"
    candidates: list[Path] = []
    if bundled.exists():
        candidates.extend(sorted(bundled.glob("*NotoSansTC*")))
        candidates.extend(sorted(bundled.glob("*.ttf")))
        candidates.extend(sorted(bundled.glob("*.otf")))
    candidates.extend([
        Path("C:/Windows/Fonts/msjh.ttc"),
        Path("C:/Windows/Fonts/msjhbd.ttc"),
        Path("C:/Windows/Fonts/mingliu.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansTC-Regular.ttf"),
    ])
    for fp in candidates:
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _guess_tw_voice(project: Project, speaker: str) -> str:
    if speaker == "narrator":
        return "zh-TW-HsiaoYuNeural"
    c = next((ch for ch in project.bible.characters if ch.id == speaker), None)
    if c is None:
        return "zh-TW-HsiaoYuNeural"
    v = str((c.voice or {}).get("voice") or "")
    if v.lower().startswith("zh-tw-"):
        return v
    blob = f"{c.name or ''} {c.description or ''} {(c.voice or {}).get('style', '')}"
    if _FEMALE_RE.search(blob) and not _MALE_RE.search(blob):
        return "zh-TW-HsiaoChenNeural"
    if _MALE_RE.search(blob):
        return "zh-TW-YunJheNeural"
    return "zh-TW-HsiaoYuNeural"


def _render_sketch_card(project: Project, shot: Shot, out_png: Path, width: int, height: int) -> Path:
    """Render a 9:16 director storyboard sketch card (Pillow if installed, else ffmpeg)."""
    loc = next((x for x in project.bible.locations if x.id == shot.location), None)
    plate_path: Path | None = None
    if shot.location_plate and shot.location_plate.strip().lower() not in {"none", "omit", "off"}:
        cand = project.resolve(shot.location_plate)
        if cand.exists():
            plate_path = cand
    if plate_path is None and loc is not None:
        for r in loc.ref_images:
            cand = project.resolve(r)
            if cand.exists():
                plate_path = cand
                break

    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont  # type: ignore
        if plate_path is not None:
            im = Image.open(plate_path).convert("RGB")
            ratio = max(width / im.width, height / im.height)
            im = im.resize((max(1, int(im.width * ratio)), max(1, int(im.height * ratio))))
            left = (im.width - width) // 2
            top = (im.height - height) // 2
            im = im.crop((left, top, left + width, top + height))
            im = im.filter(ImageFilter.GaussianBlur(radius=12))
            overlay = Image.new("RGB", (width, height), (14, 18, 28))
            im = Image.blend(im, overlay, 0.55)
        else:
            im = Image.new("RGB", (width, height), (20, 24, 36))
        draw = ImageDraw.Draw(im)

        # Framing silhouette scaled by shot size
        cx, cy = width // 2, int(height * 0.42)
        scale_map = {"ECU": 0.42, "CU": 0.34, "MCU": 0.28, "MS": 0.22, "MLS": 0.17, "LS": 0.13, "ELS": 0.08}
        r = int(width * scale_map.get(shot.size, 0.22))
        if shot.size == "INSERT":
            box = [cx - int(width * 0.28), cy - int(height * 0.10), cx + int(width * 0.28), cy + int(height * 0.10)]
            draw.rectangle(box, outline=(250, 204, 21), width=3)
        else:
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(147, 197, 253), width=3)
            sw = int(r * 1.9)
            sh = int(r * 1.4)
            draw.arc([cx - sw, cy + int(r * 0.6), cx + sw, cy + int(r * 0.6) + sh * 2], 180, 360,
                     fill=(147, 197, 253), width=3)
            if len(shot.characters) >= 2 or shot.size == "OTS":
                r2 = int(r * 0.78)
                cx2 = int(width * 0.26) if shot.size == "OTS" else int(width * 0.72)
                draw.ellipse([cx2 - r2, cy + 12 - r2, cx2 + r2, cy + 12 + r2], outline=(196, 181, 253), width=2)

        # Subtitle safe-zone dashed box (bottom 520/1920 ~ 27%)
        safe_y = int(height * (1.0 - 520.0 / 1920.0))
        margin = int(width * 0.06)
        for x in range(margin, width - margin, 18):
            draw.line([(x, safe_y), (min(x + 10, width - margin), safe_y)], fill=(248, 113, 113), width=2)
        draw.rectangle([margin, safe_y, width - margin, height - margin], outline=(127, 29, 29), width=1)

        # Top HUD bar
        draw.rectangle([0, 0, width, int(height * 0.095)], fill=(10, 14, 24))
        font_hud = _load_cjk_font(max(14, int(width * 0.032)))
        font_sub = _load_cjk_font(max(12, int(width * 0.025)))
        hud = f"{shot.id} | {shot.duration:.1f}s | {shot.size} ({SIZE_ZH.get(shot.size, shot.size)})"
        if shot.resolution == "720p":
            hud += " | 720p Hero"
        draw.text((14, 12), hud, fill=(241, 245, 249), font=font_hud)
        if shot.camera:
            draw.text((14, int(height * 0.048)), f"CAM: {shot.camera[:44]}", fill=(148, 163, 184), font=font_sub)

        # Action / env_motion labels
        act = (shot.action or "").strip()[:48]
        draw.text((margin, safe_y - int(height * 0.055)), act, fill=(226, 232, 240), font=font_sub)
        raw_env = shot.env_motion if shot.env_motion is not None else (loc.env_motion if loc else "")
        eff_env = (raw_env or "").strip()
        if eff_env.lower() in {"none", "off"}:
            eff_env = ""
        env_txt = f"ENV: {eff_env[:44]}" if eff_env else "ENV: (none)"
        draw.text((margin, safe_y + 10), env_txt, fill=(134, 239, 172) if eff_env else (251, 191, 36), font=font_sub)

        out_png.parent.mkdir(parents=True, exist_ok=True)
        im.save(out_png)
        return out_png
    except ImportError:
        # Pure ffmpeg fallback (zero third-party Python packages required)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        safe_y = int(height * (1.0 - 520.0 / 1920.0))
        if plate_path is not None:
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                  f"gblur=sigma=12,eq=brightness=-0.25,"
                  f"drawbox=x=0:y=0:w={width}:h={int(height * 0.08)}:color=black@0.75:t=fill,"
                  f"drawbox=x=20:y={safe_y}:w={width - 40}:h={height - safe_y - 20}:color=red@0.35:t=2")
            _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(plate_path),
                  "-vf", vf, "-frames:v", "1", str(out_png)])
        else:
            vf = (f"drawbox=x=0:y=0:w={width}:h={int(height * 0.08)}:color=black@0.75:t=fill,"
                  f"drawbox=x={int(width * 0.25)}:y={int(height * 0.28)}:w={int(width * 0.5)}:h={int(height * 0.28)}:color=0x60a5fa@0.5:t=3,"
                  f"drawbox=x=20:y={safe_y}:w={width - 40}:h={height - safe_y - 20}:color=red@0.4:t=2")
            _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                  "-i", f"color=c=0x141824:s={width}x{height}:d=0.1",
                  "-vf", vf, "-frames:v", "1", str(out_png)])
        return out_png


def _zoompan_expr(camera: str, frames: int, width: int, height: int, fps: int) -> str:
    cam = (camera or "").lower()
    f = max(1, int(frames))
    denom = max(1, f - 1)
    prog = f"min(1,on/{denom})"
    if any(k in cam for k in ("pull-back", "pull back", "zoom out", "拉遠", "後拉")):
        z = f"1.08-0.08*({prog})"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif any(k in cam for k in ("push-in", "push in", "zoom in", "推近", "前推", "推鏡")):
        z = f"1.00+0.08*({prog})"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif any(k in cam for k in ("left to right", "左下往右上", "tracking", "pan", "橫移", "跟拍")):
        z = "1.10"
        x = f"(iw-iw/zoom)*({prog})"
        y = f"(ih-ih/zoom)*(1-{prog})" if "左下往右上" in cam or "bottom-left" in cam else "ih/2-(ih/zoom/2)"
    elif any(k in cam for k in ("tilt up", "上搖", "仰搖")):
        z = "1.08"
        x = "iw/2-(iw/zoom/2)"
        y = f"(ih-ih/zoom)*(1-{prog})"
    else:
        z = f"1.00+0.03*({prog})"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    return f"zoompan=z='{z}':x='{x}':y='{y}':d={f}:s={width}x{height}:fps={fps}"


def _synthesize_preview_cues(project: Project, ep: Episode, cache_dir: Path,
                             voice_preview: bool, log=print) -> list[Cue]:
    """Synthesize both VO and native lines into an isolated animatic cache (0 credits, no ledger)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    offs = shot_offsets(ep)
    cues: list[Cue] = []
    edge_prov = tts_provider("edge-tts")
    mock_prov = tts_provider("mock")
    use_edge = voice_preview and edge_prov.available() and set(project.config.tts_providers) != {"mock"}

    for shot in ep.shots:
        shot_end = offs[shot.id] + shot.duration
        lines = sorted(shot.lines, key=lambda ln: ln.start)
        for i, ln in enumerate(lines):
            lead = shot.j_cut if (i == 0 and ln.mode == "vo") else 0.0
            start = max(0.0, offs[shot.id] + ln.start - lead)
            nxt = offs[shot.id] + lines[i + 1].start if i + 1 < len(lines) else shot_end
            if cues and cues[-1].shot != shot.id and cues[-1].end > start:
                cues[-1].end = max(cues[-1].start + 0.2, start)
            spoken = (ln.spoken_text or ln.text).strip()
            if voice_preview and ln.mode in {"vo", "native"} and spoken:
                voice = _guess_tw_voice(project, ln.speaker)
                sig = hashlib.sha1(f"{use_edge}|{voice}|{ln.style}|{spoken}".encode("utf-8")).hexdigest()[:12]
                wav = cache_dir / f"{shot.id}_L{i + 1:02d}_{sig}.wav"
                if not wav.exists():
                    ok = False
                    if use_edge:
                        for v_try in (voice, "zh-TW-HsiaoYuNeural"):
                            try:
                                edge_prov.synthesize(TTSRequest(text=spoken, voice=v_try, style=ln.style), wav)
                                ok = True
                                break
                            except (ProviderError, OSError):
                                continue
                    if not ok:
                        try:
                            mock_prov.synthesize(TTSRequest(text=spoken, voice=ln.speaker, style=ln.style), wav)
                            ok = True
                        except (ProviderError, OSError) as e:
                            log(f"  animatic audio warning {shot.id} L{i + 1}: {e}")
                if wav.exists():
                    dur = audio_duration(wav)
                    end = min(start + dur, max(nxt, start + 0.8)) if i + 1 < len(lines) else start + dur
                    cues.append(Cue(start, end, ln.text, "Dialogue", wav, shot.id, start + dur))
                    continue
            dur = max(0.8, len(ln.text) / READ_RATE)
            end = min(start + dur, nxt)
            cues.append(Cue(start, end, ln.text, "Caption" if ln.mode == "caption" else "Dialogue", None, shot.id, end))
    return cues


def build_animatic(project: Project, ep: Episode, *, voice_preview: bool = True,
                   width: int = 540, height: int = 960, log=print) -> Path:
    """Build a 0-credit voiced animatic at `out/epNN_animatic.mp4`."""
    require_ffmpeg()
    if not ep.shots:
        raise MediaError(f"ep{ep.number:02d} has no shots to render")
    spec = project.config.spec
    fps = spec.fps
    bdir = project.build_dir(ep.number)
    adir = bdir / "animatic_clips"
    adir.mkdir(parents=True, exist_ok=True)
    card_provider = TextCardVideo()

    clips: list[Path] = []
    for idx, s in enumerate(ep.shots, start=1):
        clip = adir / f"{idx:03d}_{s.id}.mov"
        if s.kind == "still":
            raw_card = adir / f"{idx:03d}_{s.id}_card.mp4"
            try:
                card_provider.generate(
                    VideoRequest(episode=ep.number, shot_id=s.id, prompt=(s.notes or "").strip(), seconds=s.duration,
                                 aspect_ratio="9:16", resolution=f"{height}p", kind="still",
                                 first_frame=str(project.resolve(s.first_frame)) if s.first_frame else None),
                    raw_card,
                )
                vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p"
                _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_card),
                      "-t", f"{s.duration:.3f}", "-vf", vf,
                      "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-r", str(fps), "-an", str(clip)])
            except ProviderError as e:
                log(f"  animatic still fallback {s.id}: {e}")
                src_img = _render_sketch_card(project, s, adir / f"{idx:03d}_{s.id}_sketch.png", width, height)
                vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p"
                _run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(src_img),
                      "-t", f"{s.duration:.3f}", "-vf", vf,
                      "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-r", str(fps), "-an", str(clip)])
        else:
            if s.first_frame and project.resolve(s.first_frame).exists():
                src_img = project.resolve(s.first_frame)
            else:
                src_img = _render_sketch_card(project, s, adir / f"{idx:03d}_{s.id}_sketch.png", width, height)
            frames = max(1, int(round(s.duration * fps)))
            zp = _zoompan_expr(s.camera, frames, width, height, fps)
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                  f"{zp},setsar=1,format=yuv420p")
            _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src_img),
                  "-vf", vf, "-t", f"{s.duration:.3f}",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-r", str(fps), "-an", str(clip)])
        clips.append(clip)

    concat_txt = adir / "concat.txt"
    concat_lines = [f"file '{c.resolve().as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for c in clips]
    concat_txt.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
    video_only = adir / "video.mov"
    _run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
          "-c", "copy", str(video_only)])

    total = ep.duration
    cues = _synthesize_preview_cues(project, ep, bdir / "animatic_audio", voice_preview, log=log)
    vo_wav = build_vo_track(cues, total, adir / "vo.wav")

    # Scaled OutputSpec for subtitles so font size & bottom margin match the preview resolution
    scale_ratio = height / float(spec.height)
    preview_spec = OutputSpec(
        width=width,
        height=height,
        fps=fps,
        subtitle_font=spec.subtitle_font,
        subtitle_font_size=max(20, int(round(spec.subtitle_font_size * scale_ratio))),
        subtitle_margin_v=max(80, int(round(spec.subtitle_margin_v * scale_ratio))),
    )
    ass_path = write_ass(cues, preview_spec, adir / "subs.ass")

    # Optional ambience, SFX, BGM layers (0 credits)
    amb_wav = build_ambience_track(project, ep, total, adir / "ambience.wav")
    sfx_wav = build_sfx_track(project, ep, total, adir / "sfx.wav")
    bgm_wav = build_bgm_track(project, ep, total, adir / "bgm.wav")

    inputs = ["-i", str(video_only), "-i", str(vo_wav)]
    filter_parts: list[str] = ["[1:a]aresample=48000,aformat=channel_layouts=stereo[vo]"]
    mix_labels = ["[vo]"]
    idx_in = 2
    if amb_wav is not None:
        inputs += ["-i", str(amb_wav)]
        filter_parts.append(f"[{idx_in}:a]aresample=48000,aformat=channel_layouts=stereo[amb]")
        mix_labels.append("[amb]")
        idx_in += 1
    if sfx_wav is not None:
        inputs += ["-i", str(sfx_wav)]
        filter_parts.append(f"[{idx_in}:a]aresample=48000,aformat=channel_layouts=stereo[sfx]")
        mix_labels.append("[sfx]")
        idx_in += 1
    if bgm_wav is not None:
        inputs += ["-i", str(bgm_wav)]
        filter_parts.append(f"[{idx_in}:a]aresample=48000,aformat=channel_layouts=stereo,volume=-4dB[bgm]")
        mix_labels.append("[bgm]")
        idx_in += 1

    if len(mix_labels) == 1:
        filter_parts.append("[vo]alimiter=limit=0.95[aout]")
    else:
        filter_parts.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:normalize=0:dropout_transition=0,"
                            f"alimiter=limit=0.95[aout]")

    # Burn subtitles inside filter_complex (never mix -vf with -filter_complex) using cwd-relative filename
    ass_esc = ass_path.name.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    filter_parts.append(f"[0:v:0]ass='{ass_esc}',format=yuv420p[vout]")
    out = project.p("out", f"ep{ep.number:02d}_animatic.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs,
           "-filter_complex", ";".join(filter_parts),
           "-map", "[vout]", "-map", "[aout]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", str(fps),
           "-c:a", "aac", "-b:a", "128k", "-t", f"{total:.3f}",
           str(out.resolve())]
    _run(cmd, cwd=adir)
    log(f"wrote {out.relative_to(project.root)} ({width}x{height}, {total:.1f}s, 0 credits)")
    return out
