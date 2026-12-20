"""Descriptive donor summaries on the documented expression scale, never on integrated counts."""

from math import dist, fsum
from statistics import fmean
from typing import Literal

from devharness.bio.measurement_v3.model import Frozen, Keys

from .fit import Point, Vector
from .inputs import TOL
from .lineage import Trace


class DonorSummary(Frozen):
    unit: str
    observations: int
    program_mean: float
    network_association: float | None
    candidate_interaction: float | None
    missing: Keys


class Programs(Frozen):
    scope: Literal["descriptive_association_only"] = "descriptive_association_only"
    universe: Keys
    reference: str
    members: Keys
    regulator: str
    curated_targets: Keys
    motif_hits: Keys
    motif_hit_frequency_ratio: float
    ligand: str
    receptor: str
    sender: str
    recipient: str
    donors: tuple[DonorSummary, ...]


def _correlation(x: Vector, y: Vector) -> float | None:
    a, b = fmean(x), fmean(y)
    sx, sy = dist(x, (a,) * len(x)), dist(y, (b,) * len(y))
    if min(sx, sy) <= TOL:
        return None
    rho = fsum((i - a) * (j - b) for i, j in zip(x, y, strict=True)) / (sx * sy)
    return max(-1.0, min(1.0, rho))


def _summarize(trace: Trace, rows: tuple[Point, ...]) -> DonorSummary:
    p = trace.study.program
    axis = trace.application.design.features
    missing = []
    if p.regulator in p.targets:
        association = None
        missing.append("regulator_target_overlap")
    else:
        x = tuple(r.normalized[axis.index(p.regulator)] for r in rows)
        y = tuple(fmean(r.normalized[axis.index(k)] for k in p.targets) for r in rows)
        association = _correlation(x, y)
        if association is None:
            missing.append("constant_profile")
    score = fmean(r.normalized[axis.index(k)] for r in rows for k in p.members)
    states = trace.study.states
    sender = [r.normalized[axis.index(p.ligand)] for r in rows if r.predicted == states[0]]
    receiver = [r.normalized[axis.index(p.receptor)] for r in rows if r.predicted == states[-1]]
    interaction = fmean(sender) * fmean(receiver) if sender and receiver else None
    if interaction is None:
        missing.append("unresolved_sender_or_recipient")
    return DonorSummary(
        unit=rows[0].unit,
        observations=len(rows),
        program_mean=score,
        network_association=association,
        candidate_interaction=interaction,
        missing=tuple(missing),
    )


def describe(trace: Trace, points: tuple[Point, ...]) -> Programs:
    p = trace.study.program
    universe = trace.application.design.included
    trace.stage("program", "annotate", p.model_dump(mode="json"))
    return Programs(
        universe=universe,
        reference=p.reference,
        members=p.members,
        regulator=p.regulator,
        curated_targets=p.targets,
        motif_hits=p.motif_hits,
        motif_hit_frequency_ratio=(
            len(set(p.members) & set(p.motif_hits))
            * len(universe)
            / (len(p.members) * len(p.motif_hits))
        ),
        ligand=p.ligand,
        receptor=p.receptor,
        sender=trace.study.states[0],
        recipient=trace.study.states[-1],
        donors=tuple(
            _summarize(trace, tuple(r for r in points if r.unit == unit))
            for unit in sorted({r.unit for r in points})
        ),
    )
