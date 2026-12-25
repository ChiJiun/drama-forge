"""Per-shot generation with takes, fallback and automatic first-pass review."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .ledger import Ledger
from .media import MediaError, analyze, extract_frame, letterbox, summary
from .project import Project
from .prompts import build_request
from .providers import video_provider
from .providers.base import NotReady, ProviderError
from .router import choose
from .schema import Episode, Shot


class BudgetExceeded(ProviderError):
    pass


def existing_takes(project: Project, ep: int, shot: Shot) -> list[Path]:
    d = project.takes_dir(ep, shot.id)
    return sorted(p for p in d.iterdir() if p.suffix in {".mp4", ".mov", ".webm"})


def next_take_path(project: Project, ep: int, shot: Shot) -> Path:
    d = project.takes_dir(ep, shot.id)
    n = len([p for p in d.glob("t*.json")]) + 1
    return d / f"t{n:02d}.mp4"


def review_take(path: Path, shot: Shot) -> tuple[list[str], list[str]]:
    """Machine review of a take -> (blocking issues, warnings).

    Blocking: unreadable, too short, not 9:16, black frames or a hard cut inside the
    part of the clip the edit will use. Warning: frozen picture (the model stalled),
    cuts/black outside the used part. Faces, hands and continuity still need a human
    or vision model (skills/review-checklist.md).
    """
    try:
        info = summary(path)
    except MediaError as e:
        return [f"unreadable: {e}"], []
    if "width" not in info:
        return ["no video stream"], []
    block, warn = [], []
    need = shot.duration + shot.trim_start
    if info["duration"] + 0.05 < need:
        block.append(f"too short: {info['duration']:.2f}s < {need:.2f}s")
    if abs(info["width"] / info["height"] - 9 / 16) > 0.02:
        block.append(f"not 9:16 ({info['width']}x{info['height']})")
    try:
        a = analyze(path, start=shot.trim_start, duration=shot.duration)
    except (MediaError, OSError) as e:
        warn.append(f"analysis failed: {e}")
        return block, warn
    for s, e in a["black"]:
        block.append(f"black {s:.1f}-{e:.1f}s")
    for c in a["cuts"]:
        block.append(f"hard cut at {c:.1f}s")
    for s, e in a["frozen"]:
        if e - s >= 0.6 * shot.duration:
            warn.append(f"frozen {s:.1f}-{e:.1f}s")
    try:
        lb = letterbox(path, start=shot.trim_start, duration=shot.duration)
    except (MediaError, OSError):
        lb = None
    if lb:
        warn.append(f"letterboxed: picture {lb[0]}x{lb[1]} inside {info['width']}x{info['height']}"
                    " (build fills the bars with a blurred copy; regenerate for full frame)")
    return block, warn


def continuity_frame(project: Project, ep: Episode, shot: Shot) -> Path | None:
    """Last used frame of `continue_from`'s selected take, saved under refs/frames/."""
    if not shot.continue_from:
        return None
    prev = next((s for s in ep.shots if s.id == shot.continue_from), None)
    if prev is None or not prev.selected_take:
        return None
    src = project.resolve(prev.selected_take)
    d = project.p("refs", "frames")
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"ep{ep.number:02d}_{prev.id}_{Path(prev.selected_take).stem}_out.png"
    if not dst.exists():
        extract_frame(src, prev.trim_start + prev.duration - 1 / project.config.spec.fps, dst)
    return dst


def generate_shot(project: Project, ep: Episode, shot: Shot, *, resolution: str,
                  takes: int, ledger: Ledger, reselect: bool = False, log=print) -> list[Path]:
    """Generate `takes` good takes. With reselect, the first new good take replaces the
    current selection (used by `gen --force`, e.g. final-quality re-renders)."""
    made: list[Path] = []
    tried: set[str] = set()
    cont = continuity_frame(project, ep, shot)
    if shot.continue_from and cont is None:
        log(f"  {shot.id}: waiting for {shot.continue_from} to have a selected take (continue_from)")
        return made
    budget = takes + max(0, project.config.auto_retry)
    good = 0
    while good < takes and budget > 0:
        budget -= 1
        while True:
            choice = choose(project, ep.number, shot, resolution, exclude=tried)
            if choice.provider is None:
                log(f"  {shot.id}: no provider can do this shot -> {'; '.join(choice.reasons)}")
                return made
            budget_usd = project.config.budget_usd
            if budget_usd is not None and choice.est_cost is None:
                raise BudgetExceeded(f"budget_usd is set but {choice.provider} has no price at {choice.resolution}; "
                                     f"add \"{choice.provider}:{choice.resolution}\" (US$/s) to project.json prices")
            if budget_usd is not None and choice.est_cost:
                spent = ledger.total_cost()
                if spent + choice.est_cost > budget_usd:
                    log(f"  {shot.id}: stopped, budget ${budget_usd:.2f} would be exceeded "
                        f"(logged ${spent:.2f} + this take ${choice.est_cost:.2f})")
                    raise BudgetExceeded(f"budget ${budget_usd:.2f} reached")
            prov = video_provider(choice.provider, project.root)
            req = build_request(project, ep.number, shot, choice.resolution or resolution)
            req.seconds = choice.gen_seconds or req.seconds
            if cont is not None:
                req.first_frame = str(cont)
                req.prompt = "Continue seamlessly from the provided first frame (same framing, light and wardrobe). " + req.prompt
                if req.kind in {"t2v", "ref2v"}:
                    req.kind = "i2v" if "i2v" in prov.caps.kinds else req.kind
            req.ref_images = req.ref_images[: prov.caps.max_ref_images]
            req.ref_labels = req.ref_labels[: prov.caps.max_ref_images]
            out = next_take_path(project, ep.number, shot)
            try:
                res = prov.generate(req, out)
            except NotReady as e:
                log(f"  {shot.id}: {e}")
                return made
            except (ProviderError, MediaError, OSError) as e:
                log(f"  {shot.id}: {choice.provider} failed ({e}); trying next provider")
                ledger.record(kind="video-error", episode=ep.number, shot=shot.id,
                              tool=choice.provider, model=getattr(prov, "model", "?"),
                              prompt=req.prompt, refs=req.ref_images, output=None,
                              seconds=req.seconds, extra={"error": str(e)[:500]})
                tried.add(choice.provider)
                continue
            if f"{choice.provider}:{req.resolution}" in project.config.prices:
                cost = choice.est_cost  # the project's own price table wins
            else:
                cost = res.cost_usd if res.cost_usd is not None else choice.est_cost
            issues, warnings = review_take(res.path, shot)
            sidecar = {"provider": choice.provider, "model": res.model, "request": asdict(req),
                       "cost_usd": cost, "review": issues, "warnings": warnings, "raw": res.raw}
            res.path.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n",
                                                     encoding="utf-8")
            ledger.record(kind="video", episode=ep.number, shot=shot.id, tool=choice.provider,
                          model=res.model, prompt=req.prompt, refs=req.ref_images, output=res.path,
                          seconds=res.seconds, cost_usd=cost,
                          request={k: v for k, v in asdict(req).items() if k != "prompt"},
                          extra={"review": issues, "warnings": warnings, **res.raw})
            notes = issues + [f"warn: {w}" for w in warnings]
            log(f"  {shot.id}: {choice.provider} -> {res.path.name}"
                f"{' (' + '; '.join(notes) + ')' if notes else ''}")
            made.append(res.path)
            if not issues:
                good += 1
                if shot.selected_take is None or reselect:
                    shot.selected_take = res.path.relative_to(project.root).as_posix()
                    shot.trim_start = 0.0 if reselect else shot.trim_start
                    reselect = False
            elif budget > 0:
                log(f"  {shot.id}: failed review, regenerating ({budget} tries left)")
            break
    return made


def generate_episode(project: Project, ep: Episode, *, resolution: str, takes: int,
                     only: list[str] | None = None, force: bool = False, log=print) -> None:
    ledger = Ledger(project.root)
    for shot in ep.shots:
        if only and shot.id not in only:
            continue
        if shot.selected_take and not force:
            continue
        generate_shot(project, ep, shot, resolution=resolution, takes=takes, ledger=ledger,
                      reselect=force, log=log)
        project.save_episode(ep)  # persist selections as we go
