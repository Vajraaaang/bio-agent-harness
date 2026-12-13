from pathlib import Path

import pytest

from devharness.custody.v3.authority.identity import Cohort, Registry
from devharness.custody.v3.codec import Refusal
from devharness.runtime.authority.policy import Principal, local

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC


def test_a24_alias() -> None:
    cohort = Cohort(uid(10), (uid(11),), (uid(12),), ("a"*64,), "known")
    registry=Registry(CODEC,(cohort,))
    assert registry.partition(uid(10)) == cohort
    with pytest.raises(Refusal):
        Registry(CODEC,(cohort,Cohort(uid(15),(uid(13),),(uid(12),),("b"*64,),"known")))


def test_s01(tmp_path: Path) -> None:
    principal=Principal(uid(3),uid(2),"private_offline","human")
    assert local(principal,uid(2),"private_offline","console")
    assert not local(principal,uid(2),"private_offline","remote")
