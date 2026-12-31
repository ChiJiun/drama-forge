"""Turn a Shot + Bible into a provider-neutral generation request.

Rules that keep characters stable across ~70 shots:
  * character description blocks are pasted verbatim (never paraphrased)
  * the same reference sheet images go with every shot that features the character
  * global style + negatives are appended to every prompt
  * dialogue the video model speaks itself carries the character's voice (the same words in
    every shot) and the tone of that line
  * dialogue that will be dubbed with TTS is NOT written into the video prompt;
    instead we ask for "mouth closed / no dialogue" or an off-face framing, so the
    video model's own (English-tuned) speech doesn't fight the Mandarin voice-over.
"""
from __future__ import annotations

import re

from .providers.base import VideoRequest
from .project import Project
from .schema import Shot

SIZE_WORDS = {
    "ECU": "extreme close-up", "CU": "close-up", "MCU": "medium close-up",
    "MS": "medium shot", "MLS": "medium long shot", "LS": "long shot",
    "ELS": "extreme long shot", "OTS": "over-the-shoulder shot", "POV": "point-of-view shot",
    "INSERT": "insert shot of an object",
}


def avoid_list(negative: str) -> str:
    """"no logo, no blood" -> "logo, blood": after "Avoid:" a second "no" would ask for it."""
    return re.sub(r"(^|[,;，、]\s*)no\s+", r"\1", negative.strip(), flags=re.I)


ANGLE_SHIFT_RE = re.compile(
    r"俯拍|仰拍|側拍|側後|過肩|反打|背後|肩後|top-?down|overhead|low\s*angle|high\s*angle|side\s*view|reverse",
    re.I,
)
STATIC_CAM_RE = re.compile(r"\bstatic\b|\blocked\b|固定|靜止鏡頭", re.I)
FREEZE_CAM_RE = re.compile(r"\bfreeze\b|still\s*hold|時間凝結|定格", re.I)


def build_prompt(project: Project, shot: Shot) -> str:
    b = project.bible
    loc = b.location(shot.location)
    keyframe_i2v = shot.kind == "i2v" and bool(shot.first_frame)
    eff_env = (shot.env_motion if shot.env_motion is not None else (loc.env_motion or "")).strip()
    env_disabled = eff_env.lower() in {"none", "off"}
    parts = [f"Vertical 9:16 {SIZE_WORDS.get(shot.size, shot.size)}."]
    if keyframe_i2v:
        parts.append(
            "Animate smoothly from the provided first frame, preserving exact subject identity and wardrobe "
            "while bringing the full 3D environment to life with natural ambient motion (never a frozen static backdrop)."
        )
    if shot.camera:
        parts.append(f"Camera: {shot.camera}.")
        if (shot.kind != "still" and shot.size != "INSERT" and not env_disabled
                and STATIC_CAM_RE.search(shot.camera) and not FREEZE_CAM_RE.search(shot.camera)):
            parts.append(
                "Maintain stable framing with an almost imperceptible breathing micro-drift "
                "to create real 3D foreground-background parallax."
            )
    if not keyframe_i2v:
        if shot.size in {"ELS", "OTS", "POV", "ECU", "CU"} or ANGLE_SHIFT_RE.search(shot.camera or ""):
            parts.append("Frame strictly from the specified camera angle and perspective; adapt the 3D environment naturally instead of copying a flat frontal backdrop.")
        parts.append(f"Location: {loc.description}")
        for i, cid in enumerate(shot.characters, start=1):
            c = b.character(cid)
            lock_str = f" Continuity locks: {', '.join(c.lock_tokens)}." if c.lock_tokens else ""
            parts.append(f"Character {i} ({c.name}): {c.description}{lock_str}")
    elif shot.characters:
        names = ", ".join(b.character(cid).name for cid in shot.characters)
        parts.append(f"Subjects in frame: {names}.")
        for cid in shot.characters:
            c = b.character(cid)
            if c.lock_tokens:
                parts.append(f"Continuity locks ({c.name}): {', '.join(c.lock_tokens)}.")
    parts.append(f"Action: {shot.action}")
    if shot.kind != "still" and shot.size != "INSERT" and not env_disabled:
        if eff_env:
            if shot.characters:
                parts.append(
                    f"Background motion: {eff_env}. Subtle environmental light and air interact naturally "
                    "with the foreground subject (gentle hair strands and fabric micro-movement)."
                )
            else:
                parts.append(f"Background motion: {eff_env}.")
        else:
            parts.append(
                "Background motion: subtle natural environmental life, soft atmospheric depth and gentle ambient "
                "light shift so the background never looks like a frozen still photo."
            )
    native = [ln for ln in shot.lines if ln.mode == "native"]
    vo = [ln for ln in shot.lines if ln.mode == "vo"]
    if native:
        has_onscreen_speaker = False
        for ln in native:
            speaker = None if ln.speaker == "narrator" else b.character(ln.speaker)
            who, voice = (speaker.name, (speaker.voice or {}).get("style")) if speaker else ("narrator", None)
            how = "; ".join(f"{k}: {v}" for k, v in (("voice", voice), ("tone", ln.style)) if v)
            unseen = speaker is not None and speaker.id not in shot.characters
            if not unseen:
                has_onscreen_speaker = True
            spoken = (ln.spoken_text or ln.text).strip()
            parts.append(f'{who}{" (" + how + ")" if how else ""} says {"from off screen, not seen, " if unseen else ""}'
                         f'in Taiwanese Mandarin: "{spoken}"')
            if speaker and speaker.personality and speaker.personality != voice:
                parts.append(f"Performance ({who}): {speaker.personality}.")
            if unseen and shot.characters and len(native) == 1:
                parts.append("Whoever is in the frame listens with a closed mouth.")
        if has_onscreen_speaker:
            parts.append("Clear natural lip-sync matching the spoken Taiwanese Mandarin words, non-speaking characters keep mouths closed, finish the line cleanly with a brief beat before the cut, NO BGM (no background music or soundtrack).")
    elif vo:
        parts.append("No one speaks on camera; mouths stay closed (voice-over added later), NO BGM.")
    else:
        parts.append("No dialogue, NO BGM.")
    if shot.sfx:
        parts.append(f"Sound: {shot.sfx}.")
    if shot.characters:
        parts.append("Natural human physics, subtle breathing, realistic eye blinks and micro-expressions, matte natural skin without plastic sheen, grounded contact shadows, motivated cinematic lighting, shallow depth of field.")
    else:
        parts.append("Natural physical motion, grounded contact shadows, motivated cinematic lighting, realistic textures and depth of field.")
    parts.append(f"Style: {b.style}")
    if b.negative:
        parts.append(f"Avoid: {avoid_list(b.negative)}")
    ends = tuple('.!?。！？"')
    return " ".join(p if p.endswith(ends) else p + "." for x in parts if (p := x.strip()))


def build_request(project: Project, episode: int, shot: Shot, resolution: str) -> VideoRequest:
    b = project.bible
    refs: list[str] = []
    labels: list[str] = []
    if not (shot.kind == "i2v" and shot.first_frame):
        for cid in shot.characters:
            c = b.character(cid)
            refs.extend(c.ref_images)
            labels.extend([c.name] * len(c.ref_images))
        loc = b.location(shot.location)
        plate_override = (shot.location_plate or "").strip()
        if plate_override.lower() in {"none", "omit", "off"}:
            loc_refs: list[str] = []
        elif plate_override:
            loc_refs = [plate_override]
        else:
            loc_refs = list(loc.ref_images)
        refs.extend(loc_refs)
        labels.extend([f"the location ({loc.name})"] * len(loc_refs))
    gen = shot.gen_seconds or shot.duration
    return VideoRequest(
        episode=episode,
        shot_id=shot.id,
        prompt=shot.notes if shot.kind == "still" else build_prompt(project, shot),
        seconds=gen,
        aspect_ratio="9:16",
        resolution=resolution,
        kind=shot.kind,
        ref_images=[str(project.resolve(r)) for r in refs],
        ref_labels=labels,
        first_frame=str(project.resolve(shot.first_frame)) if shot.first_frame else None,
        last_frame=str(project.resolve(shot.last_frame)) if shot.last_frame else None,
        want_audio=shot.keep_native_audio or any(ln.mode == "native" for ln in shot.lines),
        label=f"{shot.size} {shot.id}",
    )
