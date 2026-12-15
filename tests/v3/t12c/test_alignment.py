"""Public adapter preflight. Neither fixture attestation nor fit success grants use."""

from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.methods.cohorts.alignment import prepare
from devharness.custody.v3.codec import Refusal

from .fixtures import panel


def test_prepare_and_revoke(tmp_path: Path) -> None:
    host = panel(tmp_path, (("a", "b"), ("b", "c")))
    prepared = prepare(host.trust, host)
    frozen = prepared.freeze
    assert frozen.features == ("a", "b", "c")
    assert frozen.signed_mapping and frozen.options
    assert [b.design for b in frozen.studies] == list(host.designs)
    assert prepared.family.key == frozen.family
    assert prepared.family.definition.payload["hypothesis_count"] == 3
    assert len({s.estimand for s in frozen.studies}) == 1
    assert all(s.tissue == "liver" and s.sign == 1 and s.n == 6 for s in frozen.studies)
    assert host.results_read == 0
    assert prepare(host.trust, host).freeze.encode() == frozen.encode()
    host.active = False
    with pytest.raises(Refusal, match="REVOKED"):
        prepare(host.trust, host)


@pytest.mark.parametrize("field", ["donor", "related"])
def test_cross_study_alias_refused(tmp_path: Path, field: str) -> None:
    host = panel(tmp_path)
    a, b = host.plan.studies
    alias = b.aliases[0].model_copy(update={field: getattr(a.aliases[2], field)})
    host.register(studies=(a, b.model_copy(update=dict(aliases=(alias, *b.aliases[1:])))))
    with pytest.raises(Refusal, match="UNIT_OVERLAP"):
        prepare(host.trust, host)
    assert host.results_read == 0


@pytest.mark.parametrize(
    "change", ["reverse", "time", "population", "exposure", "build", "namespace", "unit"]
)
def test_coherent_but_incompatible_design(tmp_path: Path, change: str) -> None:
    host = panel(tmp_path, change=change)
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        prepare(host.trust, host)
    assert host.results_read == 0


def test_curated_closure_before_outcomes(tmp_path: Path) -> None:
    host = panel(tmp_path)
    original = host.plan
    a, b = original.studies
    for wrong in (
        dict(selection="after_inspection"),
        dict(independence="unknown"),
        dict(features=("a",)),
        dict(studies=(a, a)),
        dict(pair=(a.study, a.study)),
        dict(studies=(a, b.model_copy(update=dict(role="discovery")))),
        dict(studies=(a, b.model_copy(update=dict(sign=-1)))),
        dict(studies=(a, b.model_copy(update=dict(influence=a.influence)))),
        dict(studies=(a, b.model_copy(update=dict(aliases=b.aliases[1:])))),
        dict(studies=(a, b.model_copy(update=dict(tissue="blood")))),
        dict(studies=(a, b.model_copy(update=dict(tissue="unknown")))),
    ):
        host.plan = original
        host.register(**wrong)
        with pytest.raises(Refusal):
            prepare(host.trust, host)
    assert host.results_read == 0


def test_revoked_or_changed_design_and_forged_map(tmp_path: Path) -> None:
    host = panel(tmp_path)
    original = host.signed
    assert original
    host.signed = replace(
        original, body=host.plan.model_copy(update=dict(estimator="random")).encode()
    )
    with pytest.raises(Refusal, match="INVALID_SIGNATURE"):
        prepare(host.trust, host)
    host.signed = original
    first, second = host.designs
    original_design = host.designs[second]
    host.designs[second] = replace(original_design, consumed=host.designs[first].consumed)
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        prepare(host.trust, host)
    host.designs[second] = original_design
    live = next(iter(host.sources.values()))
    live.host.active = False
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        prepare(host.trust, host)
    assert host.results_read == 0


def test_distinct_and_prebound_hypotheses(tmp_path: Path) -> None:
    host = panel(tmp_path, direction="positive")
    a = prepare(host.trust, host).freeze
    assert a.external_family and a.family != a.external_family
    host.register(estimator="random")
    b = prepare(host.trust, host).freeze
    assert a.family != b.family
    host.register(pair=None)
    assert prepare(host.trust, host).freeze.external_family is None


def test_alias_cannot_relabel_another_local_unit(tmp_path: Path) -> None:
    host = panel(tmp_path)
    a, b = host.plan.studies
    alias = a.aliases[0].model_copy(update=dict(donor=a.aliases[1].unit))
    host.register(studies=(a.model_copy(update=dict(aliases=(alias, *a.aliases[1:]))), b))
    with pytest.raises(Refusal, match="UNIT_OVERLAP"):
        prepare(host.trust, host)


@pytest.mark.parametrize("change", ["donors", "blocks", "root"])
def test_shared_admitted_identity_even_with_disjoint_aliases(tmp_path: Path, change: str) -> None:
    host = panel(tmp_path, change=change)
    with pytest.raises(Refusal, match="SCOPE_FENCED"):
        prepare(host.trust, host)
    assert host.results_read == 0


def test_shared_derived_artifact_cannot_hide_in_influence(tmp_path: Path) -> None:
    host = panel(tmp_path)
    a, b = host.plan.studies
    live = next(iter(host.sources.values()))
    derived = live.snapshot.admission.root()
    host.register(studies=(a, b.model_copy(update=dict(influence=(derived,)))))
    with pytest.raises(Refusal, match="UNIT_OVERLAP"):
        prepare(host.trust, host)
