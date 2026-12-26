"""Per-shot generation with takes and automatic first-pass review.

Work that already exists always comes first, whichever workflow is in use now: a paid
Seedance job is collected and a downloaded Flow clip is filed before anything new is made.
When the workflow in use fails or has no key the shot stops; nothing switches by itself."""
from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from .ledger import Ledger
from .media import MediaError, analyze, extract_frame, letterbox, require_ffmpeg, summary
from .project import Project
from .prompts import build_request
from .providers import video_provider
from .providers.base import AccountError, NotReady, ProviderError, VideoRequest, VideoResult, resolution_lines
from .providers.fal_seedance import job_path, read_job
from .providers.flow_handoff import VIDEO_EXT
from .router import Choice, choose
from .schema import Episode, Shot


class BudgetExceeded(ProviderError):
    pass


def existing_takes(project: Project, ep: int, shot: Shot) -> list[Path]:
    d = project.takes_dir(ep, shot.id)
    return sorted(p for p in d.iterdir() if p.suffix in {".mp4", ".mov", ".webm"})


def next_take_path(project: Project, ep: int, shot: Shot) -> Path:
    """A number no take, sidecar or open paid job of this shot uses."""
    d = project.takes_dir(ep, shot.id)
    used = [int(m[1]) for p in d.iterdir() if (m := re.match(r"\.?t(\d+)", p.name))]
    n = max([len(list(d.glob("t*.json"))), *used]) + 1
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


def _continuity_path(project: Project, ep: Episode, shot: Shot) -> tuple[Path, Shot] | None:
    if not shot.continue_from:
        return None
    prev = next((s for s in ep.shots if s.id == shot.continue_from), None)
    if prev is None or not prev.selected_take:
        return None
    return project.p("refs", "frames", f"ep{ep.number:02d}_{prev.id}_{Path(prev.selected_take).stem}_out.png"), prev


def continuity_frame(project: Project, ep: Episode, shot: Shot) -> Path | None:
    """Last used frame of `continue_from`'s selected take, saved under refs/frames/."""
    found = _continuity_path(project, ep, shot)
    if found is None:
        return None
    dst, prev = found
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        extract_frame(project.resolve(prev.selected_take),
                      prev.trim_start + prev.duration - 1 / project.config.spec.fps, dst)
    return dst


def open_job(project: Project, ep: int, shot: Shot) -> tuple[Path, dict] | None:
    """(take path, job) of the paid job submitted for this shot and not fully recorded yet."""
    for f in sorted(project.takes_dir(ep, shot.id).glob(".t*.fal-job")):
        return f.with_name(f.name[1:].removesuffix(".fal-job") + ".mp4"), read_job(f)
    return None


def flow_clip(project: Project, ep: int, shot: Shot) -> Path | None:
    """Take path for a Flow clip of this shot that sits in the inbox, not filed yet."""
    prefix = f"ep{ep:02d}_{shot.id}_"
    for f in sorted(project.p("handoff", "inbox").glob(prefix + "t*")):
        take = f.stem.removeprefix(prefix)
        if f.suffix in VIDEO_EXT and re.fullmatch(r"t\d+", take):
            out = project.takes_dir(ep, shot.id) / f"{take}.mp4"
            if not any(out.with_suffix(e).exists() for e in VIDEO_EXT):
                return out
    return None


def committed_cost(project: Project) -> float:
    """Money in submitted jobs that the ledger doesn't know about yet."""
    logged = {(r.get("extra") or {}).get("request_id") for r in Ledger(project.root).entries()} - {None}
    jobs = [read_job(f) for f in project.p("takes").rglob(".*.fal-job")]
    return sum(_job_cost(project, j) or 0.0 for j in jobs if j.get("request_id") not in logged)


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


def _file_take(project: Project, ep: Episode, shot: Shot, provider: str, req: VideoRequest, res: VideoResult,
               cost: float | None, ledger: Ledger, log, *, reselect: bool, outdated: bool = False) -> bool:
    """Review a new take, write its sidecar and ledger row, select it if it is good.

    Only then is its paid job closed, so an error anywhere in here means "do this again",
    never "buy it again". Safe to repeat. Returns whether the take passed the review."""
    issues, warnings = review_take(res.path, shot)
    sidecar = {"provider": provider, "model": res.model, "request": asdict(req),
               "cost_usd": cost, "review": issues, "warnings": warnings, "raw": res.raw}
    res.path.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    rid = res.raw.get("request_id")
    if rid is None or all((r.get("extra") or {}).get("request_id") != rid for r in ledger.entries()):
        ledger.record(kind="video", episode=ep.number, shot=shot.id, tool=provider, model=res.model,
                      prompt=res.sent_prompt if res.sent_prompt is not None else req.prompt,
                      refs=res.sent_refs if res.sent_refs is not None else req.ref_images,
                      output=res.path, seconds=res.seconds, cost_usd=cost,
                      request={k: v for k, v in asdict(req).items() if k != "prompt"},
                      extra={"review": issues, "warnings": warnings, **res.raw})
    notes = issues + [f"warn: {w}" for w in warnings]
    log(f"  {shot.id}: {provider} -> {res.path.name}{' (' + '; '.join(notes) + ')' if notes else ''}")
    path = res.path.relative_to(project.root).as_posix()
    replace = reselect or (req.replaces is not None and shot.selected_take == req.replaces)
    if outdated:
        log(f"  {shot.id}: {res.path.name} was made from earlier settings; kept but not selected (`select` to use it)")
    elif not issues and shot.selected_take != path and (shot.selected_take is None or replace):
        if replace:
            shot.trim_start = 0.0
        shot.selected_take = path
        project.save_episode(ep)
    job_path(res.path).unlink(missing_ok=True)
    return not issues


def collect_open_job(project: Project, ep: Episode, shot: Shot, out: Path, job: dict, *, resolution: str,
                     ledger: Ledger, reselect: bool, log) -> list[Path]:
    """Fetch the shot's already paid job. Never spends: a bad or outdated result is filed
    and left unselected, and the next `gen` starts a new generation."""
    require_ffmpeg()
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
    cont = _continuity_path(project, ep, shot)
    now = _provider_request(project, ep, shot, prov, req.resolution, None, cont and cont[0])
    now.seconds = prov.caps.fit_duration(now.seconds) or now.seconds
    # file names, not paths: the project folder may have moved to another machine since
    outdated = _essence(now) != _essence(req) or \
        resolution_lines(req.resolution) < resolution_lines(prov.caps.fit_resolution(resolution) or resolution)
    _file_take(project, ep, shot, prov.name, req, res, _job_cost(project, job), ledger, log,
               reselect=reselect, outdated=outdated)
    return [res.path]


def _essence(req: VideoRequest) -> tuple:
    def name(p):
        return re.split(r"[\\/]", p)[-1] if p else None
    return req.prompt, req.seconds, name(req.first_frame), name(req.last_frame), [name(r) for r in req.ref_images]


def _check_budget(project: Project, shot: Shot, choice: Choice, ledger: Ledger, log) -> None:
    budget_usd = project.config.budget_usd
    if budget_usd is None:
        return
    if choice.est_cost is None:
        raise BudgetExceeded(f"budget_usd is set but {choice.provider} has no price at {choice.resolution}; "
                             f"add \"{choice.provider}:{choice.resolution}\" (US$/s) to project.json prices")
    spent = ledger.total_cost() + committed_cost(project)
    if choice.est_cost and spent + choice.est_cost > budget_usd:
        log(f"  {shot.id}: stopped, budget ${budget_usd:.2f} would be exceeded "
            f"(spent or submitted ${spent:.2f} + this take ${choice.est_cost:.2f})")
        raise BudgetExceeded(f"budget ${budget_usd:.2f} reached")


def generate_shot(project: Project, ep: Episode, shot: Shot, *, resolution: str,
                  takes: int, ledger: Ledger, reselect: bool = False, log=print) -> list[Path]:
    """Generate `takes` good takes. With reselect, the first new good take replaces the
    current selection (used by `gen --force`, e.g. final-quality re-renders)."""
    made: list[Path] = []
    choice = choose(project, ep.number, shot, resolution)
    job = open_job(project, ep.number, shot)
    if job is not None:
        made = collect_open_job(project, ep, shot, *job, resolution=resolution, ledger=ledger,
                                reselect=reselect, log=log)
        # still open: only a free workflow (Flow) may go on, and only if the shot needs it
        if open_job(project, ep.number, shot) is None or choice.provider is None or choice.paid \
                or (shot.selected_take and not reselect):
            return made
    clip = flow_clip(project, ep.number, shot) if choice.provider != "flow" else None
    if clip is not None:
        flow = video_provider("flow", project.root)
        cont = _continuity_path(project, ep, shot)
        req = _provider_request(project, ep, shot, flow, flow.caps.fit_resolution(resolution) or "720p", None,
                                cont and cont[0])
        req.seconds = flow.caps.fit_duration(req.seconds) or req.seconds
        try:
            res = flow.generate(req, clip)
        except NotReady as e:
            log(f"  {shot.id}: {e}")
            return made
        _file_take(project, ep, shot, "flow", req, res, 0.0, ledger, log, reselect=reselect)
        return [res.path]
    if choice.provider is None:
        log(f"  {shot.id}: stopped, the workflow in use can't do this shot -> {'; '.join(choice.reasons)}")
        return made
    cont = continuity_frame(project, ep, shot)
    if shot.continue_from and cont is None:
        log(f"  {shot.id}: waiting for {shot.continue_from} to have a selected take (continue_from)")
        return made
    if choice.paid:
        require_ffmpeg()  # a clip we can't review is money wasted
    budget = takes + max(0, project.config.auto_retry)
    good = 0
    while good < takes and budget > 0:
        budget -= 1
        _check_budget(project, shot, choice, ledger, log)
        prov = video_provider(choice.provider, project.root)
        req = _provider_request(project, ep, shot, prov, choice.resolution or resolution, choice.gen_seconds, cont)
        req.replaces = shot.selected_take if reselect else None
        out = next_take_path(project, ep.number, shot)
        try:
            res = prov.generate(req, out)
        except NotReady as e:
            log(f"  {shot.id}: {e}")
            return made
        except (ProviderError, MediaError, OSError) as e:
            log(f"  {shot.id}: stopped, {choice.provider} failed ({e})")
            account = isinstance(e, AccountError)
            ledger.record(kind="video-error", episode=ep.number, shot=shot.id,
                          tool=choice.provider, model=getattr(prov, "model", "?"),
                          prompt=req.prompt, refs=req.ref_images, output=None,
                          seconds=req.seconds, extra={"error": str(e)[:500], "account": account})
            if account:
                raise
            return made
        if f"{choice.provider}:{req.resolution}" in project.config.prices:
            cost = choice.est_cost  # the project's own price table wins
        else:
            cost = res.cost_usd if res.cost_usd is not None else choice.est_cost
        ok = _file_take(project, ep, shot, choice.provider, req, res, cost, ledger, log, reselect=reselect)
        made.append(res.path)
        if ok:
            good += 1
            reselect = False
        elif budget > 0:
            log(f"  {shot.id}: failed review, regenerating ({budget} tries left)")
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
