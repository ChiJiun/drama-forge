"""Pick a provider for each shot ("自主擇優").

For each shot the router walks the project's `video_providers` list (or the
shot's pinned `provider`) and keeps the ones that:
  * are available (key/SDK present),
  * support the shot kind (t2v / i2v / ref2v / frames2v / extend),
  * can generate at least the shot's length,
  * accept 9:16 and the requested resolution (or the next one up they have),
  * can take the shot's number of reference images (or we truncate with a warning).
Among those it takes the first in the configured order (`route_strategy: "order"`)
or the cheapest estimate (`route_strategy: "cheapest"`).
`plan` returns the whole decision table so an agent or a human can review it
(and the budget) before any money is spent.
"""
from __future__ import annotations

from dataclasses import dataclass

from .project import Project
from .prompts import build_request
from .providers import video_provider
from .providers.base import ProviderError
from .schema import Episode, Shot


@dataclass
class Choice:
    shot: str
    provider: str | None
    gen_seconds: float | None
    est_cost: float | None
    reasons: list[str]
    est_credits: float | None = None
    resolution: str | None = None  # what will actually be requested from the provider


def _price(project: Project, prov, resolution: str, seconds: float) -> float | None:
    override = project.config.prices.get(f"{prov.name}:{resolution}")
    if override is not None:
        return round(override * seconds, 4)
    return prov.caps.cost(seconds, resolution)


def candidates(project: Project, shot: Shot) -> list[str]:
    if shot.provider:
        return [shot.provider]
    return list(project.config.video_providers)


def choose(project: Project, episode: int, shot: Shot, resolution: str,
           exclude: set[str] | None = None) -> Choice:
    exclude = exclude or set()
    req = build_request(project, episode, shot, resolution)
    reasons: list[str] = []
    ranked: list[tuple[int, float, str, float, float | None, str]] = []
    for order, name in enumerate(candidates(project, shot)):
        if name in exclude:
            continue
        try:
            prov = video_provider(name, project.root)
        except ProviderError as e:
            reasons.append(f"{name}: {e}")
            continue
        c = prov.caps
        if not prov.available():
            reasons.append(f"{name}: not available (missing key or SDK)")
            continue
        if shot.kind not in c.kinds:
            reasons.append(f"{name}: no {shot.kind}")
            continue
        if "9:16" not in c.aspect_ratios:
            reasons.append(f"{name}: no 9:16")
            continue
        res = c.fit_resolution(resolution)
        if res is None:
            reasons.append(f"{name}: no {resolution}")
            continue
        if res != resolution:
            reasons.append(f"{name}: no {resolution}, using {res}")
        fit = c.fit_duration(req.seconds)
        if fit is None:
            reasons.append(f"{name}: max {max(c.durations)}s < {req.seconds}s")
            continue
        if len(req.ref_images) > c.max_ref_images:
            reasons.append(f"{name}: {len(req.ref_images)} refs > {c.max_ref_images} (will truncate)")
        cost = _price(project, prov, res, fit)
        ranked.append((order, cost if cost is not None else 9e9, name, fit, cost, res))
    if not ranked:
        return Choice(shot.id, None, None, None, reasons)
    if project.config.route_strategy == "cheapest":
        ranked.sort(key=lambda r: (r[1], r[0]))
    else:  # "order": first provider in the list that can do the shot
        ranked.sort()
    _, _, name, fit, cost, res = ranked[0]
    credits = video_provider(name, project.root).caps.credits(fit, res)
    return Choice(shot.id, name, fit, cost, reasons, credits, res)


def plan(project: Project, ep: Episode, resolution: str) -> list[Choice]:
    return [choose(project, ep.number, s, resolution) for s in ep.shots]
