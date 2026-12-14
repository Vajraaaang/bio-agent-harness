from pathlib import Path

import pytest

from devharness.bio.methods.representations.inputs import load
from devharness.bio.methods.representations.lineage import ancestry
from devharness.bio.methods.representations.protocol import freeze
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import study


def test_signed_cell_inputs_and_pre_result_freeze(tmp_path: Path) -> None:
    host = study(tmp_path)
    frozen = freeze(CODEC, host)
    assert host.reads == 0
    left, right = data = load(CODEC, host, host.pins)
    assert len(left.cells) == 16
    assert left.cells[0].counts == (3, 31, 1, 1, 7)
    assert right.cells[3].counts == (127, 15, 1, 2, 7)
    assert left.design.membership[0] == ("p0-0:0", "p0-0:1")
    assert not ancestry(host.pins, data).leaks
    assert frozen == freeze(CODEC, host)
    key = next(iter(host.objects))
    host.objects[key] = bytes(len(host.objects[key]))
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        load(CODEC, host, host.pins)
