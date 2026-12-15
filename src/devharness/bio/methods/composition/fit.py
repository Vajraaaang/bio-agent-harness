"""Replay the composition freeze and emit unqualified exploratory estimates only."""

from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from devharness.bio.estimands.design.realization import compare
from devharness.bio.estimands.evidence import AuditTrail, Evidence
from devharness.bio.estimands.family import Adjusted, Probability, adjust
from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.custody.v3.codec import Codec

from .design import SCALE, Prepared, prepare
from .estimate import Estimate, Indices, estimate, indices
from .model import DonorRow, Group, Host, Values


class Report(Frozen):
    version: Literal["composition.report/1"] = "composition.report/1"
    clinical_release_allowed: Literal[False] = False
    qualification: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    within_state_expression: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    mode: Literal["exploratory"] = "exploratory"
    design: str
    realization: str
    family: str
    family_size: int
    populations: Keys
    denominator: str
    biological_unit_count: int
    numerator: str
    reference: str
    scale: str
    test: Literal["paired_t", "welch_t"]
    groups: tuple[Group, Group]
    rows: tuple[DonorRow, ...]
    results: Keys
    statistics: Values
    df: Values


@dataclass(frozen=True, slots=True)
class Result:
    report: Report
    evidence: Evidence


def summary(rows: tuple[DonorRow, ...], group: Indices, fits: tuple[Estimate, ...]) -> Group:
    columns = zip(*(rows[i].counts for i in group), strict=True)
    return Group(
        arm=rows[group[0]].arm,
        units=len(group),
        fitted_units=tuple(len(group) if f.status == "estimated" else 0 for f in fits),
        retained_cells=sum(rows[i].denominator for i in group),
        totals=tuple(
            None if None in col else sum(v for v in col if v is not None) for col in columns
        ),
    )


def denominators(prepared: Prepared, groups: tuple[Indices, Indices], column: int) -> str:
    counts = []
    for arm, group in zip(prepared.arms, groups, strict=True):
        reasons = [prepared.rows[i].reasons[column] for i in group]
        counts.append(
            dict(
                group=arm,
                independent_units=len(group),
                observations=len(group),
                absent_population=reasons.count("MISSING_POPULATION"),
                missing_measurement=reasons.count("MISSING_MEASUREMENT"),
                observed_zero=sum(prepared.rows[i].counts[column] == 0 for i in group),
            )
        )
    return prepared.wire.add("Denominators", groups=counts)


def diagnostics(prepared: Prepared, fit: Estimate) -> str:
    wire = prepared.wire
    p = prepared.reference.protocol
    reason = None
    if fit.reason:
        reason = wire.add("Reason", category="scientific", explanation=fit.reason, evidence=[])
    return wire.add(
        "FitDiagnostics",
        dispersion="none",
        source=None,
        fallback="none",
        reason=reason,
        fitted_cohorts=int(fit.status == "estimated"),
        warnings=[],
        evidence=wire.add(
            "Diagnostics", evidence=sorted({p.sampling_evidence, p.retention_evidence}), warnings=[]
        ),
    )


def feature(
    prepared: Prepared,
    groups: tuple[Indices, Indices],
    i: int,
    fit: Estimate,
    adjusted: Adjusted,
    test: str,
) -> str:
    design = prepared.candidate.inputs
    status = {"estimated": "converged", "failed": "failed", "unavailable": "not_run"}[fit.status]
    return prepared.wire.add(
        "FeatureResult",
        hypothesis_digest=adjusted.row.hypothesis,
        feature_id=design.features[i],
        contrast_digest=prepared.contrast,
        estimator_digest=design.method,
        test_digest=test,
        status=fit.status,
        reason_code=fit.reason,
        group_denominators=denominators(prepared, groups, i),
        biological_unit_count=len(set(design.units)),
        effect_scale=SCALE,
        effect=fit.effect,
        standard_error=fit.se,
        lower_bound=None,
        upper_bound=None,
        p_value=fit.p,
        q_bh=None if adjusted.bh is None else float(adjusted.bh),
        adjusted_p_holm=None if adjusted.holm is None else float(adjusted.holm),
        convergence_status="singular" if fit.reason == "SINGULAR" else status,
        diagnostics_digest=diagnostics(prepared, fit),
    )


def fit_composition(codec: Codec, host: Host, raw: bytes, retained: str, actual: bytes) -> Result:
    """Require independently retained design identity and exact canonical estimator inputs."""
    prepared = prepare(codec, host, raw)
    candidate = prepared.candidate
    audit = AuditTrail(candidate.inputs.request)
    d = compare(candidate, retained, actual, audit)
    p = prepared.reference.protocol
    with audit.checking("realized coefficient basis, full family and finite result records"):
        groups = indices(d, prepared.arms, p.paired)
        fits = tuple(estimate(prepared.rows, i, groups, p.paired) for i in range(len(d.features)))
        probs = tuple(
            Probability(
                k,
                f.status,
                None if f.p is None else Fraction(f.p),
                f.reason,
                realization=d.realization,
            )
            for k, f in zip(candidate.family.ordered, fits, strict=True)
        )
        adjusted = adjust(codec, retained, candidate.family, probs, inputs=actual)
        test = prepared.wire.add(
            "TestDefinition", method=d.method, options=d.parameters, test="wald"
        )
        keys = tuple(
            feature(prepared, groups, i, f, a, test)
            for i, (f, a) in enumerate(zip(fits, adjusted, strict=True))
        )
        report = Report(
            design=retained,
            realization=d.realization,
            family=d.family,
            family_size=len(keys),
            populations=d.features,
            denominator=p.denominator,
            biological_unit_count=len(set(d.units)),
            numerator=prepared.arms[1],
            reference=prepared.arms[0],
            scale=SCALE,
            test="paired_t" if p.paired else "welch_t",
            groups=(
                summary(prepared.rows, groups[0], fits),
                summary(prepared.rows, groups[1], fits),
            ),
            rows=prepared.rows,
            results=keys,
            statistics=tuple(f.statistic for f in fits),
            df=tuple(f.df for f in fits),
        )
        report.encode()
    with audit.checking("current host and measurement authority after computation"):
        prepared.current(host)
    return Result(report, prepared.wire.freeze())
