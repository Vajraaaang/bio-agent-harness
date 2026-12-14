from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest

from devharness.bio.estimands.design.blind import compile_blind, complete_family
from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import MeasurementProof, Receipt
from devharness.bio.estimands.design.realization import Candidate
from devharness.bio.estimands.evidence import AuditTrail, DesignRefusal
from devharness.bio.estimands.family import Probability, adjust
from devharness.bio.estimands.question import Selector
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import experiment
from .test_blind import plan, setup_blind


def test_filtered_estimate_cannot_reduce_q(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, cells=True)
    original = compile_design(CODEC, host, req.encode())
    controls = host.snapshot.controls.model_copy(update=dict(included_features=("a",)))
    host.snapshot = replace(host.snapshot, controls=controls)
    req = req.model_copy(update=dict(source=host.snapshot.digest()))
    c = compile_design(CODEC, host, req.encode())
    assert c.family.key == original.family.key and c.digest != original.digest
    a, b = c.family.ordered
    first = Probability(a, "estimated", Fraction(1, 100), realization=c.inputs.realization)
    second = Probability(b, "filtered", None, "FILTERED", realization=c.inputs.realization)
    checked = adjust(CODEC, c.digest, c.family, (second, first), inputs=c.inputs.encode())
    assert checked[0].bh == checked[0].holm == Fraction(1, 50)
    assert checked[1].bh is checked[1].holm is checked[1].row.p is None
    for bad in (
        replace(second, status="estimated", p=Fraction(1, 100), reason=None),
        replace(second, status="failed", reason="SINGULAR"),
        replace(second, status="unavailable", reason="MISSING_POPULATION"),
        replace(second, realization=original.inputs.realization),
    ):
        with pytest.raises(Refusal):
            adjust(CODEC, c.digest, c.family, (first, bad), inputs=c.inputs.encode())
    both = tuple(
        replace(first, hypothesis=k, realization=original.inputs.realization)
        for k in c.family.ordered
    )
    assert adjust(CODEC, original.digest, c.family, both, inputs=original.inputs.encode())[
        0
    ].bh == Fraction(1, 100)
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        adjust(CODEC, c.digest, c.family, both, inputs=c.inputs.encode())
    for invalid in (original.inputs, c.inputs.model_copy(update=dict(included=("a", "b")))):
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            adjust(CODEC, c.digest, c.family, both, inputs=invalid.encode())
    with pytest.raises(Refusal, match="INVALID_RESULT"):
        adjust(
            CODEC,
            original.digest,
            c.family,
            (both[0], replace(second, realization=original.inputs.realization)),
            inputs=original.inputs.encode(),
        )


def populations(result: Candidate, expected: str) -> None:
    records = {r.digest: r for r in result.evidence.records}
    hypotheses = [records[k].payload for k in result.family.ordered]
    assert {h["population"] for h in hypotheses} == {expected}
    assert {
        row["population"]
        for r in records.values()
        if r.name == "Membership"
        for row in r.payload["rows"]
    } == {expected}
    dimensions = records[result.family.definition.payload["multiplier_dimensions"]]
    assert records[dimensions.payload["axes"][2]].payload["keys"] == [expected]


def test_verified_population_is_separate_from_study_scope(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, cells=True)
    other = req.question.model_copy(update=dict(population="beta"))
    selected = compile_design(CODEC, host, req.model_copy(update=dict(question=other)).encode())
    populations(selected, "alpha")
    assert selected.inputs.aim != compile_design(CODEC, host, req.encode()).inputs.aim
    other = other.model_copy(
        update=dict(selector=Selector(mode="all_cells", population=None, annotation=None))
    )
    host.snapshot = replace(
        host.snapshot, controls=host.snapshot.controls.model_copy(update=dict(annotation=None))
    )
    pooled = compile_design(
        CODEC,
        host,
        req.model_copy(update=dict(question=other, source=host.snapshot.digest())).encode(),
    )
    populations(pooled, "all_cells")
    assert selected.family.key != pooled.family.key


def test_blind_derived_substitutions() -> None:
    source, req, *_ = setup_blind()
    pre = compile_blind(CODEC, source, req.encode())
    foreign = "f" * 64
    for altered in (
        replace(pre, objective=replace(pre.objective, estimand=foreign)),
        replace(pre, objective=replace(pre.objective, null=foreign)),
        replace(pre, objective=replace(pre.objective, assumptions=foreign)),
        replace(pre, template=replace(pre.template, contrast=foreign)),
        replace(pre, template=replace(pre.template, weights=foreign)),
        replace(pre, parameters=foreign),
        replace(pre, law=foreign),
        replace(pre, commitment=foreign),
        replace(pre, object_commitment=foreign),
        replace(pre, family=replace(pre.family, ordered=pre.family.ordered[::-1])),
        replace(pre, evidence=replace(pre.evidence, objects=pre.evidence.objects[:-1])),
        replace(pre, evidence=replace(pre.evidence, records=pre.evidence.records[:-1])),
    ):
        with pytest.raises(DesignRefusal):
            complete_family(CODEC, altered, plan(altered).raw)
        assert altered.digest != pre.digest
    assert source.reads == 0


def test_counterfeit_record_and_current_t06_history(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, cells=True)
    snapshot = host.snapshot
    original = snapshot.admission
    assert host.resolve(req.source) == snapshot
    assert (
        compile_design(CODEC, host, req.encode()).inputs.proof
        == next(host.host.api.history())[1].proof
    )
    proof = MeasurementProof.read(original.proof).model_copy(
        update=dict(signed_sources=("f" * 64,))
    )
    receipt = Receipt.read(original.receipt).model_copy(update=dict(proof=proof.digest()))
    forged = replace(original, proof=proof.encode(), receipt=receipt.encode())
    for altered in (
        forged,
        replace(original, authority="f" * 64),
        replace(original, revision=2),
        replace(original, receipt=receipt.encode()),
        replace(original, proof=proof.encode()),
    ):
        host.snapshot = replace(snapshot, admission=altered)
        changed = req.model_copy(update=dict(source=host.snapshot.digest()))
        assert host.resolve(changed.source) is None
        with pytest.raises(DesignRefusal):
            compile_design(CODEC, host, changed.encode())
    with pytest.raises(DesignRefusal, match="COUNT_ANCESTRY"):
        forged.read(CODEC, AuditTrail(req.digest()))
    host.snapshot = snapshot
    assert host.resolve(req.source) == snapshot
    host.host.active = False
    assert host.resolve(req.source) is None


@pytest.mark.parametrize("prior", [1, 2, 3, 4])
def test_old_proof_with_matching_receipt_cannot_compile(tmp_path: Path, prior: int) -> None:
    from hashlib import sha256

    from ..t03.fixtures import END

    live, req = experiment(tmp_path, technical="sum")
    admission = live.snapshot.admission
    proof = admission.proof.replace(b"measurement.proof/4", f"measurement.proof/{prior}".encode())
    proof = proof.replace(b'"logical_dtype":"uint64",', b"")
    assert b"logical_dtype" not in proof
    old = replace(
        admission,
        proof=proof,
        receipt=Receipt.read(admission.receipt)
        .model_copy(update=dict(proof=sha256(proof).hexdigest(), length=len(proof)))
        .encode(),
    )
    with pytest.raises(DesignRefusal, match="INVALID_SCHEMA" if prior < 4 else "COUNT_ANCESTRY"):
        old.read(CODEC, AuditTrail(req.digest()))
    api = live.host.api
    current = api.admit(admission.manifest, END)
    assert current.version == "measurement.proof/4" and current.refusal is None
    revision, receipt = next(api.history(admission.revision))
    fresh = replace(admission, revision=revision, proof=current.encode(), receipt=receipt.encode())
    live.snapshot = replace(live.snapshot, admission=fresh)
    updated = req.model_copy(update=dict(source=live.snapshot.digest()))
    assert updated.source != req.source
    assert compile_design(CODEC, live, updated.encode()).inputs.proof == current.digest()
