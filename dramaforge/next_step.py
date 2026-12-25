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

from .flow_batch import load_cards, todo
from .lint import lint_episode
from .project import Project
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
    if card["type"] == "image":
        return "flow" in project.config.image_providers
    if card["type"] == "upscale" or "flow" in project.config.video_providers:
        return True
    return any(s.provider == "flow" and card["card"].startswith(f"ep{n:02d}_{s.id}_")
               for n in project.episodes() for s in project.load_episode(n).shots)


def _gen_step(project: Project, n: int, shots: list) -> Step:
    """`gen` as a plain command when it costs nothing, as a human decision when it doesn't."""
    ids = f"{len(shots)} shots ({', '.join(s.id for s in shots[:6])}{'…' if len(shots) > 6 else ''})"
    command = f"dramaforge gen {project.root} -e {n}"
    choices = [choose(project, n, s, project.config.draft_resolution) for s in shots]
    stuck = [c for c in choices if c.provider is None]
    if stuck:
        return Step("human", f"ep{n:02d}: no provider can do {', '.join(c.shot for c in stuck[:6])} "
                    f"-> {'; '.join(stuck[0].reasons)}", f"dramaforge providers {project.root}")
    paid = [c for c in choices if c.est_cost != 0]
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
    # cards left over from before the project switched away from Flow don't block it
    work = [c for c in todo(cards) if _flow_wanted(project, c)]
    inbox = [c for c in cards if c["_in_inbox"] and not c["_done"]]

    # 0) anything downloaded but not filed yet
    if inbox:
        kinds = {c["type"] for c in inbox}
        if "image" in kinds:
            steps.append(Step("run", f"file {sum(c['type'] == 'image' for c in inbox)} downloaded images",
                              f"dramaforge refs {P}"))
        if "video" in kinds:
            steps.append(Step("run", f"file {sum(c['type'] == 'video' for c in inbox)} downloaded clips",
                              f"dramaforge gen {P}"))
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
