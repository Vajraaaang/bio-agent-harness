"""Frozen exploratory comparisons. Only internal numerical evidence leaves this module."""

from dataclasses import dataclass
from typing import Literal

from devharness.bio.estimands.evidence import AuditTrail, Builder, Evidence
from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.custody.v3.codec import Codec, require

from .fit import fit
from .inputs import TOL, Algorithm, Data, Host, Study, current, load
from .lineage import Ancestry, Closure, Trace, ancestry
from .metrics import Assessment, assess
from .protocol import MAX_ERROR, Strategy, register
from .protocol import freeze as freeze


class Candidate(Frozen):
    algorithm: Algorithm
    method: str
    settings: str
    panels: tuple[Assessment, ...]
    error: float | None
    reasons: Keys
    decision: Literal["selected", "rejected", "failed", "abstained", "tied"]


class Report(Frozen):
    version: Literal["representations.result/1"] = "representations.result/1"
    mode: Literal["exploratory_fixture"] = "exploratory_fixture"
    clinical_release_allowed: Literal[False] = False
    independent: Literal[False] = False
    partial_null_invariance: Literal["NOT_ESTABLISHED"] = "NOT_ESTABLISHED"
    qualification: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    freeze: str
    protocol: str
    closure: str
    leaks: Keys
    candidates: tuple[Candidate, ...]
    winner: Algorithm | None
    reason: str


@dataclass(frozen=True, slots=True)
class Comparison:
    report: Report
    evidence: Evidence


def _candidate(
    wire: Builder,
    study: Study,
    strategy: Strategy,
    lineage: Ancestry,
    panels: tuple[Data, Data],
) -> Candidate:
    results = []
    for app in panels:
        training = panels if study.fit == "joint" else (app,)
        train = tuple(r for d in training for r in d.cells if r.unit in d.panel.fit_units)
        holdout = tuple(r for r in app.cells if r.unit not in app.panel.fit_units)
        trace = Trace(wire, study, lineage, strategy, training, app, train, holdout)
        results.append(assess(trace, fit(trace)))
    reasons = {code for r in results for code in r.reasons}
    errors = [r.error for r in results if r.error is not None]
    worst = max(errors) if len(errors) == len(panels) else None
    if worst is not None and worst > MAX_ERROR:
        reasons.add("batch_error")
    failed = {r.failure for r in results if r.failure is not None}
    return Candidate(
        algorithm=strategy.algorithm,
        method=strategy.identity,
        settings=strategy.settings,
        panels=tuple(results),
        error=worst,
        reasons=tuple(sorted(reasons | failed)),
        decision="failed" if failed else "rejected" if reasons else "abstained",
    )


def _decide(
    results: tuple[Candidate, ...],
    leaks: Keys,
) -> tuple[tuple[Candidate, ...], Algorithm | None, str]:
    if leaks:
        return results, None, "EXPOSURE_UNSAFE"
    if any(r.decision == "failed" for r in results):
        return results, None, "incomplete_comparison"
    scores = {r.algorithm: r.error for r in results if not r.reasons and r.error is not None}
    if not scores:
        return results, None, "no_eligible_candidate"
    best = min(scores.values())
    first = [a for a, x in scores.items() if x - best <= TOL]
    winner = first[0] if len(first) == 1 else None
    final = []
    for r in results:
        if r.algorithm in first:
            final.append(r.model_copy(update=dict(decision="selected" if winner else "tied")))
        elif r.algorithm in scores:
            final.append(r.model_copy(update=dict(decision="rejected", reasons=("larger_error",))))
        else:
            final.append(r)
    return tuple(final), winner, "minimum_error" if winner else "tie"


def compare(codec: Codec, host: Host, retained: str) -> Comparison:
    """Replay the host freeze and consume both current designs before scoring any candidate."""
    audit = AuditTrail(retained)
    with audit.checking("exact roster, options, budget and current public fixture"):
        wire = Builder(codec)
        study = Study.read(host.current())
        frozen = register(wire, study, host)
        require(frozen.digest == retained, "INPUT_MISMATCH")
    with audit.checking("T07 populations, T06 raw cell ancestry and full training closure"):
        panels = load(codec, host, study)
        lineage = ancestry(study, panels)
        current(host, study)
    with audit.checking("bounded fits, alternative history and final current scope"):
        candidates = tuple(_candidate(wire, study, s, lineage, panels) for s in frozen.strategies)
        decisions, winner, reason = _decide(candidates, lineage.leaks)
        stages = frozenset(k for k, r in wire.records.items() if r.name == "TrainingLineage")
        closure = lineage.selection.extend(Closure(derivatives=stages)).record(wire)
        report = Report(
            freeze=retained,
            protocol=frozen.protocol,
            closure=closure,
            leaks=lineage.leaks,
            candidates=decisions,
            winner=winner,
            reason=reason,
        )
        raw = report.encode()
        require(len(raw) <= frozen.output_limit, "RESOURCE_LIMIT")
        wire.artifact(report.version, raw)
        current(host, study)
    return Comparison(report, wire.freeze())
