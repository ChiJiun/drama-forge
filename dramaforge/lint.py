"""Non-blocking checks an agent should look at before spending money."""
from __future__ import annotations

from .audio import READ_RATE
from .project import Project
from .schema import Episode

# Gemini Omni Flash 1.2 (and Flow): up to 3 reference images per character, 2 characters.
OMNI_MAX_CHARS, OMNI_MAX_PER_CHAR = 2, 3


def lint_episode(project: Project, ep: Episode) -> list[str]:
    warn: list[str] = []
    b = project.bible
    omni_like = any(p in {"gemini-omni", "flow", "gemini-app"} for p in project.config.video_providers)
    for c in b.characters:
        for r in c.ref_images:
            if not project.resolve(r).exists():
                warn.append(f"bible/{c.id}: ref image missing: {r} (run `refs` or fix the path)")
        if not c.voice.get("voice"):
            warn.append(f"bible/{c.id}: no fixed voice set (voice consistency is scored)")
    for loc in b.locations:
        for r in loc.ref_images:
            if not project.resolve(r).exists():
                warn.append(f"bible/{loc.id}: ref image missing: {r}")
    for s in ep.shots:
        where = f"ep{ep.number:02d}/{s.id}"
        for f in (s.first_frame, s.last_frame):
            if f and not project.resolve(f).exists():
                warn.append(f"{where}: frame image missing: {f}")
        with_refs = [cid for cid in s.characters if b.character(cid).ref_images]
        if omni_like and len(with_refs) > OMNI_MAX_CHARS:
            warn.append(f"{where}: {len(with_refs)} characters with refs; Omni/Flow keeps 2 -> "
                        "split into two shots or use an over-the-shoulder framing")
        if omni_like:
            for cid in with_refs:
                n = len(b.character(cid).ref_images)
                if n > OMNI_MAX_PER_CHAR:
                    warn.append(f"{where}: {cid} has {n} refs; Omni/Flow uses 3 per character")
        for ln in s.lines:
            est = len(ln.text) / READ_RATE
            if ln.start + est > s.duration + 0.3:
                warn.append(f"{where}: line '{ln.text[:12]}…' needs ~{est:.1f}s from {ln.start}s "
                            f"but the shot is {s.duration}s (run `fit`)")
            if ln.mode == "vo" and ln.speaker != "narrator" and s.size in {"CU", "ECU", "MCU"} \
                    and ln.speaker in s.characters and b.character(ln.speaker).show_face:
                warn.append(f"{where}: {ln.speaker} speaks as voice-over in a {s.size}; viewers expect "
                            "lips to move -> use mode 'native', or frame from behind / off-face")
    if set(project.config.tts_providers) <= {"mock"} and any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
        warn.append(f"ep{ep.number:02d}: voice-over lines, but no voice service is set (tts_providers is only 'mock', "
                    "a test sound)")
    spec = project.config.spec
    if abs(ep.duration - spec.target_seconds) > 6:
        warn.append(f"ep{ep.number:02d}: {ep.duration:.1f}s is far from the {spec.target_seconds}s target")
    return warn
