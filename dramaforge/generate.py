"""Per-shot generation with takes, fallback and automatic first-pass review."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .ledger import Ledger
from .media import MediaError, summary
from .project import Project
from .prompts import build_request
from .providers import video_provider
from .providers.base import NotReady, ProviderError
from .router import choose
from .schema import Episode, Shot


def existing_takes(project: Project, ep: int, shot: Shot) -> list[Path]:
    d = project.takes_dir(ep, shot.id)
    return sorted(p for p in d.iterdir() if p.suffix in {".mp4", ".mov", ".webm"})


def next_take_path(project: Project, ep: int, shot: Shot) -> Path:
    d = project.takes_dir(ep, shot.id)
    n = len([p for p in d.glob("t*.json")]) + 1
    return d / f"t{n:02d}.mp4"


def review_take(path: Path, shot: Shot) -> list[str]:
    """Machine checks a take must pass before it can be auto-selected.

    Picture quality (faces, hands, continuity) still needs a human or a vision
    model; these only catch takes that cannot work in the edit at all.
    """
    try:
        info = summary(path)
    except MediaError as e:
        return [f"unreadable: {e}"]
    issues = []
    if "width" not in info:
        return ["no video stream"]
    if info["duration"] + 0.05 < shot.duration + shot.trim_start:
        issues.append(f"too short: {info['duration']:.2f}s < {shot.duration + shot.trim_start:.2f}s")
    ratio = info["width"] / info["height"]
    if abs(ratio - 9 / 16) > 0.02:
        issues.append(f"not 9:16 ({info['width']}x{info['height']})")
    return issues


def generate_shot(project: Project, ep: Episode, shot: Shot, *, resolution: str,
                  takes: int, ledger: Ledger, log=print) -> list[Path]:
    made: list[Path] = []
    tried: set[str] = set()
    for _ in range(takes):
        while True:
            choice = choose(project, ep.number, shot, resolution, exclude=tried)
            if choice.provider is None:
                log(f"  {shot.id}: no provider can do this shot -> {'; '.join(choice.reasons)}")
                return made
            prov = video_provider(choice.provider, project.root)
            req = build_request(project, ep.number, shot, resolution)
            req.seconds = choice.gen_seconds or req.seconds
            req.ref_images = req.ref_images[: prov.caps.max_ref_images]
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
            cost = res.cost_usd if res.cost_usd is not None else choice.est_cost
            issues = review_take(res.path, shot)
            sidecar = {"provider": choice.provider, "model": res.model, "request": asdict(req),
                       "cost_usd": cost, "review": issues, "raw": res.raw}
            res.path.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n",
                                                     encoding="utf-8")
            ledger.record(kind="video", episode=ep.number, shot=shot.id, tool=choice.provider,
                          model=res.model, prompt=req.prompt, refs=req.ref_images, output=res.path,
                          seconds=res.seconds, cost_usd=cost,
                          request={k: v for k, v in asdict(req).items() if k != "prompt"},
                          extra={"review": issues, **res.raw})
            log(f"  {shot.id}: {choice.provider} -> {res.path.name}"
                f"{' (' + '; '.join(issues) + ')' if issues else ''}")
            made.append(res.path)
            if shot.selected_take is None and not issues:
                shot.selected_take = str(res.path.relative_to(project.root))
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
        generate_shot(project, ep, shot, resolution=resolution, takes=takes, ledger=ledger, log=log)
        project.save_episode(ep)  # persist selections as we go
