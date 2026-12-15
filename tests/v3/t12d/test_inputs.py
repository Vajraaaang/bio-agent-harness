from pathlib import Path

import pytest

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.methods.representations.adapter import compare
from devharness.bio.methods.representations.inputs import load
from devharness.bio.methods.representations.lineage import ancestry
from devharness.bio.methods.representations.protocol import freeze
from devharness.bio.methods.representations.split import split
from devharness.custody.v3.codec import Codec, Context, Refusal

from ..custody.fixtures import CODEC
from ..custody.test_codec import PIN
from ..t03.fixtures import make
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


def test_unsupported_mode_and_freeze_drift(tmp_path: Path) -> None:
    host = study(tmp_path)
    pinned = host.pins
    retained = freeze(CODEC, host).digest
    host.pins = pinned.model_copy(update=dict(normalization="library"))
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        compare(CODEC, host, retained)
    host.pins = pinned.model_copy(update=dict(methods=pinned.methods[::-1]))
    with pytest.raises(Refusal, match="INVALID_PROCEDURE"):
        freeze(CODEC, host)
    host.pins = pinned.model_copy(update=dict(clinical_release_allowed=True))
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        freeze(CODEC, host)

    private = Codec(
        Context(CODEC.context.workspace_id, CODEC.context.privacy_domain_id, "private_offline"), PIN
    )
    with pytest.raises(Refusal, match="PRIVATE_DENIED"):
        freeze(private, host)
    assert host.reads == 0


def test_admission_and_origin_conflicts(tmp_path: Path) -> None:
    host = study(tmp_path)
    original = host.pins
    left, right = original.panels
    actual = DesignInputs.read(left.actual.encode())
    forged = actual.model_copy(update=dict(included=("null",)))
    swapped = left.model_copy(update=dict(actual=forged.encode().decode()))
    bad_labels = left.model_copy(update=dict(labels=left.labels[:-1]))
    duplicates = left.model_copy(update=dict(fit_units=left.fit_units * 2))
    for panel, code in (
        (swapped, "DESIGN_MISMATCH"),
        (bad_labels, "KEY_MISMATCH"),
        (duplicates, "KEY_MISMATCH"),
        (right, "SCOPE_FENCED"),
    ):
        host.pins = original.model_copy(update=dict(panels=(panel, right)))
        with pytest.raises(Refusal, match=code):
            compare(CODEC, host, freeze(CODEC, host).digest)
    host.pins = original.model_copy(update=dict(budget=make("ResourceBudget").raw.decode()))
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        compare(CODEC, host, freeze(CODEC, host).digest)
    host.pins = original
    pin = freeze(CODEC, host)
    host.sources[0].host.active = False
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        compare(CODEC, host, pin.digest)


def test_output_limit_applies_to_reports_and_split(tmp_path: Path) -> None:
    host = study(tmp_path)
    fields = CODEC.decode(host.pins.budget.encode()).payload
    fields["max_output_bytes"] = 1
    budget = CODEC.make("ResourceBudget", fields)
    host.pins = host.pins.model_copy(update=dict(budget=budget.raw.decode()))
    pin = freeze(CODEC, host)
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        compare(CODEC, host, pin.digest)
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        next(split(CODEC, host, pin.digest))
