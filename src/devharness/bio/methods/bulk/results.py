"""Full-family fixture results with T00 identities and attached diagnostic preimages."""

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Literal

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.design.realization import Candidate
from devharness.bio.estimands.evidence import Builder, Evidence
from devharness.bio.estimands.family import Adjusted, Probability, adjust
from devharness.bio.methods.pseudobulk.membership import Projection, RecoverySummary
from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import Codec, Record, canonical, digest_key, require

from .diagnostics import Fit


@dataclass(frozen=True, slots=True, repr=False)
class Report:
    """Internal projection only. The host retains the actual inputs and resolution separately."""

    attempt: str
    design: Candidate
    counts: Projection
    rows: tuple[Record, ...]
    adjusted: tuple[Adjusted, ...]
    evidence: Evidence
    qualification: Literal["NOT_EVALUATED"] = field(default="NOT_EVALUATED", init=False)
    clinical_release_allowed: Literal[False] = field(default=False, init=False)


def _denominators(
    wire: Builder,
    data: DesignInputs,
    counts: Projection,
    arms: tuple[str, str],
    recovery: RecoverySummary | None,
    index: int,
) -> str:
    groups = []
    for j, (arm, n) in enumerate(zip(arms, data.denominators, strict=True)):
        keys = [i for i, a in enumerate(data.arms) if a == arm]
        require(len(keys) == n, "DESIGN_MISMATCH")
        groups.append(
            dict(
                group=arm,
                independent_units=n,
                observations=n,
                absent_population=recovery.groups[j].total if recovery else 0,
                missing_measurement=0,
                observed_zero=sum(counts.values[i][index] == 0 for i in keys),
            )
        )
    return wire.add("Denominators", groups=groups)


def _diagnostic(
    wire: Builder,
    attempt: str,
    timestamp: str,
    fit: Fit,
    key: str,
    method: Method,
    data: DesignInputs,
    recovery: RecoverySummary | None,
) -> str:
    details: dict[str, object] = dict(fit.diagnostics)
    if recovery is not None:
        details["recovery"] = recovery.model_dump(mode="json")
    item = wire.artifact(
        "expression-diagnostics",
        canonical(
            dict(
                version="expression.fit/1",
                attempt=attempt,
                design=data.digest(),
                hypothesis=key,
                method=method.value,
                reference=fit.reference,
                actual_test=(
                    fit.reference
                    if fit.status == "estimated" or details.get("stage") in ("Wald F", "Wald z")
                    else "not_run"
                ),
                details=details,
                clinical_release_allowed=False,
            )
        ),
    )
    source = wire.add(
        "SourceRecord",
        source="fixture",
        actor_id=None,
        original=item,
        attribution="observed",
        recorded_at=timestamp,
    )
    evidence = wire.add("Evidence", fact="observed", source=source, artifact=item, verified_by=None)
    reason = (
        None
        if fit.reason is None
        else wire.add(
            "Reason",
            category="scientific",
            explanation=details.get("failure", fit.reason),
            evidence=[item],
        )
    )
    return wire.add(
        "FitDiagnostics",
        dispersion="tagwise" if "dispersion" in details else "none",
        source=evidence if "dispersion" in details else None,
        fallback="none",
        reason=reason,
        fitted_cohorts=int(fit.status == "estimated"),
        warnings=[],
        evidence=wire.add("Diagnostics", evidence=[evidence], warnings=[]),
    )


def _number(value: Fraction | None) -> float | None:
    return None if value is None else float(value)


def report(
    codec: Codec,
    attempt: str,
    timestamp: str,
    candidate: Candidate,
    retained: str,
    counts: Projection,
    method: Method,
    arms: tuple[str, str],
    fits: tuple[Fit, ...],
) -> Report:
    data = candidate.inputs
    wire = Builder(codec)
    digest_key(attempt)
    hypotheses = candidate.family.ordered
    require(len(fits) == len(hypotheses) == len(data.features), "FAMILY_MISMATCH")
    sharp = method is Method.FISHER
    require(sharp == (candidate.family.resolution is not None), "INVALID_PROCEDURE")
    records = {r.digest: r for r in candidate.evidence.records}
    prob = tuple(
        Probability(k, f.status, f.p, f.reason, realization=data.realization)
        for k, f in zip(hypotheses, fits, strict=True)
    )
    adjusted = adjust(codec, retained, candidate.family, prob, inputs=data.encode())
    test = wire.add(
        "TestDefinition",
        method=data.method,
        options=data.parameters,
        test="fisher_sharp_null" if sharp else "wald",
    )
    roster = counts.roster
    recovery = None
    if roster:
        recovery = RecoverySummary(
            roster=roster.digest(),
            groups=(roster.empty_groups(arms[0]), roster.empty_groups(arms[1])),
        )
    rows = []
    for i, (key, fit, a) in enumerate(zip(hypotheses, fits, adjusted, strict=True)):
        hyp = records[key].payload
        require(hyp["feature"] == data.features[i], "FAMILY_MISMATCH")
        diagnostics = _diagnostic(wire, attempt, timestamp, fit, key, method, data, recovery)
        row = wire.add(
            "FeatureResult",
            hypothesis_digest=key,
            feature_id=data.features[i],
            contrast_digest=hyp["contrast"],
            estimator_digest=data.method,
            test_digest=test,
            status=fit.status,
            reason_code=fit.reason,
            biological_unit_count=len(set(data.units)),
            group_denominators=_denominators(wire, data, counts, arms, recovery, i),
            effect_scale="observed paired difference" if sharp else "natural log rate ratio",
            effect=fit.effect,
            standard_error=fit.se,
            lower_bound=None,
            upper_bound=None,
            p_value=_number(fit.p),
            q_bh=_number(a.bh),
            adjusted_p_holm=_number(a.holm),
            convergence_status=fit.convergence,
            diagnostics_digest=diagnostics,
        )
        rows.append(wire.records[row])
    return Report(attempt, candidate, counts, tuple(rows), adjusted, wire.freeze())
