"""Non-blocking checks an agent should look at before spending money."""
from __future__ import annotations

import re

from .audio import READ_RATE
from .project import Project
from .schema import Episode
from .sfx import AMBIENCE_PRESETS, SFX_PRESETS, ambience_preset_name, is_ambience_preset, is_preset, preset_name

# Gemini Omni Flash 1.2 (and Flow): up to 3 reference images per character, 2 characters.
OMNI_MAX_CHARS, OMNI_MAX_PER_CHAR = 2, 3
MAX_STILL_RATIO = 0.12
MAX_STILL_COUNT = 3
MAX_CONSECUTIVE_SAME_PLATE = 4

_STATIC_CAM_RE = re.compile(r"\bstatic\b|\blocked\b|固定", re.I)
_FREEZE_CAM_RE = re.compile(r"\bfreeze\b|still\s*hold|時間凝結|定格", re.I)
_SFX_OBJECT_RE = re.compile(
    r"\b(bell|clock|alarm|phone|dog|bird|cat|gun|fire|car|train|drum|guitar|piano)\b", re.I
)
_POLYPHONE_WORDS = (
    "重抽", "重新", "重複", "重來", "行家", "銀行", "長大", "便宜",
    "還錢", "還沒", "還給", "主角", "樂趣", "音樂", "樂得", "調班", "調職",
    "發覺", "難道", "得要", "朝著", "差點", "黏得住", "特價", "倒數", "倒影",
)
_PROP_SCREEN_RE = re.compile(r"\b(phone|smartphone|screen|laptop|sign)\b|手機|螢幕|筆電|招牌", re.I)
_PROP_SAFE_RE = re.compile(r"\b(blank|unbranded|no\s+logo|no\s+text|no\s+ui)\b|無文字|無標誌|空白", re.I)
_RISKY_2V_RE = re.compile(r"\b(mirror|typing|crowd|fighting)\b|鏡子|打字|人群|扭打", re.I)
_BEAT_WORD_RE = re.compile(r"\bthen\b|然後|接著|最後", re.I)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def lint_episode(project: Project, ep: Episode) -> list[str]:
    warn: list[str] = []
    b = project.bible
    char_by_id = {c.id: c for c in b.characters}
    loc_by_id = {loc.id: loc for loc in b.locations}
    omni_like = any(p in {"gemini-omni", "flow", "gemini-app"} for p in project.config.video_providers)
    lang = (project.config.language or "").lower()
    is_tw_project = lang.startswith("zh-hant") or "tw" in lang
    for c in b.characters:
        for r in c.ref_images:
            if not project.resolve(r).exists():
                warn.append(f"bible/{c.id}: ref image missing: {r} (run `refs` or fix the path)")
        v_dict = c.voice or {}
        v_name = str(v_dict.get("voice") or "")
        v_prov = str(v_dict.get("provider") or "")
        if not v_name:
            warn.append(f"bible/{c.id}: no fixed voice set (voice consistency is scored)")
        elif is_tw_project and v_prov == "edge-tts" and v_name.lower().startswith("zh-cn-"):
            warn.append(f"bible/{c.id}: uses Mainland edge-tts voice {v_name!r} on a {project.config.language} project -> "
                        "switch to zh-TW-HsiaoChenNeural / zh-TW-HsiaoYuNeural / zh-TW-YunJheNeural")
    # Detect potential cross-outfit / cross-age variants that forgot `base_character` face lock
    by_suffix: dict[str, list[str]] = {}
    for c in b.characters:
        if len(c.name) >= 3:
            by_suffix.setdefault(c.name[-2:], []).append(c.id)
    for suffix, cids in by_suffix.items():
        if len(cids) >= 2 and all(char_by_id[cid].base_character is None for cid in cids if cid in char_by_id):
            warn.append(f"bible: characters {', '.join(cids)} share name suffix '{suffix}' without `base_character`; "
                        "set `base_character` on outfit/age variants to lock face identity across sheets")
    for loc in b.locations:
        for r in loc.ref_images:
            if not project.resolve(r).exists():
                warn.append(f"bible/{loc.id}: ref image missing: {r}")
        if loc.ambience:
            if is_ambience_preset(loc.ambience):
                if ambience_preset_name(loc.ambience) not in AMBIENCE_PRESETS:
                    warn.append(f"bible/{loc.id}: unknown ambience preset {loc.ambience!r} "
                                f"(available: {', '.join(sorted(AMBIENCE_PRESETS))})")
            elif not project.resolve(loc.ambience).exists():
                warn.append(f"bible/{loc.id}: ambience audio file missing: {loc.ambience}")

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

        with_refs = [cid for cid in s.characters if (ch := char_by_id.get(cid)) and ch.ref_images]
        if omni_like and len(with_refs) > OMNI_MAX_CHARS:
            warn.append(f"{where}: {len(with_refs)} characters with refs; Omni/Flow keeps 2 -> "
                        "split into two shots or use an over-the-shoulder framing")
        if omni_like:
            for cid in with_refs:
                n = len(char_by_id[cid].ref_images)
                if n > OMNI_MAX_PER_CHAR:
                    warn.append(f"{where}: {cid} has {n} refs; Omni/Flow uses 3 per character")
        ordered_lines = sorted(s.lines, key=lambda ln: ln.start)
        if s.j_cut > 1.5 or (s.j_cut > 0 and s.j_cut >= s.duration):
            warn.append(f"{where}: j_cut {s.j_cut}s is unusually large (typical range: 0.2-0.5s)")
        if s.j_cut > 0 and (not ordered_lines or ordered_lines[0].mode != "vo"):
            warn.append(f"{where}: j_cut={s.j_cut}s has no effect because the opening line is not 'vo'")
        if s.l_cut > 1.5:
            warn.append(f"{where}: l_cut {s.l_cut}s is unusually large (typical range: 0.3-1.0s)")
        if s.l_cut > 0 and not s.keep_native_audio:
            warn.append(f"{where}: l_cut={s.l_cut}s has no effect because keep_native_audio is False")
        for ln in s.lines:
            est = len(ln.text) / READ_RATE
            if ln.start + est > s.duration + 0.3:
                warn.append(f"{where}: line '{ln.text[:12]}…' needs ~{est:.1f}s from {ln.start}s "
                            f"but the shot is {s.duration}s (run `fit`)")
            sp_char = None if ln.speaker == "narrator" else char_by_id.get(ln.speaker)
            if ln.mode == "vo" and sp_char is not None and s.size in {"CU", "ECU", "MCU"} \
                    and ln.speaker in s.characters and sp_char.show_face:
                warn.append(f"{where}: {ln.speaker} speaks as voice-over in a {s.size}; viewers expect "
                            "lips to move -> use mode 'native', or frame from behind / off-face")
            if ln.mode == "vo" and sp_char is not None:
                sp_prov = (sp_char.voice or {}).get("provider")
                spoken = ln.spoken_text or ln.text
                if sp_prov == "f5-tts" and ("!" in spoken or "！" in spoken):
                    warn.append(f"{where}: f5-tts line '{ln.text[:12]}…' contains '!'/'！' "
                                "(known to trigger voice/pitch drift -> soften punctuation in spoken_text)")
            if ln.mode in {"native", "vo"}:
                eff_spoken = (ln.spoken_text or ln.text).strip()
                if re.search(r"[0-9]", eff_spoken):
                    warn.append(f"{where}: line '{ln.text[:12]}…' contains digits in spoken text -> "
                                "spell out Chinese numerals or set `spoken_text` for reliable pronunciation")
                if not ln.spoken_text:
                    hit_poly = [w for w in _POLYPHONE_WORDS if w in ln.text]
                    if hit_poly:
                        warn.append(f"{where}: line '{ln.text[:12]}…' contains polyphone word(s) "
                                    f"{', '.join(hit_poly)} without `spoken_text` -> set `spoken_text` with "
                                    "single-reading homophonic typos (e.g. 重抽->蟲抽, 還沒->孩沒) while keeping `text` accurate")
        # 2V pre-flight guardrails (0-credit static checks)
        loc = loc_by_id.get(s.location)
        raw_env = s.env_motion if s.env_motion is not None else (loc.env_motion if loc else "")
        eff_env = (raw_env or "").strip()
        if (s.kind in {"i2v", "ref2v"} and s.size != "INSERT" and not eff_env
                and _STATIC_CAM_RE.search(s.camera or "") and not _FREEZE_CAM_RE.search(s.camera or "")):
            warn.append(f"{where}: {s.kind} shot has static/locked camera and no env_motion on shot or location -> "
                        "high risk of frozen green-screen backdrop; set Location.env_motion or Shot.env_motion")
        if s.kind != "still" and s.sfx:
            action_low = (s.action or "").lower()
            for m in _SFX_OBJECT_RE.finditer(s.sfx):
                word = m.group(1).lower()
                if not re.search(rf"\b{re.escape(word)}\b", action_low):
                    warn.append(f"{where}: sfx mentions physical object '{word}' absent from action -> "
                                "2V model may hallucinate the object on screen; replace with pure acoustic word "
                                "(e.g. 'chime', 'shimmer', 'hum')")
                    break
        if s.kind != "still" and s.action:
            if _PROP_SCREEN_RE.search(s.action) and not _PROP_SAFE_RE.search(s.action):
                warn.append(f"{where}: mentions phone/screen/sign without explicit 'unbranded / blank / no logo / no UI' "
                            "constraint -> high risk of brand logo or fake call UI")
            en_words = re.findall(r"[A-Za-z]+", s.action)
            cjk_count = len(_CJK_RE.findall(s.action))
            beat_count = len(_BEAT_WORD_RE.findall(s.action))
            if s.duration <= 4.0 and (len(en_words) > 55 or cjk_count > 80 or beat_count >= 3):
                warn.append(f"{where}: dense action in {s.duration}s shot (1-shot-1-beat risk of limb warp or jump cut) -> "
                            "trim action or split into two shots")
            risky = _RISKY_2V_RE.search(s.action)
            if risky:
                warn.append(f"{where}: action contains high-risk 2V motif '{risky.group(0)}' -> "
                            "prefer safer framing (reaction close-up, partial detail, or result shot)")

    has_any_ambience = any(((loc_by_id.get(s.location).ambience if s.location in loc_by_id else "") or "").strip() for s in ep.shots)
    if still_shots:
        still_sec = sum(s.duration for s in still_shots)
        if len(still_shots) > MAX_STILL_COUNT or (ep.duration > 0 and still_sec / ep.duration > MAX_STILL_RATIO):
            warn.append(f"ep{ep.number:02d}: {len(still_shots)} textcard shots ({still_sec:.1f}s / "
                        f"{(still_sec / max(ep.duration, 1e-6)) * 100:.0f}% of episode) exceed the pacing budget "
                        f"(<= {MAX_STILL_COUNT} cards and <= {int(MAX_STILL_RATIO * 100)}%)")
        still_missing_amb = any(not ((loc_by_id.get(s.location).ambience if s.location in loc_by_id else "") or "").strip() for s in still_shots)
        if not ep.bgm and not ep.bgm_segments and still_missing_amb:
            warn.append(f"ep{ep.number:02d}: has {len(still_shots)} silent textcard shot(s) with no `bgm`; "
                        "add a licensed BGM track or Location.ambience to avoid dead-air drops on cuts")
    elif not ep.bgm and not ep.bgm_segments and not has_any_ambience \
            and any(not s.keep_native_audio for s in ep.shots):
        warn.append(f"ep{ep.number:02d}: muted native audio with no `bgm` and no Location.ambience -> "
                    "high risk of dead-air silence gaps (set Location.ambience='room:indoor' or add BGM)")

    motion_takes = [(s.id, s.selected_take) for s in ep.shots if s.kind != "still" and s.selected_take]
    if project.config.flow_upscale and any("_1080p" in t for _, t in motion_takes):
        for sid, tk in motion_takes:
            if "_1080p" not in tk:
                warn.append(f"ep{ep.number:02d}/{sid}: selected_take ({tk}) is not upscaled while other shots "
                            f"use {project.config.flow_upscale} -> run `flow upscale` for consistent sharpness")

    for seg in ep.bgm_segments:
        f = (seg.file or "").strip()
        if f and f.lower() not in {"silence", "none", "off"} and not project.resolve(f).exists():
            warn.append(f"ep{ep.number:02d}: bgm_segment file missing: {seg.file}")
    if set(project.config.tts_providers) <= {"mock"} and any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
        warn.append(f"ep{ep.number:02d}: voice-over lines, but no voice service is set (tts_providers is only 'mock', "
                    "a test sound)")
    spec = project.config.spec
    if spec.lut_file:
        if not project.resolve(spec.lut_file).exists():
            warn.append(f"spec: lut_file missing: {spec.lut_file}")
        if spec.color_grade != "none":
            warn.append(f"spec: both lut_file and color_grade ({spec.color_grade!r}) set; lut_file takes precedence")
    if abs(ep.duration - spec.target_seconds) > 6:
        warn.append(f"ep{ep.number:02d}: {ep.duration:.1f}s is far from the {spec.target_seconds}s target")

    # Narrative continuity & 90s structure guardrails (Module 6)
    used_locs = {s.location for s in ep.shots if s.location}
    if len(used_locs) > 4:
        warn.append(
            f"ep{ep.number:02d}: uses {len(used_locs)} distinct locations in one 90s episode "
            "(> 4 risks fragmented montage; consolidate to <= 3 core locations)"
        )

    used_char_ids: set[str] = set()
    for s in ep.shots:
        used_char_ids.update(s.characters)
        for ln in s.lines:
            if ln.speaker:
                used_char_ids.add(ln.speaker)
    variants_by_base: dict[str, set[str]] = {}
    for cid in used_char_ids:
        ch = char_by_id.get(cid)
        if ch:
            base_id = ch.base_character or ch.id
            variants_by_base.setdefault(base_id, set()).add(ch.id)
    for base_id, variants in sorted(variants_by_base.items()):
        if len(variants) > 3:
            warn.append(
                f"ep{ep.number:02d}: character '{base_id}' has {len(variants)} outfit/age variants "
                f"({', '.join(sorted(variants))}) -> > 3 variants in 90s risks viewer confusion"
            )

    unique_names = list(dict.fromkeys((c.name or "").strip() for c in b.characters if len((c.name or "").strip()) >= 2))
    introduced: set[str] = set()

    def _mentions(name: str, text: str) -> bool:
        if name.isascii():
            return re.search(rf"\b{re.escape(name)}\b", text) is not None
        return name in text

    for s in ep.shots:
        if s.kind == "still" and (s.notes or "").strip():
            for cname in unique_names:
                if _mentions(cname, s.notes) and cname not in introduced:
                    warn.append(
                        f"ep{ep.number:02d}/{s.id}: textcard mentions character name '{cname}' "
                        "before any earlier dialogue or textcard introduced it -> cold viewers may not connect the name"
                    )
                    introduced.add(cname)
        for ln in s.lines:
            for txt in (ln.text, ln.spoken_text):
                if txt:
                    for cname in unique_names:
                        if cname not in introduced and _mentions(cname, txt):
                            introduced.add(cname)

    return warn
