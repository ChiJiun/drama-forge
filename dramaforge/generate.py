"""Per-shot generation with takes and automatic first-pass review.

Work that already exists always comes first, whichever workflow is in use now: a paid
Seedance job is collected and a downloaded Flow clip is filed before anything new is made.
When the workflow in use fails or has no key the shot stops; nothing switches by itself."""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from dataclasses import asdict, fields
from pathlib import Path

from .ledger import Ledger, sha256_file
from .media import MediaError, analyze, extract_frame, letterbox, require_ffmpeg, summary
from .project import Project
from .prompts import build_request
from .providers import video_provider
from .providers.base import AccountError, ChargedError, NotReady, ProviderError, SubmitUnclear, VideoRequest, \
    VideoResult, resolution_lines, sent_path
from .providers.fal_seedance import MAX_COLLECTS, job_blocked, job_path, read_job, write_job
from .providers.flow_handoff import HANDOFF, VIDEO_EXT
from .router import Choice, choose
from .schema import Episode, Shot


class BudgetExceeded(ProviderError):
    pass


def existing_takes(project: Project, ep: int, shot: Shot) -> list[Path]:
    d = project.takes_dir(ep, shot.id)
    return sorted(p for p in d.iterdir() if p.suffix in {".mp4", ".mov", ".webm"})


def _card_file(project: Project, ep: int, shot: Shot, take: str) -> Path:
    return project.p("handoff", f"ep{ep:02d}_{shot.id}_{take}.json")


def _has_video(out: Path) -> bool:
    return any(out.with_suffix(e).exists() for e in VIDEO_EXT)


def _card_takes(project: Project, ep: int, shot: Shot) -> list[str]:
    """Take names (t01, ...) that have a Flow card, done or not."""
    prefix = f"ep{ep:02d}_{shot.id}_"
    names = (f.stem.removeprefix(prefix) for f in project.p("handoff").glob(prefix + "t*.json"))
    return sorted(t for t in names if re.fullmatch(r"t\d+", t))


def next_take_path(project: Project, ep: int, shot: Shot, provider: str = "") -> Path:
    """Flow goes on with its open card. Otherwise a number that no take, sidecar, paid job or
    Flow card of this shot uses, so the two workflows never claim the same take."""
    d = project.takes_dir(ep, shot.id)
    cards = _card_takes(project, ep, shot)
    if provider in HANDOFF:
        for t in cards:
            if not _has_video(d / f"{t}.mp4") and not job_path(d / f"{t}.mp4").exists():
                return d / f"{t}.mp4"
    used = [int(m[1]) for p in d.iterdir() if (m := re.match(r"\.?t(\d+)", p.name))] + [int(t[1:]) for t in cards]
    n = max([len(list(d.glob("t*.json"))), *used]) + 1
    return d / f"t{n:02d}.mp4"


def good_takes(project: Project, ep: int, shot: Shot) -> int:
    """Takes that passed the review, or that the user picked anyway."""
    good = {Path(shot.selected_take).stem.split("_")[0]} if shot.selected_take else set()
    for f in project.takes_dir(ep, shot.id).glob("t*.json"):
        if re.fullmatch(r"t\d+", f.stem) and not json.loads(f.read_text(encoding="utf-8")).get("review"):
            good.add(f.stem)
    return len(good)


@contextmanager
def _only_one_gen(project: Project):
    """Two `gen` runs on one project could buy the same shot twice and overwrite each
    other's picks. The OS drops the lock when the process ends, however it ends."""
    with open(project.p("log", "gen.lock"), "a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise ProviderError("another `gen` is running on this project; wait for it to finish") from e
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def review_take(path: Path, shot: Shot) -> tuple[list[str], list[str]]:
    """Machine review of a take -> (blocking issues, warnings).

    Blocking: unreadable, too short, not 9:16, black frames or a hard cut inside the
    part of the clip the edit will use. Warning: frozen picture (the model stalled),
    cuts/black outside the used part. Faces, hands and continuity still need a human
    or vision model (`dramaforge review`, short-drama-review skill).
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
    if not shot.continue_from or shot.kind == "still":  # writing has no frame to go on from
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


def sent_notes(project: Project, ep: int, shot: Shot) -> list[Path]:
    """Paid requests of this shot that a broken off `gen` left without a ledger row."""
    return sorted(project.takes_dir(ep, shot.id).glob(".t*.sent"))


def book_sent(project: Project, ep: int, shot: Shot, ledger: Ledger, log) -> bool:
    """Put them in the ledger as charged. Never spends. Returns whether there was one."""
    notes = sent_notes(project, ep, shot)
    for f in notes:
        note, out = read_job(f), f.with_name(f.name[1:].removesuffix(".sent") + ".mp4")
        what = f"interaction {note['interaction_id']}" if note.get("interaction_id") else "no answer yet"
        error = (f"`gen` was stopped while waiting for this paid request ({what}); it may have been charged, "
                 "check the usage page")
        ledger.record(kind="video-error", episode=ep, shot=shot.id, tool=note.get("provider", "?"),
                      model=note.get("model", "?"), prompt=note.get("prompt", ""), refs=note.get("refs", []),
                      output=out, seconds=(note.get("request") or {}).get("seconds"),
                      cost_usd=_job_cost(project, note), extra={"error": error, "charged": True})
        f.unlink()
        log(f"  {shot.id}: {error}. " + (f"Its clip is here: look at {out.name} and `select` it"
                                         if out.exists() else "Run `gen` again for a new generation"))
    return bool(notes)


def flow_clips(project: Project, ep: int, shot: Shot) -> list[Path]:
    """Take paths of this shot's Flow clips that are not filed yet: downloaded to the inbox,
    or moved out of it by a `gen` that broke off before writing the sidecar."""
    prefix, inbox, found = f"ep{ep:02d}_{shot.id}_", project.p("handoff", "inbox"), set()
    for f in inbox.glob(prefix + "t*"):
        take = f.stem.removeprefix(prefix)
        out = project.takes_dir(ep, shot.id) / f"{take}.mp4"
        if re.fullmatch(r"t\d+", take) and not _has_video(out) \
                and any((inbox / f"{f.stem}{e}").exists() for e in VIDEO_EXT):
            found.add(out)
    for take in _card_takes(project, ep, shot):
        out = project.takes_dir(ep, shot.id) / f"{take}.mp4"
        if _has_video(out) and not out.with_suffix(".json").exists() and not job_path(out).exists():
            found.add(out)
    return sorted(found)


def committed_cost(project: Project) -> float:
    """Money in submitted jobs that the ledger doesn't know about yet."""
    logged = {(r.get("extra") or {}).get("request_id") for r in Ledger(project.root).entries()} - {None}
    jobs = [read_job(f) for f in project.p("takes").rglob(".*.fal-job")]
    sent = [read_job(f) for f in project.p("takes").rglob(".*.sent")]
    return sum(_job_cost(project, j) or 0.0 for j in [j for j in jobs if j.get("request_id") not in logged] + sent)


def _job_cost(project: Project, job: dict) -> float | None:
    req = job.get("request") or {}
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


class _Live:
    """Keeps `ep` in step with its file while `gen` runs (a paid clip can take minutes): picks,
    trims and edits saved by someone else meanwhile win over what was loaded at the start."""

    def __init__(self, project: Project, ep: Episode, reload: bool = False):
        self.project, self.ep = project, ep
        self.known = None if reload else self._read()
        self.sync()

    def _read(self) -> dict:
        for left in (2, 1, 0):
            try:
                now = self.project.load_episode(self.ep.number)
                break
            except (OSError, ValueError, KeyError, TypeError) as e:  # half edited: neither spend nor overwrite it
                if not left:
                    raise ProviderError(f"can't read ep{self.ep.number:02d}'s shot list, fix it and run `gen` again: {e}") from e
                time.sleep(0.2)  # another program may be in the middle of saving it
        twice = sorted({s.id for s in now.shots if sum(x.id == s.id for x in now.shots) > 1})
        if twice:  # takes and edits are kept by shot id, so going on would drop one of them
            raise ProviderError(f"ep{self.ep.number:02d} has more than one shot called {', '.join(twice)}; "
                                "rename one and run `gen` again")
        return {"head": {f.name: getattr(now, f.name) for f in fields(now) if f.name != "shots"},
                "shots": {s.id: asdict(s) for s in now.shots}, "objects": now.shots}

    def sync(self) -> None:
        now, old = self._read(), self.known or {"head": {}, "shots": {}}
        for k, v in now["head"].items():
            if k not in old["head"] or v != old["head"][k]:
                setattr(self.ep, k, v)
        mine = {s.id: s for s in self.ep.shots}
        for s in now["objects"]:
            if now["shots"][s.id] != old["shots"].get(s.id):
                if s.id in mine:
                    for f in fields(s):  # same object: callers hold on to it
                        setattr(mine[s.id], f.name, getattr(s, f.name))
                else:
                    mine[s.id] = s
        if list(now["shots"]) != list(old["shots"]):
            self.ep.shots = [mine[i] for i in now["shots"]]
        self.known = now

    def save(self) -> None:
        self.project.save_episode(self.ep)
        self.known = self._read()

    def settings_changed(self) -> bool:
        return self.project.read_settings(self.project.root) != self.project.settings


def _stale(project: Project, ep: Episode, shot: Shot, req: VideoRequest) -> bool:
    """The shot was taken out of the episode, or the shot it goes on from has another pick now."""
    if not any(s is shot for s in ep.shots):
        return True
    cont = _continuity_path(project, ep, shot)
    return bool(shot.continue_from) and shot.kind != "still" and (cont is None or cont[0].name != re.split(r"[\\/]", req.first_frame or "")[-1])


def _content(shot: Shot) -> dict:
    return {k: v for k, v in asdict(shot).items() if k not in {"selected_take", "trim_start"}}


def _file_take(project: Project, live: _Live, shot: Shot, provider: str, req: VideoRequest, res: VideoResult,
               cost: float | None, ledger: Ledger, log, *, over: str | None = None, outdated: bool = False) -> bool:
    """Review a new take, write its sidecar and ledger row, select it if it is good.

    What it cost is written down first, whatever happens next. The shot list is read again after
    the review, right before it is saved: the review takes long enough for someone to pick a take.
    Only at the end is the paid job closed, so an error anywhere in here means "do this again",
    never "buy it again". Safe to repeat. Returns whether the take passed the review.
    `over`: the pick this take may replace; one made in the meantime stays."""
    ep = live.ep
    was = _content(shot)
    only_copy = provider != "flow" and not job_path(res.path).exists()  # nothing to collect it again from
    broken = None
    try:
        issues, warnings = review_take(res.path, shot)
    except (MediaError, OSError) as e:
        if not only_copy:
            raise
        broken, issues, warnings = e, [f"could not be reviewed: {e}"[:300]], []
    if issues and issues[0].startswith("unreadable") and _download_again(res.path):
        raise NotReady(f"{res.path.name} arrived damaged; run `gen` again to download it again (no second charge)")
    rid, path = res.raw.get("request_id"), res.path.relative_to(project.root).as_posix()
    known = [r for r in ledger.entries() if r.get("kind") == "video" and r.get("output") == path]
    if rid is not None:
        known = [r for r in ledger.entries() if (r.get("extra") or {}).get("request_id") == rid]
    elif known:
        digest = sha256_file(res.path)
        known = [r for r in known if r.get("sha256") == digest]
    if not known:
        ledger.record(kind="video", episode=ep.number, shot=shot.id, tool=provider, model=res.model,
                      prompt=res.sent_prompt if res.sent_prompt is not None else req.prompt,
                      refs=res.sent_refs if res.sent_refs is not None else req.ref_images,
                      output=res.path, seconds=res.seconds, cost_usd=cost,
                      request={k: v for k, v in asdict(req).items() if k != "prompt"},
                      extra={"review": issues, "warnings": warnings, **res.raw})
    sent_path(res.path).unlink(missing_ok=True)
    notes = issues + [f"warn: {w}" for w in warnings]
    log(f"  {shot.id}: {provider} -> {res.path.name}{' (' + '; '.join(notes) + ')' if notes else ''}")
    sidecar = {"provider": provider, "model": res.model, "request": asdict(req),
               "cost_usd": cost, "review": issues, "warnings": warnings, "raw": res.raw}

    def write_sidecar() -> None:
        res.path.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n",
                                                 encoding="utf-8")

    if broken:  # a fault on this machine: don't buy a second one because of it
        write_sidecar()
        raise broken
    try:
        live.sync()
    except ProviderError:
        if only_copy:
            write_sidecar()
            log(f"  {shot.id}: {res.path.name} is kept; `select` it once the shot list is fixed")
        raise
    if _content(shot) != was or _stale(project, ep, shot, req):
        outdated = True
    replace = shot.selected_take is not None and shot.selected_take in (over, req.replaces)
    if outdated:
        log(f"  {shot.id}: {res.path.name} was made from earlier settings; kept but not selected (`select` to use it)")
    elif not issues and shot.selected_take != path and (shot.selected_take is None or replace):
        if replace:
            shot.trim_start = 0.0
        shot.selected_take = path
        live.save()
    write_sidecar()
    job_path(res.path).unlink(missing_ok=True)
    return not issues


def _download_again(out: Path) -> bool:
    """Reopen a finished paid job whose file is damaged, a limited number of times."""
    f = job_path(out)
    job = read_job(f) if f.exists() else {}
    if not job.get("saved") or job.get("damaged", 0) + 1 >= MAX_COLLECTS:
        return False
    write_job(f, {**job, "saved": False, "damaged": job.get("damaged", 0) + 1})
    out.unlink()
    return True


def file_flow_clips(project: Project, live: _Live, shot: Shot, *, resolution: str, ledger: Ledger,
                    reselect: bool, log) -> tuple[bool, int]:
    """File every downloaded Flow clip of the shot, by card name, whichever workflow is in
    use. Generates nothing. Returns (anything there, good takes the cards asked for)."""
    ep, over = live.ep, shot.selected_take if reselect else None
    clips = flow_clips(project, ep.number, shot)
    asked = 1
    for out in clips:
        card_file = _card_file(project, ep.number, shot, out.stem)
        card = json.loads(card_file.read_text(encoding="utf-8")) if card_file.exists() else {}
        flow = video_provider(card.get("provider", "flow"), project.root)  # the tool the card was for
        cont = _continuity_path(project, ep, shot)
        target_res = shot.resolution or resolution
        req = _provider_request(project, ep, shot, flow, flow.caps.fit_resolution(target_res) or "720p", None,
                                cont and cont[0])
        req.seconds = flow.caps.fit_duration(req.seconds) or req.seconds
        req.replaces, req.takes = card.get("replaces"), card.get("takes", 1)
        asked = max(asked, req.takes)
        try:
            res = flow.generate(req, out) if not _has_video(out) else flow.filed(req, out)
        except NotReady as e:
            log(f"  {shot.id}: {e}")
            continue
        _file_take(project, live, shot, flow.name, req, res, 0.0, ledger, log, over=over)
    return bool(clips), asked


def collect_open_job(project: Project, live: _Live, shot: Shot, out: Path, job: dict, *, resolution: str,
                     ledger: Ledger, reselect: bool, log) -> list[Path]:
    """Fetch the shot's already paid job. Never spends: a bad or outdated result is filed
    and left unselected, and the next `gen` starts a new generation."""
    require_ffmpeg()
    ep, over = live.ep, shot.selected_take if reselect else None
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
    live.sync()
    req = VideoRequest(**job["request"])
    cont = _continuity_path(project, ep, shot)
    now = _provider_request(project, ep, shot, prov, req.resolution, None, cont and cont[0])
    now.seconds = prov.caps.fit_duration(now.seconds) or now.seconds
    # file names, not paths: the project folder may have moved to another machine since
    target_res = shot.resolution or resolution
    outdated = _essence(now) != _essence(req) or \
        resolution_lines(req.resolution) < resolution_lines(prov.caps.fit_resolution(target_res) or target_res)
    try:
        _file_take(project, live, shot, prov.name, req, res, _job_cost(project, job), ledger, log,
                   over=over, outdated=outdated)
    except NotReady as e:
        log(f"  {shot.id}: {e}")
        return []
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


def generate_shot(project: Project, live: _Live, shot: Shot, *, resolution: str,
                  takes: int, ledger: Ledger, reselect: bool = False, log=print) -> list[Path]:
    """Generate `takes` good takes. With reselect, the first new good take replaces the
    current selection (used by `gen --force`, e.g. final-quality re-renders)."""
    made: list[Path] = []
    ep = live.ep
    if book_sent(project, ep.number, shot, ledger, log):  # a person decides whether to pay again
        return made
    filed, asked = file_flow_clips(project, live, shot, resolution=resolution, ledger=ledger, reselect=reselect, log=log)
    choice = choose(project, ep.number, shot, resolution)
    if filed:  # filing never spends money; Flow goes on only while more takes were asked for
        takes = max(takes, asked)
        missing = takes - good_takes(project, ep.number, shot)
        if choice.provider not in HANDOFF or reselect or missing <= 0:
            return made
    else:
        missing = takes
    job = open_job(project, ep.number, shot)
    if job is not None:
        made = collect_open_job(project, live, shot, *job, resolution=resolution, ledger=ledger,
                                reselect=reselect, log=log)
        # a free workflow (Flow) may go on only if the paid clip can't be had and the shot needs one
        job = open_job(project, ep.number, shot)
        if job is None or not job_blocked(*job) or choice.provider is None or choice.paid \
                or (shot.selected_take and not reselect):
            return made
    if choice.provider is None:
        log(f"  {shot.id}: stopped, the workflow in use can't do this shot -> {'; '.join(choice.reasons)}")
        return made
    cont = continuity_frame(project, ep, shot)
    if shot.continue_from and shot.kind != "still" and cont is None:
        log(f"  {shot.id}: waiting for {shot.continue_from} to have a selected take (continue_from)")
        return made
    if choice.paid:
        require_ffmpeg()  # a clip we can't review is money wasted
    budget = missing + max(0, project.config.auto_retry)
    good, picked = 0, False
    while good < missing and budget > 0:
        budget -= 1
        _check_budget(project, shot, choice, ledger, log)
        prov = video_provider(choice.provider, project.root)
        req = _provider_request(project, ep, shot, prov, choice.resolution or shot.resolution or resolution, choice.gen_seconds, cont)
        req.replaces, req.takes = shot.selected_take if reselect else None, takes
        out = next_take_path(project, ep.number, shot, choice.provider)
        try:
            res = prov.generate(req, out)
        except SubmitUnclear:
            raise  # stops the whole run: one job to look into, not one per shot
        except NotReady as e:
            log(f"  {shot.id}: {e}")
            return made
        except (ProviderError, MediaError, OSError) as e:
            log(f"  {shot.id}: stopped, {choice.provider} failed ({e})")
            charged = isinstance(e, ChargedError)
            account = charged or isinstance(e, AccountError)  # the other shots would fail too
            ledger.record(kind="video-error", episode=ep.number, shot=shot.id,
                          tool=choice.provider, model=getattr(prov, "model", "?"),
                          prompt=req.prompt, refs=req.ref_images, output=None,
                          seconds=req.seconds, cost_usd=choice.est_cost if charged else None,
                          extra={"error": str(e)[:500], "account": account, "charged": charged})
            sent_path(out).unlink(missing_ok=True)
            if account:
                raise
            return made
        if f"{choice.provider}:{req.resolution}" in project.config.prices:
            cost = choice.est_cost  # the project's own price table wins
        else:
            cost = res.cost_usd if res.cost_usd is not None else choice.est_cost
        was, before = _content(shot), shot.selected_take
        try:
            ok = _file_take(project, live, shot, choice.provider, req, res, cost, ledger, log)
        except NotReady as e:
            log(f"  {shot.id}: {e}")
            return made
        made.append(res.path)
        live.sync()  # the review took a while too
        if _content(shot) != was or live.settings_changed() or _stale(project, ep, shot, req):
            return made  # the shot or the settings are not what this run started with
        ours = res.path.relative_to(project.root).as_posix() if ok else None
        picked = picked or shot.selected_take not in (None, before, ours)
        if ok or picked:  # the user's own pick stands in for a failed take: no retry
            good += 1
            reselect = False
        elif budget > 0:
            log(f"  {shot.id}: failed review, regenerating ({budget} tries left)")
    return made


def generate_episode(project: Project, ep: Episode, *, resolution: str, takes: int,
                     only: list[str] | None = None, force: bool = False, reload: bool = False, log=print) -> bool:
    """`reload`: `ep` was loaded before we had the lock, so take everything from its file again.
    Returns False if project.json or bible.json changed: `project` is out of date and nothing more may be made with it."""
    ledger = Ledger(project.root)
    with _only_one_gen(project):
        live = _Live(project, ep, reload)
        left = [s.id for s in ep.shots if not only or s.id in only]
        started = len(left)

        def rest() -> None:
            if force and 0 < len(left) < started:  # the same command would pay for the finished ones again
                log(f"  not made again yet: {', '.join(left)}; to go on, use the same command with "
                    f"`-e {ep.number} --shots {','.join(left)}`")
        while left:
            live.sync()
            if live.settings_changed():
                break
            shot = next((s for s in ep.shots if s.id == left[0]), None)
            if shot is None:
                left.pop(0)
                continue
            if shot.selected_take and not force and open_job(project, ep.number, shot) is None \
                    and not flow_clips(project, ep.number, shot) and not sent_notes(project, ep.number, shot):
                left.pop(0)
                continue
            try:
                generate_shot(project, live, shot, resolution=resolution, takes=takes, ledger=ledger,
                              reselect=force, log=log)
            except ProviderError:
                rest()
                raise
            left.pop(0)
        else:
            if not live.settings_changed():  # it may have changed during the last shot
                return True
        log("  project.json or bible.json was changed while running: stopped here, run `gen` again to go on")
        rest()
        return False
