from dataclasses import replace

import pytest

from devharness.bio.estimands.design.blind import compile_blind
from devharness.bio.selection.proposition import Proposition, check_proposition
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.ledger import genesis
from devharness.runtime.investigations.template import build

from ..custody.fixtures import CODEC
from ..t03.fixtures import make
from .fixtures import IMAGE, SCOPE, enrollment


def test_frozen_links() -> None:
    program, fixtures = enrollment()
    item = fixtures[0]
    prefix = genesis(CODEC).exposure
    registration = program.enrollment(CODEC, prefix)
    before = compile_blind(CODEC, item, item.request.encode())
    program.selected(CODEC, (), (5, 1), set(), before)
    with pytest.raises(Refusal, match="SLOT_SCOPE"):
        program.selected(CODEC, (), (1, 5), set(), before)
    frozen = build(CODEC, SCOPE, IMAGE, before, registration, prefix, "8" * 64)
    assert frozen.family.payload["plan_digest"] == frozen.plan.digest
    assert frozen.plan.payload["testing_family"] == before.family.key
    assert len(frozen.steps) == 3
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        build(CODEC, SCOPE, replace(IMAGE, lock=b"other"), before, registration, prefix, "8" * 64)


def test_a05_immutable_proposition_at_both_boundaries() -> None:
    program, fixtures = enrollment()
    item = fixtures[0]
    prefix = genesis(CODEC).exposure
    pre = compile_blind(CODEC, item, item.request.encode())
    frozen = build(CODEC, SCOPE, IMAGE, pre, program.enrollment(CODEC, prefix), prefix, "8" * 64)
    records = {r.digest: r for r in pre.evidence.records}
    statement = make(
        "SupportedStatement",
        claim_type="fisher_sharp_null",
        hypothesis=pre.family.ordered[0],
        observed_direction="unspecified",
        sharp_null_rejected=True,
    )
    claim = make(
        "Claim",
        aim_digest=pre.objective.aim,
        estimand_digest=pre.objective.estimand,
        hypothesis_digest=pre.family.ordered[0],
        supported_statement=statement.digest,
    )
    aim = records[pre.objective.aim]
    prop = Proposition(
        frozen.plan.raw,
        frozen.family.raw,
        aim.raw,
        records[pre.template.design].raw,
        records[pre.objective.estimand].raw,
        claim.raw,
        statement.raw,
    )
    for boundary in ("review", "seal"):
        check_proposition(CODEC, pre, prop, prop, boundary)
        for substitution in (
            replace(prop, aim=CODEC.make("Aim", aim.payload | dict(claim_type="causal")).raw),
            replace(
                prop, claim=CODEC.make("Claim", claim.payload | dict(estimand_digest="c" * 64)).raw
            ),
            replace(prop, design=make("DesignTemplate").raw),
            replace(
                prop,
                claim=CODEC.make("Claim", claim.payload | dict(result_references=["b" * 64])).raw,
            ),
            replace(
                prop,
                statement=CODEC.make(
                    "SupportedStatement", statement.payload | dict(sharp_null_rejected=False)
                ).raw,
            ),
        ):
            with pytest.raises(Refusal, match="CLAIM_MISMATCH"):
                check_proposition(CODEC, pre, prop, substitution, boundary)
        ordinary = CODEC.make(
            "SupportedStatement",
            statement.payload | dict(claim_type="exploratory_estimate", sharp_null_rejected=False),
        )
        mismatched = replace(
            prop,
            claim=CODEC.make(
                "Claim", claim.payload | dict(supported_statement=ordinary.digest)
            ).raw,
            statement=ordinary.raw,
        )
        with pytest.raises(Refusal, match="CLAIM_MISMATCH"):
            check_proposition(CODEC, pre, mismatched, mismatched, boundary)
