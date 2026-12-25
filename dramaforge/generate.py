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
from .providers.base import NotReady, ProviderError, VideoRequest, VideoResult, resolution_lines
from .providers.fal_seedance import job_path, read_job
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


def open_job(project: Project, ep: int, shot: Shot) -> dict | None:
    """The paid job submitted for this shot's next take and not collected yet."""
    f = job_path(next_take_path(project, ep, shot))
    return read_job(f) if f.exists() else None


def committed_cost(project: Project) -> float:
    """Money in submitted jobs that the ledger doesn't know about yet."""
    total = 0.0
    for f in project.p("takes").rglob(".*.fal-job"):
        job = read_job(f)
        total += _job_cost(project, job) or 0.0
    return total


def _job_cost(project: Project, job: dict) -> float | None:
    req = job.get("request", {})
    rate = project.config.prices.get(f"{job.get('provider')}:{req.get('resolution')}")
    return round(rate * req["seconds"], 4) if rate is not None else job.get("cost_usd")


def _provider_request(project: Project, ep: Episode, shot: Shot, prov, resolution: str,
                      seconds: float | None, cont: Path | None) -> VideoRequest:
    req = build_request(project, ep.number, shot, resolution)
    req.seconds = seconds or req.seconds
    if cont is not None:
        req.first_frame = str(cont)
        req.prompt = "Continue seamlessly from the provided first frame (same framing, light and wardrobe). " + req.prompt
        if req.kind in {"t2v", "ref2v"}:
            req.kind = "i2v" if "i2v" in prov.caps.kinds else req.kind
    req.ref_images = req.ref_images[: prov.caps.max_ref_images]
    req.ref_labels = req.ref_labels[: prov.caps.max_ref_images]
    return req


def _file_take(project: Project, ep: Episode, shot: Shot, provider: str, req: VideoRequest,
               res: VideoResult, cost: float | None, ledger: Ledger, log) -> list[str]:
    """Review a new take, write its sidecar and ledger row; returns the blocking issues."""
    issues, warnings = review_take(res.path, shot)
    sidecar = {"provider": provider, "model": res.model, "request": asdict(req),
               "cost_usd": cost, "review": issues, "warnings": warnings, "raw": res.raw}
    res.path.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    ledger.record(kind="video", episode=ep.number, shot=shot.id, tool=provider, model=res.model,
                  prompt=res.sent_prompt if res.sent_prompt is not None else req.prompt,
                  refs=res.sent_refs if res.sent_refs is not None else req.ref_images,
                  output=res.path, seconds=res.seconds, cost_usd=cost,
                  request={k: v for k, v in asdict(req).items() if k != "prompt"},
                  extra={"review": issues, "warnings": warnings, **res.raw})
    notes = issues + [f"warn: {w}" for w in warnings]
    log(f"  {shot.id}: {provider} -> {res.path.name}{' (' + '; '.join(notes) + ')' if notes else ''}")
    return issues


def _select(project: Project, shot: Shot, path: Path, reselect: bool) -> None:
    shot.selected_take = path.relative_to(project.root).as_posix()
    shot.trim_start = 0.0 if reselect else shot.trim_start


def collect_open_job(project: Project, ep: Episode, shot: Shot, job: dict, *, resolution: str,
                     ledger: Ledger, reselect: bool, cont: Path | None, log) -> list[Path]:
    """Fetch the shot's already paid job. Never spends: a bad or outdated result is filed
    and left unselected, and the next `gen` starts a new generation."""
    out = next_take_path(project, ep.number, shot)
    prov = video_provider(job.get("provider") or "seedance-fal", project.root)
    try:
        res = prov.collect(out)
    except NotReady as e:
        log(f"  {shot.id}: {e}")
        return []
    except ProviderError as e:
        log(f"  {shot.id}: {e}; run `gen` again for a new generation")
        ledger.record(kind="video-error", episode=ep.number, shot=shot.id, tool=prov.name, model=job["model"],
                      prompt=job["sent_prompt"], refs=job["sent_refs"], output=None,
                      seconds=job["request"]["seconds"], extra={"error": str(e)[:500]})
        return []
    req = VideoRequest(**job["request"])
    issues = _file_take(project, ep, shot, prov.name, req, res, _job_cost(project, job), ledger, log)
    now = _provider_request(project, ep, shot, prov, req.resolution, None, cont)
    now.seconds = prov.caps.fit_duration(now.seconds) or now.seconds
    outdated = any(getattr(now, k) != getattr(req, k)
                   for k in ("prompt", "seconds", "first_frame", "last_frame", "ref_images")) \
        or resolution_lines(req.resolution) < resolution_lines(prov.caps.fit_resolution(resolution) or resolution)
    if outdated:
        log(f"  {shot.id}: {out.name} was made from earlier settings; kept but not selected (`select` to use it)")
    elif not issues and (shot.selected_take is None or reselect):
        _select(project, shot, res.path, reselect)
    return [res.path]


def generate_shot(project: Project, ep: Episode, shot: Shot, *, resolution: str,
                  takes: int, ledger: Ledger, reselect: bool = False, log=print) -> list[Path]:
    """Generate `takes` good takes. With reselect, the first new good take replaces the
    current selection (used by `gen --force`, e.g. final-quality re-renders)."""
    made: list[Path] = []
    tried: set[str] = set()
    cont = continuity_frame(project, ep, shot)
    if shot.continue_from and cont is None and open_job(project, ep.number, shot) is None:
        log(f"  {shot.id}: waiting for {shot.continue_from} to have a selected take (continue_from)")
        return made
    job = open_job(project, ep.number, shot)
    if job is not None:
        return collect_open_job(project, ep, shot, job, resolution=resolution, ledger=ledger,
                                reselect=reselect, cont=cont, log=log)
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
                spent = ledger.total_cost() + committed_cost(project)
                if spent + choice.est_cost > budget_usd:
                    log(f"  {shot.id}: stopped, budget ${budget_usd:.2f} would be exceeded "
                        f"(spent or submitted ${spent:.2f} + this take ${choice.est_cost:.2f})")
                    raise BudgetExceeded(f"budget ${budget_usd:.2f} reached")
            prov = video_provider(choice.provider, project.root)
            req = _provider_request(project, ep, shot, prov, choice.resolution or resolution,
                                    choice.gen_seconds, cont)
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
            issues = _file_take(project, ep, shot, choice.provider, req, res, cost, ledger, log)
            made.append(res.path)
            if not issues:
                good += 1
                if shot.selected_take is None or reselect:
                    _select(project, shot, res.path, reselect)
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
        if shot.selected_take and not force and open_job(project, ep.number, shot) is None:
            continue
        generate_shot(project, ep, shot, resolution=resolution, takes=takes, ledger=ledger,
                      reselect=force, log=log)
        project.save_episode(ep)  # persist selections as we go
