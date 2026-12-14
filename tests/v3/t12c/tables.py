"""Generate complete software tables from independently chosen study effects."""

from statistics import NormalDist

from devharness.bio.methods.cohorts.alignment import Prepared
from devharness.bio.methods.cohorts.tables import Batch, Row, Table
from devharness.bio.replication.correspondence import Status

from .fixtures import Panel, digest

type Values = tuple[tuple[float, float] | str, ...]


def batch(host: Panel, pre: Prepared, values: tuple[Values, ...]) -> Batch:
    tables = []
    for study, results in zip(pre.checked, values, strict=True):
        data = study.candidate.inputs
        q = study.request.question
        rows = []
        for gene, outcome in zip(data.features, results, strict=True):
            trace = digest(f"{gene}-{study.basis.study}")
            if isinstance(outcome, str):
                status: Status = (
                    "filtered"
                    if outcome == "FILTERED"
                    else "failed"
                    if outcome == "SINGULAR"
                    else "unavailable"
                )
                rows.append(
                    Row(
                        feature=gene,
                        status=status,
                        reason=outcome,
                        effect=None,
                        se=None,
                        p=None,
                        diagnostics=trace,
                    )
                )
                continue
            y, se = outcome
            z = y / se
            match q.direction:
                case "positive":
                    p = NormalDist().cdf(-z)
                case "negative":
                    p = NormalDist().cdf(z)
                case _:
                    p = 2 * NormalDist().cdf(-abs(z))
            rows.append(
                Row(
                    feature=gene,
                    status="estimated",
                    reason=None,
                    effect=y,
                    se=se,
                    p=p,
                    diagnostics=trace,
                )
            )
        tables.append(
            Table(
                study=study.basis.study,
                design=study.basis.design,
                realization=data.realization,
                contrast=study.basis.contrast,
                numerator=q.numerator,
                denominator=q.denominator,
                scale="ln_rate_ratio",
                publication=digest("publication-" + study.basis.study),
                n=study.basis.n,
                denominators=data.denominators,
                rows=tuple(rows),
            )
        )
    result = Batch(version="cohorts.results/1", freeze=pre.freeze.digest(), tables=tuple(tables))
    host.results[result.freeze] = result.digest()
    return result
