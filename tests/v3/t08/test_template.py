from dataclasses import replace

import pytest

from devharness.bio.estimands.design.blind import compile_blind
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.ledger import genesis
from devharness.runtime.investigations.template import build

from ..custody.fixtures import CODEC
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
