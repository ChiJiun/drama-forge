"""dramaforge command line.

  dramaforge next PROJECT [-e 1]               what to do next (the agent loop's single entry point)
  dramaforge run PROJECT [-e 1] [--from DIR]   do every step that needs nobody, stop where someone is needed
  dramaforge init PROJECT --title 名稱
  dramaforge import PROJECT 劇本.md             new project from a filled templates/script-template.md
  dramaforge validate PROJECT [-e 1]
  dramaforge providers PROJECT                 which providers are usable right now
  dramaforge workflow PROJECT [flow|gemini-app|seedance|gemini-omni] [--account 名稱] [--credits N]
                                               show or switch the video workflow; moves cards and material along
  dramaforge fit PROJECT -e 1 [--apply]        lengthen shots so every voice line fits
  dramaforge plan PROJECT -e 1 [--final]       provider choice + cost estimate per shot
  dramaforge refs PROJECT                      character sheets / location plates (image provider)
  dramaforge gen PROJECT -e 1 [--shots S01,S02] [--takes 2] [--final] [--force]
  dramaforge takes PROJECT -e 1                list takes, review notes, selection
  dramaforge board PROJECT -e 1                storyboard review page (HTML) -> out/
  dramaforge animatic PROJECT -e 1 [--hd] [--no-audio]  0-credit voiced 90s animatic -> out/
  dramaforge approve PROJECT -e 1 [--final]    the user agreed to the storyboard (or to the finished episode)
  dramaforge review PROJECT -e 1 [S03 pass|fail --note ...]   frames of picked takes next to their references
  dramaforge flow PROJECT                      Flow / Gemini app cards: status, BATCH.md, pack/, AGENT_PROMPT.md
  dramaforge flow PROJECT ingest --from DIR    match downloads to cards (no renaming)
  dramaforge flow PROJECT upscale [-e 1]       free 1080p upscale cards for picked Flow takes
  dramaforge select PROJECT -e 1 S03 t02 [--trim 0.5]
  dramaforge build PROJECT -e 1 [--fontsdir DIR]  TTS + subtitles + mix + burn-in -> out/
  dramaforge check FILE.mp4 [PROJECT]          contest spec check
  dramaforge ledger PROJECT                    totals from the process log
  dramaforge poc PROJECT [-e 1]                technical PoC report -> out/poc_report.html
  dramaforge archive PROJECT                   zip of process files for the organizer
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .animatic import build_animatic
from .assemble import assemble_episode, check_spec, held_seconds
from .audio import fit_durations
from .board import build_board
from .flow_batch import apply_upscales, cards_to_move, flow_status, ingest, load_cards, make_upscale_cards, move_cards, \
    todo, upscaled, watch_ingest
from .qa import check_final_audio, qa_episode
from .lint import lint_episode
from .generate import committed_cost, existing_takes, generate_episode
from .ledger import Ledger
from .poc import poc_report
from .next_step import next_steps
from .media import MediaError, summary
from .project import Project
from .prompts import avoid_list
from .providers import (IMAGE_PROVIDERS, TTS_PROVIDERS, VIDEO_PROVIDERS, image_provider,
                        tts_provider, video_provider, workflow_family)
from .providers.base import ImageRequest, NotReady, ProviderError
from .providers.flow_handoff import HANDOFF
from .review import approve, expected, not_looked_at, record_look, sheet
from .router import plan
from .schema import OutputSpec, SchemaError, load_json, validate_episode
from .script_import import import_script


def _eps(project: Project, n: int | None) -> list[int]:
    return [n] if n else project.episodes()


def _split_csv(val: str | list[str] | None) -> list[str]:
    """Accept both comma-separated strings ('S01,S02') and PowerShell-split lists (['S01', 'S02'])."""
    if not val:
        return []
    parts = [val] if isinstance(val, str) else list(val)
    return [item.strip() for part in parts for item in part.split(",") if item.strip()]


def cmd_init(a):
    p = Project.init(a.project, a.title)
    print(f"initialized {p.root}")


def cmd_import(a):
    p, numbers, notes = import_script(a.project, a.script)
    for n in numbers:
        ep = p.load_episode(n)
        print(f"ep{n:02d} {ep.title}: {len(ep.shots)} shots, {ep.duration:.0f}s")
    print(f"created {p.root}: {len(p.bible.characters)} characters, {len(p.bible.locations)} locations, "
          f"video: {p.config.video_providers[0]}")
    for note in notes:
        print("  ~", note)


def cmd_validate(a):
    p = Project.load(a.project)
    bad = 0
    for n in _eps(p, a.episode):
        ep = p.load_episode(n)
        probs = validate_episode(ep, p.bible, p.config.spec)
        print(f"ep{n:02d} {ep.title}: {len(ep.shots)} shots, {ep.duration:.1f}s"
              + ("  OK" if not probs else ""))
        for pr in probs:
            print("  -", pr)
        for w in lint_episode(p, ep):
            print("  ~", w)
        bad += len(probs)
    sys.exit(1 if bad else 0)


def cmd_providers(a):
    p = Project.load(a.project)
    for kind, names, make in (("video", VIDEO_PROVIDERS, lambda n: video_provider(n, p.root)),
                              ("image", IMAGE_PROVIDERS, lambda n: image_provider(n, p.root)),
                              ("tts", TTS_PROVIDERS, tts_provider)):
        for n in names:
            prov = make(n)
            print(f"{kind:5} {n:18} {'ready' if prov.available() else 'needs key/SDK':14} {prov.model}")


def cmd_workflow(a):
    p = Project.load(a.project)
    if a.budget is not None and a.budget < 0:
        raise SystemExit("error: --budget is an amount in US dollars, 0 or more")
    if a.budget is not None and not (a.name or a.account is not None or a.credits is not None):
        p.use_workflow([p.config.video_providers[0]], budget_usd=a.budget)
    elif a.name or a.account is not None or a.credits is not None:
        family = workflow_family(a.name) if a.name else [p.config.video_providers[0]]
        settings = {k: v for k, v in (("account", a.account), ("flow_credits_available", a.credits),
                                       ("budget_usd", a.budget)) if v is not None}
        images = p.config.image_providers
        if family[0] in HANDOFF and images[0] in HANDOFF:  # pictures are made in the same app
            settings["image_providers"] = [family[0]] + [n for n in images if n != family[0]]
        p.use_workflow(family, **settings)
        _move(p, family[0])
    names = p.config.video_providers
    if p.config.route_strategy == "cheapest":
        print(f"cheapest of: {', '.join(names)}  (route_strategy; set it to \"order\" to use one workflow)")
    else:
        prov = video_provider(names[0], p.root)
        print(f"in use: {prov.name} ({'ready' if prov.available() else 'needs key/SDK, gen will stop'})"
              + (f"; account: {p.config.account}" if p.config.account else "")
              + (f"; standby: {', '.join(names[1:])}" if names[1:] else ""))
        if any(prov.caps.usd_per_second.values()) and p.config.budget_usd is None:
            print("  paid per second and no spending limit is set: `run` asks before it generates; "
                  "set one with --budget <US dollars>")
        elif any(prov.caps.usd_per_second.values()):
            print(f"  paid per second, limit US${p.config.budget_usd:g} in all")
    for n in p.episodes():
        pins = [f"{s.id}={s.provider}" for s in p.load_episode(n).shots if s.provider]
        if pins:
            print(f"  ep{n:02d} shots with their own provider (not switched): {', '.join(pins)}")


def _move(p: Project, name: str) -> None:
    """Take the open cards along. Costs nothing: it only writes cards."""
    move_cards(p)
    was = {c["card"]: {k: c.get(k) for k in ("replaces", "takes")} for c in todo(load_cards(p)) if c["type"] == "video"}
    if name not in HANDOFF:
        kept = [c["card"] for c in todo(load_cards(p)) if c["type"] == "video" and c.get("replaces")]
        print("finished takes stay in takes/" + (f"; not redone by themselves, they have a take already: {', '.join(kept)}"
                                                 if kept else ""))
        return
    for n, ids in cards_to_move(p).items():
        generate_episode(p, p.load_episode(n), resolution=p.config.draft_resolution, takes=p.config.takes_per_shot,
                         only=ids, force=True, reload=True, log=lambda *_: None)
    for card, keep in was.items():  # rewriting must not turn a second take into a replacement of the picked one
        f = p.p("handoff", f"{card}.json")
        f.write_text(json.dumps({**load_json(f), **keep}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    images = p.config.image_providers[0]
    if images in HANDOFF and any(c["type"] == "image" and c["provider"] != images for c in todo(load_cards(p))):
        cmd_refs(argparse.Namespace(project=p.root, force=False, only=None))
    st = flow_status(p)  # writes the sheet, the material and the brief for the new tool
    print(f"moved: {len(st['todo'])} open cards -> {st['batch'].relative_to(p.root).as_posix()}; "
          "material to upload: handoff/pack/ (finished takes stay in takes/)")


def cmd_fit(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    before = ep.duration
    changed = fit_durations(p, ep)
    for sid, old, new in changed:
        print(f"  {sid}: {old}s -> {new}s")
    spec = p.config.spec
    print(f"ep{ep.number:02d}: {before:.1f}s -> {ep.duration:.1f}s"
          + ("" if spec.min_seconds <= ep.duration <= spec.max_seconds
             else f"  (outside {spec.min_seconds}-{spec.max_seconds}s: trim silent shots)"))
    if a.apply and changed:
        now = p.load_episode(a.episode)  # making the voices takes a while: keep picks and edits made meanwhile
        for s in now.shots:
            s.duration = next((new for sid, old, new in changed if sid == s.id and old == s.duration), s.duration)
        p.save_episode(now)
        print("  saved; regenerate shots whose takes are now too short (`gen` re-reviews them)")
    elif changed:
        print("  dry run; add --apply to save")


def cmd_board(a):
    p = Project.load(a.project)
    for n in _eps(p, a.episode):
        out = build_board(p, p.load_episode(n))
        print(f"wrote {out.relative_to(p.root)}")


def cmd_flow(a):
    p = Project.load(a.project)
    if a.action == "ingest":
        if not a.src:
            raise SystemExit("flow ingest needs --from <download folder>")
        r = ingest(p, Path(a.src).expanduser(), dry_run=a.dry_run)
        for f, c in r.matched:
            print(f"  {f}  ->  {c}")
        for f in r.skipped:
            print(f"  skipped {f}")
        if r.stopped:
            print("  STOPPED:", r.stopped)
        print(f"{len(r.matched)} matched" + (" (dry run, nothing copied)" if a.dry_run else
                                            "; `run` files them and goes on"))
        return
    if a.action == "watch":
        src_dir = Path(a.src).expanduser() if a.src else (Path.home() / "Downloads")
        print(f"watching {src_dir} every {a.interval:g}s (Ctrl+C to stop)...")
        r = watch_ingest(p, src_dir, interval=a.interval, timeout=a.timeout, once=a.once)
        print(f"watch finished: {len(r.matched)} matched" + (f"; stopped: {r.stopped}" if r.stopped else ""))
        return
    if filed := apply_upscales(p):
        print(f"{len(filed)} upscaled clips filed")
    if a.action == "upscale":
        made = make_upscale_cards(p, _eps(p, a.episode))
        print(f"{len(made)} upscale cards")
    st = flow_status(p)
    for c in st["cards"]:
        state = "done" if c["_done"] else ("downloaded" if c["_in_inbox"] else "to do" if c in st["todo"] else "not needed")
        print(f"  {c['card']:24} {c['type']:7} {state}")
    for f in st["stray"]:
        print(f"  ! inbox file matches no card: {f}")
    print(f"{len(st['todo'])} to do" + (f" (~{st['credits']:.0f} Flow credits)" if st["credits"] else "") + "; "
          f"sheet: {st['batch'].relative_to(p.root)}; agent brief: {st['agent'].relative_to(p.root)}")


def cmd_plan(a):
    p = Project.load(a.project)
    res = p.config.final_resolution if a.final else p.config.draft_resolution
    grand = 0.0
    grand_credits = 0.0
    for n in _eps(p, a.episode):
        ep = p.load_episode(n)
        total = 0.0
        credits = 0.0
        tries = p.config.takes_per_shot + p.config.expected_retries
        print(f"ep{n:02d} @ {res}  (x{tries:g} generations per shot)")
        for c in plan(p, ep, res):
            cost = (c.est_cost or 0.0) * tries
            total += cost
            cr = (c.est_credits or 0.0) * tries
            credits += cr
            print(f"  {c.shot:5} {c.provider or '—':18} {c.resolution or '':5} {c.gen_seconds or 0:>4.0f}s "
                  f"{'$%.2f' % cost if c.est_cost is not None else '  n/a':>7}"
                  + (f" {cr:5.0f} cr" if c.est_credits is not None else "")
                  + (f"   [{'; '.join(c.reasons)}]" if c.reasons and a.verbose else ""))
        print(f"  episode estimate ${total:.2f}" + (f", {credits:.0f} Flow credits" if credits else ""))
        grand += total
        grand_credits += credits
    if p.config.budget_usd is not None:
        spent = Ledger(p.root).total_cost()
        print(f"budget ${p.config.budget_usd:.2f}, logged so far ${spent:.2f}, submitted but not collected "
              f"${committed_cost(p):.2f}, this plan ${grand:.2f}")
    if grand_credits:
        have = p.config.flow_credits_available
        print(f"Flow credits for this plan: {grand_credits:.0f}"
              + (f" of {have} available -> {'OK' if grand_credits <= have else 'NOT ENOUGH'}" if have else ""))


def cmd_refs(a):
    p = Project.load(a.project)
    ledger = Ledger(p.root)
    first = next((image_provider(n, p.root) for n in p.config.image_providers
                  if image_provider(n, p.root).available()), None)
    if first is None:
        raise ProviderError("no image provider available")
    waiting = 0
    here = {c["card"]: c["provider"] for c in load_cards(p) if c["type"] == "image" and c["_in_inbox"] and not c["_done"]}

    def make(prompt, out, aspect="9:16", ref_images: list[str] | None = None):
        nonlocal waiting
        made_with = here.get(f"img_{out.stem}")  # already downloaded: file it, whichever service comes first now
        prov = image_provider(made_with, p.root) if made_with else first
        if out.exists():  # --force: keep the old one, and out of the way, or its hand-off card counts as done
            old = p.p("refs", "old", f"{out.stem}_{time.strftime('%Y%m%d-%H%M%S')}{out.suffix}")
            old.parent.mkdir(exist_ok=True)
            out.replace(old)
        try:
            prov.generate(ImageRequest(prompt=prompt, aspect_ratio=aspect, ref_images=ref_images or []), out)
        except NotReady:
            waiting += 1
            return
        ledger.record(kind="image", episode=None, shot=None, tool=prov.name, model=prov.model,
                      prompt=prompt, refs=ref_images or [], output=out)
        print("  ", out.relative_to(p.root))

    only_list = _split_csv(a.only)
    only = set(only_list) if only_list else {x.id for x in [*p.bible.characters, *p.bible.locations]}
    if unknown := only - {x.id for x in [*p.bible.characters, *p.bible.locations]}:
        raise SchemaError(f"no such character or location id: {', '.join(sorted(unknown))}")
    for c in (c for c in p.bible.characters if c.id in only):
        # One turnaround sheet per character (front, three-quarter, profile, full body in a
        # single image) is more self-consistent than separate generations, and costs one card.
        out = p.p("refs", f"{c.id}_sheet.png")
        if out.exists() and not a.force:
            continue
        face_refs: list[str] = []
        face_lock = ""
        if c.base_character:
            base = p.bible.character(c.base_character)
            for r in base.ref_images:
                rp = p.resolve(r)
                if rp and rp.exists():
                    face_refs.append(str(rp))
                    break
            if face_refs:
                face_lock = (f"Keep the exact same face, facial bone structure, and identity as the reference sheet "
                             f"({base.name}); only adapt outfit, hairstyle, and age as described. ")
        prompt = (f"{face_lock}Character turnaround reference sheet of the same person: front close-up, three-quarter "
                  f"view, side profile and full body, arranged side by side on a plain light-grey background, "
                  f"even soft light, no text labels. {c.description.rstrip('.')}. "
                  f"Style: {p.bible.style.replace('vertical 9:16 ', '')}. Avoid: {avoid_list(p.bible.negative)}")
        make(prompt, out, aspect="16:9", ref_images=face_refs)
    ANGLE_PROMPTS = {
        "side": "45-degree side / over-the-shoulder reverse perspective of the same location",
        "topdown": "direct top-down bird's-eye overhead perspective looking straight down at the same location",
        "low": "dramatic low-angle upward perspective looking up across the same location",
    }
    raw_angles = _split_csv(getattr(a, "angles", None))
    req_angles = list(ANGLE_PROMPTS) if any(x.lower() == "all" for x in raw_angles) else [
        x.lower() for x in raw_angles
    ]
    if bad_angles := [x for x in req_angles if x not in ANGLE_PROMPTS]:
        raise SchemaError(f"unknown location angle(s): {', '.join(bad_angles)} (choose from: {', '.join(ANGLE_PROMPTS)}, all)")
    for loc in (x for x in p.bible.locations if x.id in only):
        base_out = p.p("refs", f"{loc.id}_plate.png")
        if not base_out.exists() or a.force:
            prompt = f"Empty location plate, vertical 9:16, no people, signs and posters left blank. {loc.description.rstrip('.')}. Style: {p.bible.style}. Avoid: {avoid_list(p.bible.negative)}"
            make(prompt, base_out)
        for ang in req_angles:
            ang_out = p.p("refs", f"{loc.id}_{ang}_plate.png")
            if ang_out.exists() and not a.force:
                continue
            loc_refs = [str(base_out)] if base_out.exists() else []
            prompt = (f"Empty location plate, {ANGLE_PROMPTS[ang]}, vertical 9:16, no people, signs and posters left blank, "
                      f"consistent lighting and architecture with the main location. {loc.description.rstrip('.')}. "
                      f"Style: {p.bible.style}. Avoid: {avoid_list(p.bible.negative)}")
            make(prompt, ang_out, ref_images=loc_refs)
    if waiting:
        print(f"{waiting} image cards waiting in handoff/ (`dramaforge run` tells how to go on)")
    if any(not x.ref_images for x in [*p.bible.characters, *p.bible.locations]):
        print("Add the sheets you approve to bible.json ref_images.")


def cmd_animatic(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    w, h = (1080, 1920) if a.hd else (540, 960)
    build_animatic(p, ep, voice_preview=not a.no_audio, width=w, height=h)


def cmd_gen(a):
    p = Project.load(a.project)
    res = p.config.final_resolution if a.final else p.config.draft_resolution
    for n in _eps(p, a.episode):
        ep = p.load_episode(n)
        print(f"ep{n:02d}: generating @ {res}")
        go_on = generate_episode(p, ep, resolution=res, takes=a.takes or p.config.takes_per_shot,
                                 only=_split_csv(a.shots) or None, force=a.force, reload=True)
        pending = [s.id for s in ep.shots if not s.selected_take]
        print(f"  selected {len(ep.shots) - len(pending)}/{len(ep.shots)}"
              + (f"; waiting: {', '.join(pending)}" if pending else ""))
        if not go_on:  # `p` holds the old settings: never buy the next episode with them
            break


def cmd_takes(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    for s in ep.shots:
        print(f"{s.id} ({s.duration}s) selected={s.selected_take or '—'}")
        for t in existing_takes(p, ep.number, s):
            side = t.with_suffix(".json")
            meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
            notes = (meta.get("review") or []) + [f"warn: {w}" for w in meta.get("warnings") or []]
            print(f"   {t.name}  {meta.get('provider', '?'):12} {'; '.join(notes) or ('ok' if meta else 'not reviewed yet')}")


def cmd_select(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    shot = next(s for s in ep.shots if s.id == a.shot)
    take = next((t for t in existing_takes(p, ep.number, shot) if t.stem == a.take), None)
    if take is None:
        raise SystemExit(f"no take {a.take} for {a.shot}")
    trim = shot.trim_start if a.trim is None else a.trim
    if trim < 0:
        raise SystemExit("error: --trim is a number of seconds from the start of the clip")
    if trim:
        try:
            length = summary(take)["duration"]
        except MediaError:  # `build` reports it
            length = float("inf")
        if trim >= length:
            raise SystemExit(f"error: {a.shot} {a.take} is only {length:.1f}s long; nothing is left after --trim {trim:g}"
                             + (" (kept from the take picked before; add --trim 0)" if a.trim is None else ""))
    shot.selected_take = upscaled(p, take.relative_to(p.root).as_posix())  # the same clip, only sharper
    if a.trim is not None:
        shot.trim_start = a.trim
    p.save_episode(ep)
    print(f"{a.shot} -> {shot.selected_take} (trim {shot.trim_start}s)")
    if held := held_seconds(p, shot):
        print(f"  note: the clip now ends {held:.1f}s before the shot does, so the last frame is held; trim less, "
              f"or shorten {a.shot} to {shot.duration - held:.1f}s if its lines still fit and the episode stays long enough")


def cmd_build(a):
    p = Project.load(a.project)
    for n in _eps(p, a.episode):
        ep = p.load_episode(n)
        probs = validate_episode(ep, p.bible, p.config.spec)
        if probs and not a.force:
            raise SystemExit("validate failed:\n  " + "\n  ".join(probs))
        out = assemble_episode(p, ep, fontsdir=a.fontsdir)
        issues = check_spec(out, p.config.spec)
        print("  spec:", "OK" if not issues else "; ".join(issues))
        audio_issues = check_final_audio(out)
        if audio_issues:
            print("  audio warn:", "; ".join(audio_issues))


def cmd_poc(a):
    p = Project.load(a.project)
    m = poc_report(p, p.load_episode(a.episode or 1))
    print(json.dumps({k: m[k] for k in ("continuity", "lipsync", "speed_cost", "spec_problems")},
                     ensure_ascii=False, indent=2))


def cmd_approve(a):
    p = Project.load(a.project)
    approve(p, a.episode, "final" if a.final else "storyboard")
    print(f"ep{a.episode:02d}: {'finished episode' if a.final else 'storyboard'} approved")


def cmd_review(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    if a.verdict:
        shot = next((s for s in ep.shots if s.id == a.shot), None)
        if shot is None:
            raise SchemaError(f"no shot {a.shot} in ep{a.episode:02d}")
        record_look(p, ep, shot, a.verdict, a.note)
        print(f"{a.shot}: {a.verdict}" + ("; unpicked, `gen` makes a new take" if a.verdict == "fail" else ""))
        return
    ids = [a.shot] if a.shot else not_looked_at(p, ep)
    shots = [s for s in ep.shots if s.id in ids and s.selected_take]
    with ThreadPoolExecutor(3) as pool:
        for s, picture in zip(shots, pool.map(lambda s: sheet(p, ep, s), shots)):
            print(f"{s.id}  {picture}\n      {expected(p, s)}")
    print(f"{len(shots)} to look at; then: dramaforge review {p.root} -e {ep.number} SHOT pass|fail --note ...")


def cmd_qa(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    run_asr = a.asr or not a.vision
    results = qa_episode(
        p, ep,
        only=_split_csv(a.shots) or None,
        run_asr=run_asr,
        run_vision=a.vision,
        check_video=a.video_defects,
        backend=a.backend,
        apply=a.apply,
        min_asr_sim=a.min_sim,
    )
    failed = 0
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        detail = "; ".join(r.issues) if r.issues else "ok"
        extra = f" | asr={r.transcript!r}" if r.transcript else ""
        print(f"  {r.shot_id:5} {status:4} score={r.score:.2f}  {detail}{extra}")
        if not r.passed:
            failed += 1
    print(f"ep{ep.number:02d} QA: {len(results) - failed}/{len(results)} passed"
          + (" (applied to review state)" if a.apply else " (dry run; add --apply to record verdicts)"))
    if failed:
        sys.exit(1)


def cmd_run(a):
    """`next` in a loop, as long as the next step is a command."""
    done: set[tuple[str, str]] = set()
    if a.src:
        cmd_flow(argparse.Namespace(project=a.project, action="ingest", src=a.src, dry_run=False, episode=None))
    while True:
        p = Project.load(a.project)
        steps = next_steps(p, a.episode)
        if not steps:
            print("nothing to do: every episode is built and up to date")
            return
        st = steps[0]
        if st.kind != "run" or (st.what, st.command) in done:
            if st.kind == "run":
                print("stopped: this step was just run and is still the next one")
            if st.kind == "browser":  # leave the sheet, the material and the brief ready for the browser
                main(["flow", str(p.root)])
            for x in steps:
                print(x)
            return
        done.add((st.what, st.command))
        print(f"> {st.what}", flush=True)
        verb, rest = st.command.removeprefix("dramaforge ").split(" ", 1)
        main([verb, str(p.root), *rest.removeprefix(str(p.root)).split()])  # the path may contain spaces


def cmd_next(a):
    p = Project.load(a.project)
    steps = next_steps(p, a.episode)
    if not steps:
        print("nothing to do: every episode is built and up to date")
    for st in steps:
        print(st)


def cmd_check(a):
    spec = Project.load(a.project).config.spec if a.project else OutputSpec()
    issues = check_spec(Path(a.file), spec)
    print("OK" if not issues else "\n".join(issues))
    audio_issues = check_final_audio(Path(a.file))
    if audio_issues:
        print("audio warn: " + "; ".join(audio_issues))
    sys.exit(1 if issues else 0)


def cmd_ledger(a):
    led = Ledger(Project.load(a.project).root)
    rows = led.entries()
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(f"{r['kind']}:{r['tool']}", []).append(r)
    for k, rs in sorted(by.items()):
        secs = sum(r.get("seconds") or 0 for r in rs)
        cost = sum(r.get("cost_usd") or 0 for r in rs)
        used = sum(1 for r in rs if r.get("selected"))
        cr = sum((r.get("extra") or {}).get("flow_credits") or 0 for r in rs)
        print(f"{k:28} calls={len(rs):4} used={used:4} seconds={secs:8.1f} est=${cost:.2f}"
              + (f" flow_credits={cr:.0f}" if cr else ""))
    print(f"total est ${led.total_cost():.2f}  ({led.csv.relative_to(led.root)})")


def cmd_archive(a):
    p = Project.load(a.project)
    title = "".join("_" if ch in '<>:"/\\|?*' else ch for ch in p.config.title)
    out = p.p("out", f"{title}_process_files.zip")
    keep = ["project.json", "bible.json", "episodes", "refs", "takes", "audio", "handoff", "log", "out"]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for k in keep:
            base = p.p(k)
            files = [base] if base.is_file() else sorted(x for x in base.rglob("*") if x.is_file())
            for f in files:
                if f == out:
                    continue
                z.write(f, f.relative_to(p.root))
        for f in sorted(p.p("build").rglob("*.ass")) + sorted(p.p("build").rglob("*.srt")):
            z.write(f, f.relative_to(p.root))
    print(f"wrote {out.relative_to(p.root)}")


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # a Windows console can't print everything a script may contain
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(prog="dramaforge", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *, ep=False, ep_required=False):
        sp = sub.add_parser(name)
        sp.add_argument("project")
        if ep or ep_required:
            sp.add_argument("-e", "--episode", type=int, required=ep_required)
        sp.set_defaults(fn=fn)
        return sp

    sp = add("init", cmd_init); sp.add_argument("--title", required=True)
    add("import", cmd_import).add_argument("script")
    add("validate", cmd_validate, ep=True)
    sp = add("workflow", cmd_workflow); sp.add_argument("name", nargs="?")
    sp.add_argument("--account"); sp.add_argument("--credits", type=int); sp.add_argument("--budget", type=float)
    sp = add("run", cmd_run, ep=True); sp.add_argument("--from", dest="src")
    sp = add("approve", cmd_approve, ep_required=True); sp.add_argument("--final", action="store_true")
    sp = add("review", cmd_review, ep_required=True)
    sp.add_argument("shot", nargs="?"); sp.add_argument("verdict", nargs="?", choices=["pass", "fail"])
    sp.add_argument("--note", default="")
    add("providers", cmd_providers)
    sp = add("fit", cmd_fit, ep_required=True); sp.add_argument("--apply", action="store_true")
    add("board", cmd_board, ep=True)
    sp = add("animatic", cmd_animatic, ep_required=True)
    sp.add_argument("--hd", action="store_true", help="1080x1920 preview (default 540x960)")
    sp.add_argument("--no-audio", action="store_true", help="mute voice preview")
    sp = add("flow", cmd_flow, ep=True)
    sp.add_argument("action", nargs="?", choices=["status", "ingest", "upscale", "watch"], default="status")
    sp.add_argument("--from", dest="src"); sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--interval", type=float, default=2.0); sp.add_argument("--timeout", type=float, default=0.0)
    sp.add_argument("--once", action="store_true")
    sp = add("plan", cmd_plan, ep=True); sp.add_argument("--final", action="store_true"); sp.add_argument("-v", "--verbose", action="store_true")
    sp = add("refs", cmd_refs); sp.add_argument("--force", action="store_true"); sp.add_argument("--only", nargs="+", metavar="c01,l01"); sp.add_argument("--angles", nargs="+", metavar="side,topdown,low|all")
    sp = add("gen", cmd_gen, ep=True)
    sp.add_argument("--shots", nargs="+"); sp.add_argument("--takes", type=int)
    sp.add_argument("--final", action="store_true"); sp.add_argument("--force", action="store_true")
    add("takes", cmd_takes, ep_required=True)
    sp = add("select", cmd_select, ep_required=True)
    sp.add_argument("shot"); sp.add_argument("take"); sp.add_argument("--trim", type=float)
    sp = add("build", cmd_build, ep=True); sp.add_argument("--fontsdir"); sp.add_argument("--force", action="store_true")
    sp = sub.add_parser("check"); sp.add_argument("file"); sp.add_argument("project", nargs="?"); sp.set_defaults(fn=cmd_check)
    add("ledger", cmd_ledger)
    sp = add("qa", cmd_qa, ep_required=True)
    sp.add_argument("--asr", action="store_true"); sp.add_argument("--vision", action="store_true")
    sp.add_argument("--video-defects", action="store_true", help="also check for black frames (>=0.2s) and frozen video (>=1.0s)")
    sp.add_argument("--backend", choices=["auto", "heuristic", "whisper", "gemini"], default="auto")
    sp.add_argument("--shots", nargs="+"); sp.add_argument("--min-sim", type=float, default=0.65)
    sp.add_argument("--apply", action="store_true")
    add("poc", cmd_poc, ep=True)
    add("next", cmd_next, ep=True)
    add("archive", cmd_archive)

    a, extra = ap.parse_known_args(argv)
    if a.cmd == "review" and a.shot is None and extra and not extra[0].startswith("-"):
        a.shot = extra.pop(0)
        if extra and not extra[0].startswith("-"):
            verdict = extra.pop(0)
            if verdict not in ("pass", "fail"):
                ap.error(f"argument verdict: invalid choice: {verdict!r} (choose from 'pass', 'fail')")
            a.verdict = verdict
    if extra:
        ap.error(f"unrecognized arguments: {' '.join(extra)}")
    try:
        a.fn(a)
    except (SchemaError, ProviderError, MediaError) as e:
        raise SystemExit(f"error: {e}")


if __name__ == "__main__":
    main()
