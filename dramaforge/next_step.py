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

from .flow_batch import _parse_video_card, load_cards, todo
from .generate import open_job
from .lint import lint_episode
from .project import Project
from .providers.fal_seedance import job_stuck
from .router import choose
from .schema import validate_episode


@dataclass
class Step:
    kind: str  # "run" (a dramaforge command) | "browser" (Flow cards) | "human" (needs the user)
    what: str
    command: str = ""

    def __str__(self) -> str:
        return f"[{self.kind}] {self.what}" + (f"\n    $ {self.command}" if self.command else "")


def _flow_wanted(project: Project, card: dict) -> bool:
    """False for cards left over from before the project (or that shot) moved off Flow."""
    if card["type"] == "image":
        return "flow" in project.config.image_providers
    if card["type"] == "upscale":
        return True
    ep, shot_id, _ = _parse_video_card(card["card"])
    n = int(ep[2:])
    if n not in project.episodes():
        return False
    shot = next((s for s in project.load_episode(n).shots if s.id == shot_id), None)
    return shot is not None and choose(project, n, shot, project.config.draft_resolution).provider == "flow"


def _job_step(project: Project, ep) -> Step | None:
    """Paid jobs already submitted: collect them before asking for more money."""
    jobs = [(s, j) for s in ep.shots if (j := open_job(project, ep.number, s)) is not None]
    if not jobs:
        return None
    gen = f"dramaforge gen {project.root} -e {ep.number} --shots "
    good = [s for s, j in jobs if not job_stuck(j)]
    good = [s for s in good if not s.selected_take] or good
    if good:
        # `gen` only collects while a job is open, so --force can't start a new generation
        force = " --force" if all(s.selected_take for s in good) else ""
        return Step("run", f"ep{ep.number:02d}: collect {len(good)} already submitted jobs (no new charge)",
                    gen + ",".join(s.id for s in good) + force)
    return Step("human", f"ep{ep.number:02d}: paid jobs of {', '.join(s.id for s, _ in jobs)} can't be collected; "
                "`gen` prints the file to delete once you've checked fal.ai's request history",
                gen + ",".join(s.id for s, _ in jobs))


def _gen_step(project: Project, n: int, shots: list) -> Step:
    """`gen` as a plain command when it costs nothing, as a human decision when it doesn't."""
    choices = {s.id: choose(project, n, s, project.config.draft_resolution) for s in shots}
    stuck = {s.id for s in shots if choices[s.id].provider is None}
    first_stuck = next(iter([s.id for s in shots if s.id in stuck]), None)
    for s in shots:  # shots that continue from a stuck one have to wait too
        if s.continue_from in stuck:
            stuck.add(s.id)
    doable = [s for s in shots if s.id not in stuck]
    if not doable:
        return Step("human", f"ep{n:02d}: no provider can do {first_stuck} "
                    f"-> {'; '.join(choices[first_stuck].reasons)}", f"dramaforge providers {project.root}")
    ids = f"{len(doable)} shots ({', '.join(s.id for s in doable[:6])}{'…' if len(doable) > 6 else ''})"
    command = f"dramaforge gen {project.root} -e {n}"
    if stuck:
        command += " --shots " + ",".join(s.id for s in doable)
    paid = [choices[s.id] for s in doable if choices[s.id].est_cost != 0]
    if paid:
        total = sum(c.est_cost or 0 for c in paid)
        unknown = sum(c.est_cost is None for c in paid)
        return Step("human", f"ep{n:02d}: approve paid generation of {ids} with "
                    f"{', '.join(sorted({c.provider for c in paid}))}, about US${total:.2f} for one take each"
                    + (f" plus {unknown} shots with no known price" if unknown else "") + "; then run", command)
    return Step("run", f"ep{n:02d}: generate {ids}", command)


def next_steps(project: Project, episode: int | None = None) -> list[Step]:
    P = str(project.root)
    steps: list[Step] = []
    cards = load_cards(project)
    work = [c for c in todo(cards) if _flow_wanted(project, c)]
    inbox = [c for c in cards if c["_in_inbox"] and not c["_done"] and _flow_wanted(project, c)]

    # 0) anything downloaded but not filed yet
    if inbox:
        kinds = {c["type"] for c in inbox}
        if "image" in kinds:
            steps.append(Step("run", f"file {sum(c['type'] == 'image' for c in inbox)} downloaded images",
                              f"dramaforge refs {P}"))
        if "video" in kinds:
            # name the shots: a bare `gen` could start paid generation of the others
            by_ep: dict[int, list[str]] = {}
            for c in inbox:
                if c["type"] == "video":
                    ep, shot_id, _ = _parse_video_card(c["card"])
                    by_ep.setdefault(int(ep[2:]), []).append(shot_id)
            for n, ids in sorted(by_ep.items()):
                steps.append(Step("run", f"file {len(ids)} downloaded clips",
                                  f"dramaforge gen {P} -e {n} --shots {','.join(dict.fromkeys(ids))}"))
        if steps:
            return steps

    # 1) Flow cards waiting to be generated
    if work:
        credits = sum((c["settings"].get("credits") or 0) for c in work)
        steps.append(Step("browser", f"generate {len(work)} Flow cards (~{credits:.0f} credits) from "
                          "handoff/BATCH.md following handoff/AGENT_PROMPT.md, download each result",
                          f"dramaforge flow {P}"))
        steps.append(Step("run", "match the downloads to the cards",
                          f"dramaforge flow {P} ingest --from <download folder>"))
        return steps

    # 2) reference sheets
    b = project.bible
    missing = [r for c in b.characters for r in c.ref_images if not project.resolve(r).exists()]
    missing += [r for loc in b.locations for r in loc.ref_images if not project.resolve(r).exists()]
    if missing:
        steps.append(Step("run", f"make {len(missing)} missing reference images", f"dramaforge refs {P}"))
        return steps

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
        gone = [s.id for s in ep.shots if s.selected_take and not project.resolve(s.selected_take).exists()]
        if gone:  # e.g. a fresh clone: generated media is not in git
            steps.append(Step("human", f"ep{n:02d}: selected takes of {', '.join(gone[:6])} are not on this machine; "
                              "copy the project's takes/ folder here, or regenerate them",
                              f"dramaforge gen {P} -e {n} --shots {','.join(gone)} --force"))
            return steps
        if any("run `fit`" in w for w in lint_episode(project, ep)):
            steps.append(Step("run", f"ep{n:02d}: lengthen shots so lines fit", f"dramaforge fit {P} -e {n} --apply"))
            return steps
        pending = [s for s in ep.shots if not s.selected_take]
        if pending:
            steps.append(_gen_step(project, n, pending))
            return steps
        if project.config.flow_upscale:
            need = []
            for s in ep.shots:
                side = project.resolve(s.selected_take).with_suffix(".json")
                meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
                if meta.get("provider") == "flow" and not meta.get("upscaled_from") \
                        and meta.get("request", {}).get("seconds", 99) <= 10:
                    need.append(s.id)
            if need:
                steps.append(Step("run", f"ep{n:02d}: free 1080p upscale cards for {len(need)} picked takes",
                                  f"dramaforge flow {P} upscale -e {n}"))
                return steps
        out = project.p("out", f"ep{n:02d}_final.mp4")
        newest = max((project.resolve(s.selected_take).stat().st_mtime for s in ep.shots), default=0)
        newest = max(newest, project.episode_path(n).stat().st_mtime)
        if not out.exists() or out.stat().st_mtime < newest:
            steps.append(Step("run", f"ep{n:02d}: assemble, subtitle and check the episode",
                              f"dramaforge build {P} -e {n}"))
            return steps
    return steps
