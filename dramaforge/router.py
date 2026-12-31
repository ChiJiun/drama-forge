"""Pick a provider for each shot.

The first entry of the project's `video_providers` is the workflow in use (Flow,
Seedance, ...); the others are on standby until `dramaforge workflow` moves them to the
front. A shot can pin its own `provider`. Nothing switches by itself: if the workflow in
use has no key or can't do the shot, the shot waits.

With `route_strategy: "cheapest"` every listed provider is a candidate and the lowest
estimate wins. A candidate has to:
  * are available (key/SDK present),
  * support the shot kind (t2v / i2v / ref2v / frames2v / extend),
  * can generate at least the shot's length,
  * accept 9:16 and the requested resolution (or the next one up they have),
  * can take the shot's number of reference images (or we truncate with a warning).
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

    @property
    def paid(self) -> bool:
        """Costs money per call (an unknown price counts as paid)."""
        return self.provider is not None and self.est_cost != 0


def _price(project: Project, prov, resolution: str, seconds: float) -> float | None:
    override = project.config.prices.get(f"{prov.name}:{resolution}")
    if override is not None:
        return round(override * seconds, 4)
    return prov.caps.cost(seconds, resolution)


def candidates(project: Project, shot: Shot) -> list[str]:
    if shot.provider:
        return [shot.provider]
    if shot.kind == "still":  # writing: typeset here, never sent to a video model
        return ["textcard"]
    names = list(project.config.video_providers)
    return names if project.config.route_strategy == "cheapest" else names[:1]


def choose(project: Project, episode: int, shot: Shot, resolution: str) -> Choice:
    target_res = shot.resolution or resolution
    req = build_request(project, episode, shot, target_res)
    reasons: list[str] = []
    ranked: list[tuple[int, float, str, float, float | None, str]] = []
    for order, name in enumerate(candidates(project, shot)):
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
        res = c.fit_resolution(target_res)
        if res is None:
            reasons.append(f"{name}: no {target_res}")
            continue
        if res != target_res:
            reasons.append(f"{name}: no {target_res}, using {res}")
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
    _, _, name, fit, cost, res = ranked[0]
    credits = video_provider(name, project.root).caps.credits(fit, res)
    return Choice(shot.id, name, fit, cost, reasons, credits, res)


def plan(project: Project, ep: Episode, resolution: str) -> list[Choice]:
    return [choose(project, ep.number, s, resolution) for s in ep.shots]
