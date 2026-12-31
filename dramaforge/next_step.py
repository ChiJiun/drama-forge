"""`dramaforge next PROJECT`: the harness's state machine.

Looks at the project folder and returns the next actions, in order, as commands an
agent can run (or human steps it must hand over). An agent loop is just:

    while True:
        steps = next_steps(project)
        if not steps: break
        do steps[0]   # run the command, or work the Flow cards in the browser

Nothing here changes files; it only reads state.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .audio import paid_lines
from .flow_batch import card_shot, cards_to_move, current_tool, flow_wanted, load_cards, needs_names, \
    todo, upscaled
from .generate import committed_cost, open_job, sent_notes
from .ledger import Ledger
from .lint import lint_episode
from .project import Project
from .providers import image_provider, video_provider
from .providers.base import ProviderError, env, resolution_lines
from .providers.flow_handoff import HANDOFF
from .providers.fal_seedance import job_blocked, job_stuck
from .review import approved, failed_looks, not_looked_at, outdated_cards, refused_cards
from .router import _price as price, candidates, choose
from .schema import SchemaError, Shot, validate_episode


@dataclass
class Step:
    kind: str  # "run" (a dramaforge command) | "browser" (Flow / Gemini app cards) | "review" (look at frames) | "human"
    what: str
    command: str = ""

    def __str__(self) -> str:
        return f"[{self.kind}] {self.what}" + (f"\n    $ {self.command}" if self.command else "")


def _inbox_steps(project: Project, clips: list[dict]) -> list[Step]:
    """Downloaded Flow clips are filed whichever workflow is in use: they are already made."""
    by_ep: dict[int, list[str]] = {}
    for c in clips:
        try:
            n, shot = card_shot(project, c)
        except SchemaError:
            continue
        if shot is not None and shot.id not in by_ep.setdefault(n, []):
            by_ep[n].append(shot.id)
    # name the shots: a bare `gen` would go on to generate the others
    return [Step("run", f"file {len(ids)} downloaded clips",
                 f"dramaforge gen {project.root} -e {n} --shots {','.join(ids)}")
            for n, ids in sorted(by_ep.items()) if ids]


def _paid_try(project: Project, n: int, shot: Shot, resolution: str) -> tuple[str, float | None] | None:
    """(resolution, US$) of one try with the tool in use, also when its key isn't set here; None when it is free."""
    c = choose(project, n, shot, resolution)
    if c.provider:
        return (c.resolution, c.est_cost) if c.paid else None
    for name in candidates(project, shot):
        prov = video_provider(name, project.root)
        res, seconds = prov.caps.fit_resolution(resolution), prov.caps.fit_duration(shot.duration)
        if res and seconds and any(prov.caps.usd_per_second.values()):
            return res, price(project, prov, res, seconds)
    return None


def _remade(project: Project, n: int, shot: Shot) -> bool:
    """The last paid clip of the shot, or the one on its way, was more than a draft. Says what was made and nothing
    else: whichever tool made it, whichever is in use now and whether its key is set."""
    job = open_job(project, n, shot)
    rows = [{**job[1], "tool": job[1].get("provider")}] if job else []
    rows += [r for r in reversed(Ledger(project.root).entries())
             if r.get("kind") == "video" and r["episode"] == n and r["shot"] == shot.id]
    for r in rows:
        try:
            caps = video_provider(r.get("tool"), project.root).caps
        except ProviderError:
            continue
        res = (r.get("request") or {}).get("resolution")
        if res and any(caps.usd_per_second.values()):
            draft = caps.fit_resolution(project.config.draft_resolution)
            return bool(draft) and resolution_lines(res) > resolution_lines(draft)
    return False


def _one_go(project: Project, n: int, shots: list[Shot]) -> tuple[list[Shot], str]:
    """(the shots one `gen` can make, its option): a shot already remade in the final resolution never goes back
    to a draft. Drafts come first, except those that go on from a shot that has to be remade.
    Every `gen` command this file hands out for filmed shots goes through here."""
    conf = project.config
    paid = {s.id: [_paid_try(project, n, s, r) for r in (conf.draft_resolution, conf.final_resolution)] for s in shots}
    remade = {s.id for s in shots if all(paid[s.id]) and paid[s.id][0][0] != paid[s.id][1][0] and _remade(project, n, s)}
    behind = set(remade)
    for _ in shots:
        behind |= {s.id for s in shots if s.continue_from in behind}
    drafts = [s for s in shots if s.id not in behind]
    return (drafts, "") if drafts else ([s for s in shots if s.id in remade], " --final")


def _price(project: Project, n: int, shots: list[Shot], final: str) -> str:
    """What one try costs, to be said wherever a person is asked to run it; empty when it is free."""
    conf = project.config
    paid = [x for s in shots if (x := _paid_try(project, n, s, conf.final_resolution if final else conf.draft_resolution))]
    return f" ({paid[0][0]}, about US${sum(cost or 0 for _, cost in paid):.2f} a try)" if paid else ""


def _job_step(project: Project, ep) -> Step | None:
    """Paid jobs already submitted: collect them before making anything new."""
    jobs = [(s, j) for s in ep.shots if (j := open_job(project, ep.number, s)) is not None]
    gen = f"dramaforge gen {project.root} -e {ep.number} --shots "
    good = [s.id for s, j in jobs if not job_blocked(*j)]
    broken_off = [s.id for s in ep.shots if sent_notes(project, ep.number, s)]
    if broken_off:
        return Step("run", f"ep{ep.number:02d}: write down {len(broken_off)} paid requests that were broken off "
                    "(no new charge)", gen + ",".join(broken_off))
    if good:
        now, final = _one_go(project, ep.number, [s for s in ep.shots if s.id in good])
        return Step("run", f"ep{ep.number:02d}: collect {len(now)} already submitted jobs (no new charge)",
                    gen + ",".join(s.id for s in now) + final)
    # a blocked job only matters while its shot still needs a clip from a paid workflow
    held = [(s, j) for s, j in jobs if not s.selected_take
            and ((c := choose(project, ep.number, s, project.config.draft_resolution)).paid or c.provider is None)]
    if not held:
        return None
    ids = ", ".join(s.id for s, _ in held)
    if all(job_stuck(j[1]) for _, j in held):
        why = "`gen` prints the file to delete once you've checked fal.ai's request history"
    elif not env("FAL_KEY"):
        why = "FAL_KEY is not set"
    else:
        why = "collecting keeps failing; check fal.ai, then try `gen` again"
    now, final = _one_go(project, ep.number, [s for s, _ in held])
    return Step("human", f"ep{ep.number:02d}: paid jobs of {ids} can't be collected: {why}. "
                f"Or go on with Flow: `dramaforge workflow {project.root} flow`",
                gen + ",".join(s.id for s in now) + final)


def _gen_step(project: Project, n: int, shots: list) -> Step:
    """`gen` for the shots the workflow in use can go on with, otherwise a human step.

    A paid shot is started by itself only once: if that attempt didn't give a usable take,
    a person looks at it before more money goes in."""
    rows = [r for r in Ledger(project.root).entries() if r.get("kind") in {"video", "video-error"}]
    now, final = _one_go(project, n, shots)
    some, shots = len(now) < len(shots), now
    choices = {s.id: choose(project, n, s, project.config.final_resolution if final else project.config.draft_resolution)
               for s in shots}
    account = rows and (rows[-1].get("extra") or {}).get("account") is True  # in a Flow row it is the account's name
    held: dict[str, str] = {}
    for s in shots:
        c = choices[s.id]
        if c.provider is None:
            held[s.id] = f"the workflow in use can't do {s.id} -> {'; '.join(c.reasons)}"
        elif c.paid and account and rows[-1]["tool"] == c.provider:
            held[s.id] = f"{c.provider} stopped: {rows[-1]['extra']['error'][:200]}. Fix that, then run"
        elif c.paid and any(r["episode"] == n and r["shot"] == s.id and (final or r["tool"] == c.provider)
                            and ((x := r.get("extra") or {}).get("account") is not True or x.get("charged")) for r in rows):
            held[s.id] = (f"{s.id} already had a paid try{'' if final else f' with {c.provider}'} and has no selected take; look at "
                          "`dramaforge takes`, then `select` one, change the shot, or run this to pay for a new try")
        elif s.continue_from in held:  # it has to wait too
            held[s.id] = held[s.continue_from]
    P = project.root
    doable = [s for s in shots if s.id not in held]
    if not doable:
        why = next(iter(held.values()))
        same = [s.id for s in shots if held[s.id] == why]
        why += _price(project, n, [s for s in shots if s.id in same], final)
        return Step("human", f"ep{n:02d}: {why}. Or switch: `dramaforge workflow {P} flow|gemini-app|seedance`",
                    f"dramaforge gen {P} -e {n}{final} --shots {','.join(same)}")
    command = f"dramaforge gen {P} -e {n}{final}" + (" --shots " + ",".join(s.id for s in doable) if held or some else "")
    what = f"ep{n:02d}: generate {len(doable)} shots ({', '.join(s.id for s in doable[:6])}{'…' if len(doable) > 6 else ''})"
    known = {s.id for s in project.load_episode(n).shots}
    if lost := sorted({f.parent.name for f in project.p("takes", f"ep{n:02d}").glob("*/.t*.fal-job")} - known):
        what += f". Note: {', '.join(lost)} left the shot list with a paid clip not collected; name it that again to get it"
    paid = [choices[s.id] for s in doable if choices[s.id].paid]
    if not paid:
        return Step("run", what, command)
    conf = project.config
    one = sum(c.est_cost or 0 for c in paid)
    most = one * (conf.takes_per_shot + max(0, conf.auto_retry))
    unknown = sum(c.est_cost is None for c in paid)
    what += (f" with {', '.join(sorted({c.provider for c in paid}))}, paid: about US${one * conf.takes_per_shot:.2f}, "
             f"at most US${most:.2f} with automatic retries"
             + (f", plus {unknown} shots with no known price" if unknown else ""))
    if conf.budget_usd is None:
        return Step("human", f"{what}. No spending limit is set; ask the user for one, set it with "
                    f"`dramaforge workflow {P} --budget <US dollars>` and run again. Without a limit only this command goes on",
                    command)
    else:
        left = conf.budget_usd - Ledger(P).total_cost() - committed_cost(project)
        first = choices[doable[0].id]
        if unknown or (first.est_cost or 0) > left:
            return Step("human", f"{what}. Stopped: budget_usd has US${max(left, 0):.2f} left"
                        + (" and needs a price for every shot" if unknown else "")
                        + "; raise it in project.json or switch workflow, then run", command)
    return Step("run", what, command)


def _voice_step(project: Project, ep, what: str, command: str) -> Step:
    """A command that records the voice-over; asks first when a line would be charged for."""
    lines = paid_lines(project, ep)
    if not lines:
        return Step("run", what, command)
    return Step("human", f"{what}. This records {len(lines)} voice lines with {', '.join(sorted(set(lines)))}, which charges for "
                "them (budget_usd doesn't cover voices); ask the user, then run", command)


def _draft_note(project: Project, ep) -> str:
    """What the finished episode still shows in the cheap draft resolution of a paid service."""
    conf = project.config
    want = max("720p", conf.final_resolution, key=resolution_lines)
    here: list[str] = []  # can be remade with the tool in use
    away: dict[str, list[str]] = {}  # made with another one
    cost, made = 0.0, ""
    for s in ep.shots:
        side = project.resolve(s.selected_take).with_suffix(".json")
        meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
        res = (meta.get("request") or {}).get("resolution")
        try:
            caps = video_provider(meta.get("provider"), project.root).caps
        except ProviderError:
            continue
        better = caps.fit_resolution(want)
        if not res or not any(caps.usd_per_second.values()) or not better or resolution_lines(res) >= resolution_lines(better):
            continue
        made = res
        c = choose(project, ep.number, s, want)
        if c.provider == meta["provider"]:
            here.append(s.id)
            cost += c.est_cost or 0
        else:
            away.setdefault(meta["provider"], []).append(s.id)
    if not made:
        return ""
    count = len(here) + sum(map(len, away.values()))
    note = f"tell the user that {count} shots are {made} drafts, enlarged. "
    if here:
        setting = "" if want == conf.final_resolution else f'set "final_resolution": "{want}" in project.json, then '
        left = None if conf.budget_usd is None else \
            max(0.0, conf.budget_usd - Ledger(project.root).total_cost() - committed_cost(project))
        note += (f"For {want} instead, {setting}run `dramaforge gen {project.root} -e {ep.number} --final --force --takes 1 "
                 f"--shots {','.join(here)}` (about US${cost:.2f} more, at most US${cost * (1 + max(0, conf.auto_retry)):.2f} "
                 "with automatic retries"
                 + (f"; only US${left:.2f} of the limit is left, raise it first with `workflow --budget`"
                    if left is not None and left < cost else "")
                 + "; these are new clips, to be looked at again). ")
    for tool, ids in away.items():
        note += f"{', '.join(ids)}: remaking in {want} needs {tool} again (`dramaforge workflow {project.root} {tool}`). "
    return note + "To keep the drafts: "


def _browser_steps(project: Project, cards: list[dict], work: list[dict]) -> list[Step]:
    """Cards somebody has to make in the browser."""
    P = str(project.root)
    steps = []
    credits = sum((c["settings"].get("credits") or 0) for c in work)
    ups = [c for c in work if c["type"] == "upscale"]  # only possible where the clip was made
    jobs = []
    if len(ups) < len(work):
        jobs.append(f"generate {len(work) - len(ups)} cards in {HANDOFF[current_tool(project)].tool}"
                    + (f", account {project.config.account}" if project.config.account else "")
                    + (f" (~{credits:.0f} credits)" if credits else ""))
    if ups:
        of = {name: sum(c.get("account", "") == name for c in ups) for name in sorted({c.get("account", "") for c in ups})}
        where = "/".join((name or "the first one, not named") + (f" ({n})" if len(of) > 1 else "") for name, n in of.items())
        named = any(of) or project.config.account
        jobs.append(f"upscale {len(ups)} picked clips in Google Flow" + (f", account {where}" if named else "")
                    + " (free; if you can't go back there, set flow_upscale to null in project.json)")
    steps.append(Step("browser", " and ".join(jobs) + ", from "
                      "handoff/BATCH.md following handoff/AGENT_PROMPT.md, download each result"
                      + (" and rename it to its card name" if needs_names(project, cards) else ""),
                      f"dramaforge flow {P}"))
    steps.append(Step("run", "match the downloads to the cards and go on",
                      f"dramaforge run {P} --from <download folder>"))
    return steps


def next_steps(project: Project, episode: int | None = None) -> list[Step]:
    P = str(project.root)
    steps: list[Step] = []
    cards = load_cards(project)
    work = [c for c in todo(cards) if flow_wanted(project, c)]
    inbox = [c for c in cards if c["_in_inbox"] and not c["_done"]
             and (c["type"] == "video" or c["_needed"] and flow_wanted(project, c))]

    # 0) anything downloaded but not filed yet
    images = [Path(c["card"]).stem.removeprefix("img_").rsplit("_", 1)[0] for c in inbox if c["type"] == "image"]
    if images:  # only those: another one could be charged for
        steps.append(Step("run", f"file {len(images)} downloaded images", f"dramaforge refs {P} --only {','.join(images)}"))
    steps += _inbox_steps(project, [c for c in inbox if c["type"] == "video"])
    if steps:
        return steps

    if ups := [c for c in cards if c["type"] == "upscale" and c["_in_inbox"] and not c["_done"]]:
        return [Step("run", f"file {len(ups)} upscaled clips", f"dramaforge flow {P}")]

    # 1) cards waiting to be made in the browser (`workflow` moves them itself; this is for a hand-edited project.json)
    for n, ids in sorted(cards_to_move(project).items()):
        return [Step("run", f"ep{n:02d}: rewrite {len(ids)} open cards for {project.config.video_providers[0]}",
                     f"dramaforge gen {P} -e {n} --shots {','.join(ids)} --force")]
    # Upscales are free and can wait: those of another account hold up nothing but the cut of their own episode.
    def elsewhere(c: dict) -> bool:
        return c["type"] == "upscale" and (project.config.video_providers[0] != "flow" or c.get("account", "") != project.config.account)

    if episode:
        work = [c for c in work if c["type"] != "upscale" or c["episode"] == episode]
    ups = [c for c in work if c["type"] == "upscale"]
    if not all(map(elsewhere, work)):
        return _browser_steps(project, cards, work)

    # 2) reference sheets
    b = project.bible
    missing = [r for c in b.characters for r in c.ref_images if not project.resolve(r).exists()]
    missing += [r for loc in b.locations for r in loc.ref_images if not project.resolve(r).exists()]
    if missing:
        maker = next((m for i in project.config.image_providers if (m := image_provider(i, project.root)).available()), None)
        if getattr(maker, "paid", False):
            steps.append(Step("human", f"{len(missing)} reference images are missing and {maker.name} charges for each one "
                              "(budget_usd doesn't cover pictures); ask the user, then run", f"dramaforge refs {P}"))
        else:
            steps.append(Step("run", f"make {len(missing)} missing reference images", f"dramaforge refs {P}"))
        return steps

    waiting: list[dict] = []
    for n in ([episode] if episode else project.episodes()):
        ep = project.load_episode(n)
        probs = validate_episode(ep, b, project.config.spec)
        if probs:
            steps.append(Step("human", f"ep{n:02d}: fix the shot list ({len(probs)} problems)",
                              f"dramaforge validate {P} -e {n}"))
            return steps
        job_step = _job_step(project, ep)
        if job_step:
            steps.append(job_step)
            return steps
        gone = [s for s in ep.shots if s.selected_take and not project.resolve(s.selected_take).exists()]
        if gone:  # e.g. a fresh clone: generated media is not in git
            now, final = _one_go(project, n, gone)
            steps.append(Step("human", f"ep{n:02d}: selected takes of {', '.join(s.id for s in gone[:6])} are not on this "
                              "machine; copy the project's takes/ folder here, or regenerate them"
                              + _price(project, n, now, final),
                              f"dramaforge gen {P} -e {n}{final} --shots {','.join(s.id for s in now)} --force"))
            return steps
        if any("run `fit`" in w for w in lint_episode(project, ep)):
            steps.append(_voice_step(project, ep, f"ep{n:02d}: lengthen shots so lines fit", f"dramaforge fit {P} -e {n} --apply"))
            return steps
        pending = [s for s in ep.shots if not s.selected_take]
        if pending and project.config.confirm_storyboard and not approved(project, n, "storyboard"):
            board = project.p("out", f"ep{n:02d}_board.html")
            shown = [project.episode_path(n), project.p("project.json"), project.p("bible.json"),
                     *(project.resolve(r) for x in [*b.characters, *b.locations] for r in x.ref_images)]
            if not board.exists() or board.stat().st_mtime < max(f.stat().st_mtime for f in shown):
                steps.append(Step("run", f"ep{n:02d}: make the storyboard page", f"dramaforge board {P} -e {n}"))
            else:
                steps.append(Step("human", f"ep{n:02d}: show the user {board} (and optionally run `dramaforge animatic {P} -e {n}` "
                                  "for a 0-credit voiced preview); clips are generated only after they agree, then run",
                                  f"dramaforge approve {P} -e {n}"))
            return steps
        same = refused_cards(project, ep)
        if same:
            steps.append(Step("human", f"ep{n:02d}: text cards {', '.join(same)} failed the look and would come out the same; "
                              "change the line breaks (／) or the style in the shot's `notes`, or set your own picture as "
                              "`first_frame`. The words themselves belong to the user. Then run", f"dramaforge run {P}"))
            return steps
        open_ids = {s.id for s in pending}  # one that goes on from another has to wait for that one
        tired = [s for s in pending if s.continue_from not in open_ids and failed_looks(project, n, s) > max(0, project.config.auto_retry)]
        if tired:
            tired, final = _one_go(project, n, tired)
            steps.append(Step("human", f"ep{n:02d}: {', '.join(s.id for s in tired)} failed the look {project.config.auto_retry + 1} "
                              "times or more; stop regenerating, show the user the best take and change the shot "
                              f"(or `select` a take, or raise auto_retry), then run{_price(project, n, tired, final)}",
                              f"dramaforge gen {P} -e {n}{final} --shots {','.join(s.id for s in tired)}"))
            return steps
        if pending:
            steps.append(_gen_step(project, n, pending))
            return steps
        old = outdated_cards(project, ep)
        if old:
            steps.append(Step("run", f"ep{n:02d}: typeset {len(old)} changed text cards again ({', '.join(old)})",
                              f"dramaforge gen {P} -e {n} --shots {','.join(old)} --force"))
            return steps
        if project.config.visual_review and (look := not_looked_at(project, ep)):
            steps.append(Step("review", f"ep{n:02d}: look at the frames of {len(look)} picked takes ({', '.join(look[:6])}"
                              f"{'…' if len(look) > 6 else ''}) and record pass or fail for each",
                              f"dramaforge review {P} -e {n}"))
            return steps
        later = [c for c in ups if c["episode"] == n]
        if project.config.flow_upscale:
            need, asked = [], {(c["shot"], c["source"]) for c in later}
            for s in ep.shots:
                if (better := upscaled(project, s.selected_take)) != s.selected_take:  # picked again after its upscale
                    steps.append(Step("run", f"ep{n:02d}: use the 1080p copy of {s.id}",
                                      f"dramaforge select {P} -e {n} {s.id} {Path(better).stem}"))
                    return steps
                side = project.resolve(s.selected_take).with_suffix(".json")
                meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
                if meta.get("provider") == "flow" and not meta.get("upscaled_from") \
                        and meta.get("request", {}).get("seconds", 99) <= 10 and (s.id, s.selected_take) not in asked:
                    need.append(s.id)
            if need:
                steps.append(Step("run", f"ep{n:02d}: free 1080p upscale cards for {len(need)} picked takes",
                                  f"dramaforge flow {P} upscale -e {n}"))
                return steps
        if later:
            waiting += later
            continue
        out = project.p("out", f"ep{n:02d}_final.mp4")
        newest = max((project.resolve(s.selected_take).stat().st_mtime for s in ep.shots), default=0)
        newest = max(newest, project.episode_path(n).stat().st_mtime)
        if not out.exists() or out.stat().st_mtime < newest:
            if project.config.video_providers[0] != "mock" and set(project.config.tts_providers) <= {"mock"} \
                    and any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
                steps.append(Step("human", f"ep{n:02d}: voice-over lines, but no voice service is set, so they would be a test sound; "
                                  "let the user pick a service (tts_providers and each character's voice), or change those lines"
                                  " to mode \"native\" and regenerate. For a rough cut with the test sound run",
                                  f"dramaforge build {P} -e {n}"))
                return steps
            steps.append(_voice_step(project, ep, f"ep{n:02d}: assemble, subtitle and check the episode",
                                     f"dramaforge build {P} -e {n}"))
            return steps
        if project.config.confirm_final and not approved(project, n, "final"):
            steps.append(Step("human", f"ep{n:02d}: {_draft_note(project, ep)}the user watches {out} from start to end with "
                              "sound (lines, accent, subtitles); if it is fine, run", f"dramaforge approve {P} -e {n} --final"))
            return steps
    return _browser_steps(project, cards, waiting) if waiting else steps
