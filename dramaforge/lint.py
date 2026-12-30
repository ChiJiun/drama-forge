"""Non-blocking checks an agent should look at before spending money."""
from __future__ import annotations

from .audio import READ_RATE
from .project import Project
from .schema import Episode
from .sfx import SFX_PRESETS, is_preset, preset_name

# Gemini Omni Flash 1.2 (and Flow): up to 3 reference images per character, 2 characters.
OMNI_MAX_CHARS, OMNI_MAX_PER_CHAR = 2, 3
MAX_STILL_RATIO = 0.12
MAX_STILL_COUNT = 3
MAX_CONSECUTIVE_SAME_PLATE = 4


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
    # Detect potential cross-outfit / cross-age variants that forgot `base_character` face lock
    by_suffix: dict[str, list[str]] = {}
    for c in b.characters:
        if len(c.name) >= 3:
            by_suffix.setdefault(c.name[-2:], []).append(c.id)
    for suffix, cids in by_suffix.items():
        if len(cids) >= 2 and all(b.character(cid).base_character is None for cid in cids):
            warn.append(f"bible: characters {', '.join(cids)} share name suffix '{suffix}' without `base_character`; "
                        "set `base_character` on outfit/age variants to lock face identity across sheets")
    for loc in b.locations:
        for r in loc.ref_images:
            if not project.resolve(r).exists():
                warn.append(f"bible/{loc.id}: ref image missing: {r}")

    still_shots = []
    run_loc: str | None = None
    run_count = 0
    reported_loc_runs: set[str] = set()
    for s in ep.shots:
        where = f"ep{ep.number:02d}/{s.id}"
        for f in (s.first_frame, s.last_frame):
            if f and not project.resolve(f).exists():
                warn.append(f"{where}: frame image missing: {f}")
        for cue in s.sfx_cues:
            if is_preset(cue.sound):
                if preset_name(cue.sound) not in SFX_PRESETS:
                    warn.append(f"{where}: unknown SFX preset {cue.sound!r} (available: {', '.join(sorted(SFX_PRESETS))})")
            elif not project.resolve(cue.sound).exists():
                warn.append(f"{where}: SFX audio file missing: {cue.sound}")
        plate = (s.location_plate or "").strip()
        if plate and plate.lower() not in {"none", "omit", "off"} and not project.resolve(plate).exists():
            warn.append(f"{where}: location_plate missing: {plate} (run `refs --angles ...` or fix the path)")
        if s.kind == "still":
            still_shots.append(s)
        else:
            uses_default_plate = not plate and not s.first_frame
            if uses_default_plate and s.location == run_loc:
                run_count += 1
            elif uses_default_plate:
                run_loc, run_count = s.location, 1
            else:
                run_loc, run_count = None, 0
            if run_count >= MAX_CONSECUTIVE_SAME_PLATE and run_loc not in reported_loc_runs:
                reported_loc_runs.add(run_loc)
                warn.append(f"ep{ep.number:02d}: {run_count}+ consecutive shots in {run_loc} share the same frontal "
                            "location plate (risk of flat wallpaper look -> use `refs --angles side,topdown` or "
                            "`location_plate: 'none'` on overhead/close-up shots)")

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

    if still_shots:
        still_sec = sum(s.duration for s in still_shots)
        if len(still_shots) > MAX_STILL_COUNT or (ep.duration > 0 and still_sec / ep.duration > MAX_STILL_RATIO):
            warn.append(f"ep{ep.number:02d}: {len(still_shots)} textcard shots ({still_sec:.1f}s / "
                        f"{(still_sec / max(ep.duration, 1e-6)) * 100:.0f}% of episode) exceed the pacing budget "
                        f"(<= {MAX_STILL_COUNT} cards and <= {int(MAX_STILL_RATIO * 100)}%)")
        if not ep.bgm and not ep.bgm_segments:
            warn.append(f"ep{ep.number:02d}: has {len(still_shots)} silent textcard shot(s) with no `bgm`; "
                        "add a licensed BGM track to avoid dead-air drops on cuts")

    for seg in ep.bgm_segments:
        f = (seg.file or "").strip()
        if f and f.lower() not in {"silence", "none", "off"} and not project.resolve(f).exists():
            warn.append(f"ep{ep.number:02d}: bgm_segment file missing: {seg.file}")
    if set(project.config.tts_providers) <= {"mock"} and any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
        warn.append(f"ep{ep.number:02d}: voice-over lines, but no voice service is set (tts_providers is only 'mock', "
                    "a test sound)")
    spec = project.config.spec
    if abs(ep.duration - spec.target_seconds) > 6:
        warn.append(f"ep{ep.number:02d}: {ep.duration:.1f}s is far from the {spec.target_seconds}s target")
    return warn
