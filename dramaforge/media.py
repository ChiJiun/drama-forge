"""Thin ffmpeg/ffprobe helpers."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


class MediaError(RuntimeError):
    pass


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise MediaError(f"{tool} not found on PATH (install ffmpeg with libass + libx264)")


def run(cmd: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-15:])
        raise MediaError(f"command failed: {' '.join(cmd[:6])} ...\n{tail}")


def probe(path: Path) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise MediaError(f"ffprobe failed on {path}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def summary(path: Path) -> dict:
    info = probe(path)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    out = {"duration": float(info["format"].get("duration", 0.0)), "has_audio": a is not None}
    if v:
        num, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1").split("/")
        out.update({
            "width": int(v["width"]), "height": int(v["height"]),
            "fps": round(float(num) / float(den), 3) if float(den) else 0.0,
            "vcodec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"),
        })
    if a:
        out.update({"acodec": a.get("codec_name"), "sample_rate": int(a.get("sample_rate", 0))})
    return out


def audio_duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def extract_frame(src: Path, t: float, dst: Path) -> Path:
    """Write the frame at time t (seconds) as PNG; clamps to the clip's last frame."""
    dur = float(probe(src)["format"].get("duration", 0.0))
    t = max(0.0, min(t, dur - 0.05))
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(src),
         "-frames:v", "1", str(dst)])
    return dst


def fingerprint(src: Path) -> bytes:
    """Tiny frames, two a second for the first five: enough to tell which clip this is, at any resolution."""
    proc = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-an", "-vf", "fps=2,scale=36:64,format=rgb24",
                           "-frames:v", "10", "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode or not proc.stdout:
        raise MediaError(f"can't read {src.name}: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
    return proc.stdout


def unlike(a: bytes, b: bytes) -> float:
    """Mean difference of two fingerprints, 0 (the same picture) to 255."""
    n = min(len(a), len(b))
    return sum(abs(x - y) for x, y in zip(a[:n], b[:n])) / n


def analyze(src: Path, start: float = 0.0, duration: float | None = None) -> dict:
    """One decode pass: black stretches, frozen stretches, hard cuts inside the clip.

    Returns {"black": [(s, e)], "frozen": [(s, e)], "cuts": [t]} with times relative
    to `start`. A video model that cuts mid-clip or fades to black is a common
    reason a take can't be used as one shot.
    """
    import re

    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-i", str(src)]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-an", "-vf", "scale=320:-2,blackdetect=d=0.3:pix_th=0.08,"
            "freezedetect=n=-60dB:d=1.2,scdet=threshold=14,metadata=print",
            "-f", "null", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    log = proc.stderr
    black = [(float(a), float(b)) for a, b in
             re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", log)]
    fstarts = [float(x) for x in re.findall(r"freeze_start[:=] ?([\d.]+)", log)]
    fends = [float(x) for x in re.findall(r"freeze_end[:=] ?([\d.]+)", log)]
    end_t = duration or float(probe(src)["format"].get("duration", 0.0)) - start
    frozen = [(s, fends[i] if i < len(fends) else end_t) for i, s in enumerate(sorted(set(fstarts)))]
    cuts = sorted({round(float(x), 2) for x in re.findall(r"lavfi\.scd\.time=([\d.]+)", log)})
    cuts = [c for c in cuts if 0.15 < c < end_t - 0.15]
    return {"black": black, "frozen": frozen, "cuts": cuts}


def letterbox(src: Path, start: float = 0.0, duration: float | None = None,
              min_bar: float = 0.04) -> tuple[int, int, int, int] | None:
    """Black bars baked into the picture -> (w, h, x, y) of the real picture, or None.

    Flow's scene-editor "extend" can return a 9:16 file whose picture is a
    letterboxed ~3:4 frame. The file passes a size check, so look at the pixels.
    """
    import re
    from collections import Counter

    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-i", str(src)]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-an", "-vf", "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", proc.stderr)
    if not found:
        return None
    w, h, x, y = (int(v) for v in Counter(found).most_common(1)[0][0])
    info = summary(src)
    W, H = info.get("width", 0), info.get("height", 0)
    if not W or not H:
        return None
    if (H - h) / H < min_bar and (W - w) / W < min_bar:
        return None
    return w, h, x, y
