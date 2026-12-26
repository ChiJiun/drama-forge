"""dramaforge command line.

  dramaforge next PROJECT [-e 1]               what to do next (the agent loop's single entry point)
  dramaforge init PROJECT --title 名稱
  dramaforge import PROJECT 劇本.md             new project from a filled templates/script-template.md
  dramaforge validate PROJECT [-e 1]
  dramaforge providers PROJECT                 which providers are usable right now
  dramaforge workflow PROJECT [flow|seedance]  show or switch the video workflow (or a provider name)
  dramaforge fit PROJECT -e 1 [--apply]        lengthen shots so every voice line fits
  dramaforge plan PROJECT -e 1 [--final]       provider choice + cost estimate per shot
  dramaforge refs PROJECT                      character sheets / location plates (image provider)
  dramaforge gen PROJECT -e 1 [--shots S01,S02] [--takes 2] [--final] [--force]
  dramaforge takes PROJECT -e 1                list takes, review notes, selection
  dramaforge board PROJECT -e 1                storyboard review page (HTML) -> out/
  dramaforge flow PROJECT                      Google Flow cards: status, BATCH.md, AGENT_PROMPT.md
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
import zipfile
from pathlib import Path

from .assemble import assemble_episode, check_spec
from .audio import fit_durations
from .board import build_board
from .flow_batch import flow_status, ingest, make_upscale_cards
from .lint import lint_episode
from .generate import committed_cost, existing_takes, generate_episode
from .ledger import Ledger
from .poc import poc_report
from .next_step import next_steps
from .media import MediaError
from .project import Project
from .providers import (IMAGE_PROVIDERS, TTS_PROVIDERS, VIDEO_PROVIDERS, image_provider,
                        tts_provider, video_provider, workflow_family)
from .providers.base import ImageRequest, NotReady, ProviderError
from .router import plan
from .schema import OutputSpec, SchemaError, validate_episode
from .script_import import import_script


def _eps(project: Project, n: int | None) -> list[int]:
    return [n] if n else project.episodes()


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
    if a.name:
        p.use_workflow(workflow_family(a.name))
    names = p.config.video_providers
    if p.config.route_strategy == "cheapest":
        print(f"cheapest of: {', '.join(names)}  (route_strategy; set it to \"order\" to use one workflow)")
    else:
        prov = video_provider(names[0], p.root)
        print(f"in use: {prov.name} ({'ready' if prov.available() else 'needs key/SDK, gen will stop'})"
              + (f"; standby: {', '.join(names[1:])}" if names[1:] else ""))
        if any(prov.caps.usd_per_second.values()) and p.config.budget_usd is None:
            print("  paid per second and budget_usd is not set: only your account balance limits spending")
    for n in p.episodes():
        pins = [f"{s.id}={s.provider}" for s in p.load_episode(n).shots if s.provider]
        if pins:
            print(f"  ep{n:02d} shots with their own provider (not switched): {', '.join(pins)}")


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
        p.save_episode(ep)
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
                                            "; now run `gen` / `refs` to file them"))
        return
    if a.action == "upscale":
        made = make_upscale_cards(p, _eps(p, a.episode))
        print(f"{len(made)} upscale cards")
    st = flow_status(p)
    for c in st["cards"]:
        state = "done" if c["_done"] else ("downloaded" if c["_in_inbox"] else "to do" if c["_needed"] else "not needed")
        print(f"  {c['card']:24} {c['type']:7} {state}")
    for f in st["stray"]:
        print(f"  ! inbox file matches no card: {f}")
    print(f"{len(st['todo'])} to do (~{st['credits']:.0f} Flow credits); "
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
    prov = next((image_provider(n, p.root) for n in p.config.image_providers
                 if image_provider(n, p.root).available()), None)
    if prov is None:
        raise ProviderError("no image provider available")
    waiting = 0

    def make(prompt, out, aspect="9:16"):
        nonlocal waiting
        try:
            prov.generate(ImageRequest(prompt=prompt, aspect_ratio=aspect), out)
        except NotReady:
            waiting += 1
            return
        ledger.record(kind="image", episode=None, shot=None, tool=prov.name, model=prov.model,
                      prompt=prompt, refs=[], output=out)
        print("  ", out.relative_to(p.root))

    for c in p.bible.characters:
        # One turnaround sheet per character (front, three-quarter, profile, full body in a
        # single image) is more self-consistent than separate generations, and costs one card.
        out = p.p("refs", f"{c.id}_sheet.png")
        if out.exists() and not a.force:
            continue
        prompt = (f"Character turnaround reference sheet of the same person: front close-up, three-quarter "
                  f"view, side profile and full body, arranged side by side on a plain light-grey background, "
                  f"even soft light, no text labels. {c.description.rstrip('.')}. "
                  f"Style: {p.bible.style.replace('vertical 9:16 ', '')}. Avoid: {p.bible.negative}")
        make(prompt, out, aspect="16:9")
    for loc in p.bible.locations:
        out = p.p("refs", f"{loc.id}_plate.png")
        if out.exists() and not a.force:
            continue
        prompt = f"Empty location plate, vertical 9:16, no people. {loc.description.rstrip('.')}. Style: {p.bible.style}. Avoid: {p.bible.negative}"
        make(prompt, out)
    if waiting:
        print(f"{waiting} image cards waiting in handoff/ (run `dramaforge flow`, then `flow ingest`, then `refs` again)")
    print("Add the sheets you approve to bible.json ref_images.")


def cmd_gen(a):
    p = Project.load(a.project)
    res = p.config.final_resolution if a.final else p.config.draft_resolution
    for n in _eps(p, a.episode):
        ep = p.load_episode(n)
        print(f"ep{n:02d}: generating @ {res}")
        go_on = generate_episode(p, ep, resolution=res, takes=a.takes or p.config.takes_per_shot,
                                 only=a.shots.split(",") if a.shots else None, force=a.force, reload=True)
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
            print(f"   {t.name}  {meta.get('provider', '?'):12} {'; '.join(notes) or 'ok'}")


def cmd_select(a):
    p = Project.load(a.project)
    ep = p.load_episode(a.episode)
    shot = next(s for s in ep.shots if s.id == a.shot)
    take = next((t for t in existing_takes(p, ep.number, shot) if t.stem == a.take), None)
    if take is None:
        raise SystemExit(f"no take {a.take} for {a.shot}")
    shot.selected_take = take.relative_to(p.root).as_posix()
    if a.trim is not None:
        shot.trim_start = a.trim
    p.save_episode(ep)
    print(f"{a.shot} -> {shot.selected_take} (trim {shot.trim_start}s)")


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


def cmd_poc(a):
    p = Project.load(a.project)
    m = poc_report(p, p.load_episode(a.episode or 1))
    print(json.dumps({k: m[k] for k in ("continuity", "lipsync", "speed_cost", "spec_problems")},
                     ensure_ascii=False, indent=2))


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
    add("workflow", cmd_workflow).add_argument("name", nargs="?")
    add("providers", cmd_providers)
    sp = add("fit", cmd_fit, ep_required=True); sp.add_argument("--apply", action="store_true")
    add("board", cmd_board, ep=True)
    sp = add("flow", cmd_flow, ep=True)
    sp.add_argument("action", nargs="?", choices=["status", "ingest", "upscale"], default="status")
    sp.add_argument("--from", dest="src"); sp.add_argument("--dry-run", action="store_true")
    sp = add("plan", cmd_plan, ep=True); sp.add_argument("--final", action="store_true"); sp.add_argument("-v", "--verbose", action="store_true")
    sp = add("refs", cmd_refs); sp.add_argument("--force", action="store_true")
    sp = add("gen", cmd_gen, ep=True)
    sp.add_argument("--shots"); sp.add_argument("--takes", type=int)
    sp.add_argument("--final", action="store_true"); sp.add_argument("--force", action="store_true")
    add("takes", cmd_takes, ep_required=True)
    sp = add("select", cmd_select, ep_required=True)
    sp.add_argument("shot"); sp.add_argument("take"); sp.add_argument("--trim", type=float)
    sp = add("build", cmd_build, ep=True); sp.add_argument("--fontsdir"); sp.add_argument("--force", action="store_true")
    sp = sub.add_parser("check"); sp.add_argument("file"); sp.add_argument("project", nargs="?"); sp.set_defaults(fn=cmd_check)
    add("ledger", cmd_ledger)
    add("poc", cmd_poc, ep=True)
    add("next", cmd_next, ep=True)
    add("archive", cmd_archive)

    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except (SchemaError, ProviderError, MediaError) as e:
        raise SystemExit(f"error: {e}")


if __name__ == "__main__":
    main()
