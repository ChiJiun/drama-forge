"""Automated audio/ASR & Vision QA loop for picked takes.

Three layers (each optional / pluggable, zero paid calls unless opted in):
  1. Pure-ffmpeg native-dialogue heuristics: catches missing/silent dialogue and clipped
     sentence tails (still loud in the final 0.15s). Works everywhere offline.
  2. ASR verification (`--asr`): transcribes native dialogue via local Whisper CLI/Python
     or Gemini multimodal audio, compares against `shot.lines` with difflib similarity.
  3. Vision verification (`--vision`): evaluates `review.sheet` (frames + reference sheets)
     via Gemini Vision or an injected callback to flag face drift, garbled text, or prompt miss.

With `--apply`, verdicts are written via `review.record_look`, automatically unpicking
failed takes so the next `dramaforge gen` regenerates them.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .media import MediaError, require_ffmpeg, summary
from .project import Project
from .review import expected, record_look, sheet
from .schema import Episode, Shot

_PUNCT_RE = re.compile(r"[\s，。！？；：、…「」『』（）()【】《》\"'.,!?;:\-—~·]+")

TranscribeFn = Callable[[Path, str], str]
VisionFn = Callable[[Path, str], tuple[bool, float, list[str]]]


@dataclass
class ShotQA:
    shot_id: str
    passed: bool
    score: float
    issues: list[str] = field(default_factory=list)
    transcript: str = ""
    visual_notes: str = ""


def normalize_zh(text: str) -> str:
    return _PUNCT_RE.sub("", text.strip().lower())


def text_similarity(expected_text: str, actual_text: str) -> float:
    a, b = normalize_zh(expected_text), normalize_zh(actual_text)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return round(difflib.SequenceMatcher(None, a, b).ratio(), 3)


def _mean_volume_db(path: Path, *, start: float, duration: float) -> float | None:
    if duration <= 0.01:
        return None
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-vn",
         "-af", f"atrim=start={start:.3f}:duration={duration:.3f},asetpts=PTS-STARTPTS,volumedetect",
         "-f", "null", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", proc.stderr)
    return float(m.group(1)) if m else None


def _detect_video_defects(path: Path, *, start: float, duration: float) -> list[str]:
    """Catch accidental black-frame flashes (>=0.2s) and frozen-frame stalls (>=1.0s) offline."""
    if duration <= 0.25:
        return []
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(path), "-an",
         "-vf", "blackdetect=d=0.2:pix_th=0.10,freezedetect=n=0.003:d=1.0", "-f", "null", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    defects: list[str] = []
    if m := re.search(r"black_duration:([\d.]+)", proc.stderr):
        defects.append(f"black frames detected ({float(m.group(1)):.2f}s)")
    if m := re.search(r"freeze_duration:\s*([\d.]+)", proc.stderr):
        defects.append(f"frozen video detected ({float(m.group(1)):.2f}s)")
    return defects


def check_final_audio(
    path: Path,
    *,
    max_gap: float = 1.0,
    max_silence_ratio: float = 0.15,
    noise_db: float = -45.0,
) -> list[str]:
    """Scan a built episode MP4 for missing audio or dead-air silence gaps (including trailing EOF silence)."""
    require_ffmpeg()
    info = summary(path)
    if not info.get("has_audio"):
        return ["final video has no audio stream"]
    dur = float(info.get("duration", 0.0))
    if dur <= 0.1:
        return []
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-vn",
         "-af", f"silencedetect=noise={noise_db:.1f}dB:d=0.4", "-f", "null", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    gaps: list[tuple[float, float, float]] = []  # (duration, start, end)
    cur_start: float | None = None
    for line in proc.stderr.splitlines():
        m_start = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m_start:
            cur_start = max(0.0, float(m_start.group(1)))
            continue
        m_end = re.search(r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", line)
        if m_end:
            end_t = float(m_end.group(1))
            gap_d = float(m_end.group(2))
            start_t = cur_start if cur_start is not None else max(0.0, end_t - gap_d)
            gaps.append((gap_d, start_t, end_t))
            cur_start = None
    # Trailing silence running to EOF emits silence_start without silence_duration.
    if cur_start is not None and dur > cur_start:
        gaps.append((dur - cur_start, cur_start, dur))
    if not gaps:
        return []
    total_sil = sum(g[0] for g in gaps)
    ratio = total_sil / dur
    long_gaps = [g for g in gaps if g[0] >= max_gap]
    issues: list[str] = []
    if ratio > max_silence_ratio:
        issues.append(f"dead-air silence {total_sil:.1f}s / {dur:.1f}s ({ratio:.0%} > {max_silence_ratio:.0%}) -> add BGM or Location.ambience")
    if long_gaps:
        longest_d, g_st, g_en = max(long_gaps, key=lambda g: g[0])
        issues.append(f"{len(long_gaps)} silence gap(s) >= {max_gap:.1f}s (longest {longest_d:.2f}s at {g_st:.1f}s-{g_en:.1f}s)")
    return issues


def _extract_audio_16k(src: Path, dst: Path, *, start: float, duration: float) -> Path:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}",
         "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise MediaError(f"audio extract failed for {src.name}: {proc.stderr.strip()}")
    return dst


def _whisper_transcribe(wav: Path, language: str = "zh") -> str:
    """Transcribe with local `whisper` CLI or `faster_whisper` Python package if installed."""
    cli = shutil.which("whisper")
    if cli:
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [cli, str(wav), "--language", language, "--model", "base",
                 "--output_format", "txt", "--output_dir", td],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            )
            if proc.returncode != 0:
                raise MediaError(f"whisper CLI failed: {proc.stderr.strip()[:200]}")
            txt = Path(td) / f"{wav.stem}.txt"
            return txt.read_text(encoding="utf-8").strip() if txt.exists() else ""
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise MediaError("no local Whisper installed (`pip install openai-whisper` or `faster-whisper`)") from e
    model = WhisperModel("base", device="cpu", compute_type="int8")
    segs, _ = model.transcribe(str(wav), language=language)
    return "".join(seg.text for seg in segs).strip()


def _gemini_transcribe(wav: Path, language: str = "zh") -> str:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise MediaError("GEMINI_API_KEY not set for Gemini ASR backend")
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except ImportError as e:
        raise MediaError("google-genai SDK not installed (`pip install google-genai`)") from e
    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[
            types.Part.from_bytes(data=wav.read_bytes(), mime_type="audio/wav"),
            f"Transcribe the spoken dialogue verbatim in Traditional Chinese ({language}). Output only the transcript text, nothing else.",
        ],
    )
    return (resp.text or "").strip()


def _gemini_vision_eval(sheet_path: Path, expectation: str) -> tuple[bool, float, list[str]]:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise MediaError("GEMINI_API_KEY not set for Gemini Vision backend")
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except ImportError as e:
        raise MediaError("google-genai SDK not installed (`pip install google-genai`)") from e
    client = genai.Client(api_key=api_key)
    prompt = (
        "You are a strict short-drama continuity QA director. Top row shows sampled frames from a generated take; "
        "bottom row shows the character/location reference sheets.\n"
        f"Expected shot: {expectation}\n"
        "Check for: face/wardrobe drift, extra limbs/fingers, unwanted garbled text/watermarks, or wrong action.\n"
        'Return strict JSON: {"passed": true|false, "score": 0.0-1.0, "issues": ["..."]}.'
    )
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[types.Part.from_bytes(data=sheet_path.read_bytes(), mime_type="image/jpeg"), prompt],
    )
    raw = (resp.text or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return False, 0.0, [f"unparseable vision response: {raw[:80]}"]
    data = json.loads(m.group(0))
    return bool(data.get("passed", False)), float(data.get("score", 0.0)), [str(x) for x in data.get("issues", [])]


def _pick_asr_backend(backend: str) -> TranscribeFn | None:
    if backend == "heuristic":
        return None
    if backend == "whisper":
        return _whisper_transcribe
    if backend == "gemini":
        return _gemini_transcribe
    if shutil.which("whisper"):
        return _whisper_transcribe
    try:
        import faster_whisper  # type: ignore  # noqa: F401
        return _whisper_transcribe
    except ImportError:
        pass
    if os.environ.get("GEMINI_API_KEY"):
        return _gemini_transcribe
    return None


def qa_shot(
    project: Project,
    ep: Episode,
    shot: Shot,
    *,
    run_asr: bool = True,
    run_vision: bool = False,
    check_video: bool = False,
    backend: str = "auto",
    min_asr_sim: float = 0.65,
    transcribe_fn: TranscribeFn | None = None,
    vision_fn: VisionFn | None = None,
) -> ShotQA:
    """Evaluate one shot's selected take for native dialogue quality, video defects, and/or visual continuity."""
    if not shot.selected_take:
        return ShotQA(shot.id, False, 0.0, ["no selected take"])
    take = project.resolve(shot.selected_take)
    if not take.exists():
        return ShotQA(shot.id, False, 0.0, [f"take missing: {shot.selected_take}"])

    issues: list[str] = []
    scores: list[float] = []
    transcript = ""
    visual_notes = ""

    if check_video and shot.kind != "still":
        require_ffmpeg()
        defects = _detect_video_defects(take, start=shot.trim_start, duration=shot.duration)
        if defects:
            issues.extend(defects)
            scores.append(0.4)
        else:
            scores.append(1.0)

    native_lines = [ln for ln in shot.lines if ln.mode == "native"]
    if run_asr and native_lines:
        require_ffmpeg()
        full_db = _mean_volume_db(take, start=shot.trim_start, duration=shot.duration)
        if full_db is None or full_db < -50.0:
            issues.append(f"native dialogue silent/missing (mean {full_db} dB)")
            scores.append(0.0)
        else:
            tail_w = min(0.15, shot.duration / 4)
            tail_db = _mean_volume_db(take, start=shot.trim_start + shot.duration - tail_w, duration=tail_w)
            if tail_db is not None and tail_db > -24.0:
                issues.append(f"possible clipped tail (last {tail_w:.2f}s mean {tail_db:.1f} dB > -24 dB)")
                scores.append(0.6)
            else:
                scores.append(1.0)

            asr_fn = transcribe_fn or _pick_asr_backend(backend)
            if asr_fn is not None:
                with tempfile.TemporaryDirectory() as td:
                    wav = _extract_audio_16k(take, Path(td) / f"{shot.id}.wav",
                                             start=shot.trim_start, duration=shot.duration)
                    transcript = asr_fn(wav, "zh")
                exp_text = "".join(ln.text for ln in native_lines)
                sim = text_similarity(exp_text, transcript)
                scores.append(sim)
                if sim < min_asr_sim:
                    issues.append(f"ASR mismatch ({sim:.0%} < {min_asr_sim:.0%}): got {transcript!r}, expected {exp_text!r}")

    if run_vision:
        require_ffmpeg()
        vfn = vision_fn or (_gemini_vision_eval if backend in {"auto", "gemini"} else None)
        if vfn is None:
            issues.append("vision QA requires --backend gemini (with GEMINI_API_KEY) or a custom vision callback")
            scores.append(0.0)
        else:
            pic = sheet(project, ep, shot)
            v_ok, v_score, v_issues = vfn(pic, expected(project, shot))
            scores.append(v_score)
            visual_notes = "; ".join(v_issues) if v_issues else "ok"
            if not v_ok or v_issues:
                issues.extend(f"vision: {x}" for x in (v_issues or ["failed visual check"]))

    avg = round(sum(scores) / len(scores), 3) if scores else 1.0
    return ShotQA(shot.id, not issues, avg, issues, transcript=transcript, visual_notes=visual_notes)


def qa_episode(
    project: Project,
    ep: Episode,
    *,
    only: list[str] | None = None,
    run_asr: bool = True,
    run_vision: bool = False,
    check_video: bool = False,
    backend: str = "auto",
    apply: bool = False,
    min_asr_sim: float = 0.65,
    transcribe_fn: TranscribeFn | None = None,
    vision_fn: VisionFn | None = None,
) -> list[ShotQA]:
    results: list[ShotQA] = []
    wanted = set(only) if only else None
    for s in ep.shots:
        if wanted is not None and s.id not in wanted:
            continue
        if not s.selected_take:
            continue
        if s.kind == "still":
            continue
        if not run_vision and not check_video and not any(ln.mode == "native" for ln in s.lines):
            continue
        r = qa_shot(project, ep, s, run_asr=run_asr, run_vision=run_vision, check_video=check_video, backend=backend,
                    min_asr_sim=min_asr_sim, transcribe_fn=transcribe_fn, vision_fn=vision_fn)
        results.append(r)
        if apply:
            verdict = "pass" if r.passed else "fail"
            note = "; ".join(r.issues) if r.issues else f"auto-qa score={r.score:.2f}"
            record_look(project, ep, s, verdict, note)
    return results
