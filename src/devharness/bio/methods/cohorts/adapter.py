"""Exploratory public-fixture synthesis. No worker, publication or claim authority."""

from hashlib import sha256
from typing import Literal

from devharness.bio.estimands.evidence import AuditTrail
from devharness.bio.estimands.family import Family
from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.bio.replication.correspondence import (
    Components,
    Correspondence,
    External,
    correction,
    correspondence,
    external_diagnostic,
)
from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.codec import MAX_RECORD, digest_key, require

from .alignment import Freeze, Host, Prepared, current, prepare
from .pool import Fallback, Fit, Model, pool
from .tables import Batch, components


class Fold(Frozen):
    omitted: str
    fit: Fit | None
    sign_changed: bool | None
    reason: str | None


class Feature(Frozen):
    feature: str
    family: str
    hypothesis: str
    components: Components
    included: Keys
    missing: Keys
    fit: Fit
    bh: float | None
    holm: float | None
    folds: tuple[Fold, ...]


class Report(Frozen):
    version: Literal["cohorts.report/1"] = "cohorts.report/1"
    source: Literal["software_fixture"] = "software_fixture"
    scale: Literal["ln_rate_ratio"] = "ln_rate_ratio"
    qualification: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    clinical_release_allowed: Literal[False] = False
    replication_allowed: Literal[False] = False
    freeze: Freeze
    batch: str
    publications: Keys
    overlap: str
    estimator: Model
    fallback: Fallback
    meta: tuple[Feature, ...]
    correspondence: Correspondence
    pair: tuple[str, str] | None
    external: tuple[External, ...]


def fit_row(prepared: Prepared, row: Components, omit: str | None = None) -> Fit:
    values = tuple(
        (c.effect, c.se)
        for c in row
        if c.study != omit and c.effect is not None and c.se is not None
    )
    return pool(
        values, prepared.mapping.estimator, prepared.mapping.fallback, prepared.freeze.direction
    )


def sign(y: float) -> int:
    return int(y > 0) - int(y < 0)


def sensitivity(prepared: Prepared, row: Components, full: Fit) -> tuple[Fold, ...]:
    folds = []
    for component in row:
        study = component.study
        if component.status != "estimated":
            folds.append(
                Fold(omitted=study, fit=None, sign_changed=None, reason="NOT_CONTRIBUTING")
            )
            continue
        fit = fit_row(prepared, row, study)
        change = None
        if fit.estimate and full.estimate:
            change = sign(fit.estimate.effect) != sign(full.estimate.effect)
        folds.append(Fold(omitted=study, fit=fit, sign_changed=change, reason=fit.reason))
    return tuple(folds)


def adjusted_fits(
    family: Family, fits: tuple[Fit, ...], *, fallback: bool
) -> tuple[list[float | None], list[float | None]]:
    # A sensitivity fit never occupies a primary hypothesis. Keep m in both families.
    return correction(
        family,
        [f.estimate.p if f.estimate and (f.fallback != "none") == fallback else None for f in fits],
    )


def meta_analysis(prepared: Prepared, rows: tuple[Components, ...]) -> tuple[Feature, ...]:
    fits = tuple(fit_row(prepared, row) for row in rows)
    primary = adjusted_fits(prepared.family, fits, fallback=False)
    secondary = prepared.sensitivity
    alternate = adjusted_fits(secondary, fits, fallback=True) if secondary else None
    features = []
    for i, (feature, row, fit) in enumerate(zip(prepared.freeze.features, rows, fits, strict=True)):
        family = prepared.family
        bh, holm = primary
        if fit.fallback != "none":
            assert secondary and alternate
            family = secondary
            bh, holm = alternate
        features.append(
            Feature(
                feature=feature,
                family=family.key,
                hypothesis=family.ordered[i],
                components=row,
                included=tuple(c.study for c in row if c.status == "estimated"),
                missing=tuple(c.study for c in row if c.status != "estimated"),
                fit=fit,
                bh=bh[i],
                holm=holm[i],
                folds=sensitivity(prepared, row, fit),
            )
        )
    return tuple(features)


def synthesize(trust: Trust, host: Host, retained: str, raw: bytes) -> Report:
    """Reconstruct the independent freeze and verify the complete result before use."""
    prepared = prepare(trust, host)
    require(type(raw) is bytes and len(raw) <= MAX_RECORD, "RESOURCE_LIMIT")
    digest = sha256(raw).hexdigest()
    audit = AuditTrail(digest)
    with audit.checking("prior freeze, complete independently observed batch and source designs"):
        require(
            digest_key(retained) == prepared.freeze.digest() and host.result(retained) == digest,
            "INPUT_MISMATCH",
        )
        batch = Batch.read(raw)
        rows = components(trust.codec, prepared, batch)
    with audit.checking("all frozen features, diagnostics and sensitivity folds"):
        mapping = prepared.mapping
        report = Report(
            freeze=prepared.freeze,
            batch=digest,
            publications=tuple(t.publication for t in batch.tables),
            overlap=mapping.overlap,
            estimator=mapping.estimator,
            fallback=mapping.fallback,
            meta=meta_analysis(prepared, rows),
            correspondence=correspondence(rows),
            pair=mapping.pair,
            external=external_diagnostic(
                mapping.features, rows, mapping.pair, prepared.external_family
            ),
        )
        report.encode()
    with audit.checking("current independent batch, cohort mappings, T07 and T06 sources"):
        require(host.result(retained) == digest, "STALE_REVISION")
        current(trust, host, prepared)
    return report
