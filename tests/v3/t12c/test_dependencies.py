"""Outcome identities become known after preflight. Recheck cross-study influence before use."""

from pathlib import Path

import pytest

from devharness.bio.methods.cohorts.adapter import synthesize
from devharness.bio.methods.cohorts.alignment import prepare
from devharness.custody.v3.codec import Refusal

from .fixtures import digest, panel
from .tables import batch


@pytest.mark.parametrize("producer", [0, 1])
@pytest.mark.parametrize("reference", ["publication", "diagnostic", "failed_diagnostic"])
def test_outcome_feeds_another_study(tmp_path: Path, producer: int, reference: str) -> None:
    axes = (("a", "b"),) * 2 if reference == "failed_diagnostic" else (("a",),) * 2
    host = panel(tmp_path, axes)
    studies = list(host.plan.studies)
    source = studies[producer].study
    key = digest(
        (
            "publication-"
            if reference == "publication"
            else "b-"
            if reference == "failed_diagnostic"
            else "a-"
        )
        + source
    )
    dependent = studies[1 - producer]
    studies[1 - producer] = dependent.model_copy(update=dict(influence=(*dependent.influence, key)))
    host.register(studies=tuple(studies))
    pre = prepare(host.trust, host)
    values = (
        (((1.0, 1.0), "SINGULAR"), ((2.0, 1.0), "SINGULAR"))
        if reference == "failed_diagnostic"
        else (((1.0, 1.0),), ((2.0, 1.0),))
    )
    tables = batch(host, pre, values)
    with pytest.raises(Refusal, match="UNIT_OVERLAP"):
        synthesize(host.trust, host, pre.freeze.digest(), tables.encode())


@pytest.mark.parametrize("ref", ["publication", "diagnostic", "measurement"])
def test_shared_or_crossed_result_identity(tmp_path: Path, ref: str) -> None:
    host = panel(tmp_path, (("a",),) * 2)
    pre = prepare(host.trust, host)
    tables = batch(host, pre, (((1.0, 1.0),), ((2.0, 1.0),)))
    a, b = tables.tables
    source = {
        "publication": a.publication,
        "diagnostic": a.rows[0].diagnostics,
        "measurement": pre.checked[0].candidate.inputs.response,
    }[ref]
    row = b.rows[0].model_copy(update=dict(diagnostics=source))
    altered = tables.model_copy(update=dict(tables=(a, b.model_copy(update=dict(rows=(row,))))))
    host.results[tables.freeze] = altered.digest()
    with pytest.raises(Refusal, match="UNIT_OVERLAP"):
        synthesize(host.trust, host, tables.freeze, altered.encode())


def test_shared_non_outcome_references_are_compatible(tmp_path: Path) -> None:
    host = panel(tmp_path, (("a",),) * 2)
    pre = prepare(host.trust, host)
    first, second = pre.freeze.studies
    assert (first.environment, first.method, first.estimand, first.contrast, first.family) == (
        second.environment,
        second.method,
        second.estimand,
        second.contrast,
        second.family,
    )
    tables = batch(host, pre, (((1.0, 1.0),), ((2.0, 1.0),)))
    result = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    assert result.meta[0].fit.k == 2 and result.meta[0].fit.estimate
    assert result.meta[0].fit.estimate.effect == 1.5
