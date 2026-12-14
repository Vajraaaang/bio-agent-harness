from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.methods.composition import compile_composition, fit_composition
from devharness.bio.methods.composition.model import Category
from devharness.custody.v3.codec import canonical, parse

from ..custody.fixtures import CODEC
from .fixtures import CELLS, COUNTS, TOTALS, Trial, experiment


@pytest.mark.parametrize("paired", [False, True])
def test_a14c_hand_membership(tmp_path: Path, paired: bool) -> None:
    host = experiment(tmp_path, paired=paired)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    design = frozen.inputs
    assert design.features == design.included == ("alpha", "beta", "delta", "gamma")
    assert design.denominators == (4, 4)
    assert len(set(design.units)) == (4 if paired else 8)
    assert (design.rank, design.residual_df) == ((5, 3) if paired else (2, 6))
    assert design.log_offsets is None
    assert len(frozen.family.ordered) == 4
    for key, members in zip(design.observations, design.membership, strict=True):
        assert members == tuple(f"{key}:{i}" for i in range(len(CELLS[int(key[1])])))
    result = fit_composition(CODEC, host, raw, frozen.digest, design.encode())
    assert result.report.qualification == "NOT_EVALUATED"
    assert result.report.clinical_release_allowed is False
    assert result.report.biological_unit_count == (4 if paired else 8)
    for row in result.report.rows:
        index = int(row.observation[1])
        a, b, c = COUNTS[index]
        assert row.counts == (a, b, None, c)
        assert row.denominator == TOTALS[index]
    assert tuple(group.retained_cells for group in result.report.groups) == (20, 24)
    assert tuple(group.totals for group in result.report.groups) == (
        (5, 10, None, 5),
        (15, 3, None, 6),
    )
    assert host.submit() == raw
    assert len(list(host.live.host.api.history())) == 1


def refuse(host: Trial, raw: bytes, code: str) -> None:
    with pytest.raises(DesignRefusal, match=f"^{code}$") as err:
        compile_composition(CODEC, host, raw)
    assert err.value.condition and err.value.evidence == sha256(raw).hexdigest()
    assert len(list(host.live.host.api.history())) == 1


@pytest.mark.parametrize(
    ("condition", "code"),
    [
        ("repeat", "UNIT_UNVERIFIED"),
        ("related", "UNIT_UNVERIFIED"),
        ("missing_partner", "PAIR_INCOMPLETE"),
        ("varying_batch", "UNSUPPORTED_DESIGN"),
    ],
)
def test_unsafe_design(tmp_path: Path, condition: str, code: str) -> None:
    host = experiment(
        tmp_path,
        paired=condition == "missing_partner",
        repeat=condition == "repeat",
        related=condition == "related",
        incomplete=condition == "missing_partner",
        batch=condition == "varying_batch",
    )
    refuse(host, host.submit(), code)


def test_no_fallback_or_recounting(tmp_path: Path) -> None:
    host = experiment(tmp_path)
    raw = host.submit()
    for index, value, code in (
        (4, 99, "COUNT_ANCESTRY"),
        (9, 10, "COUNT_ANCESTRY"),
        (4, 0, "COUNT_ANCESTRY"),
        (6, 2, "COUNT_ANCESTRY"),
        (2, "other", "DESIGN_MISMATCH"),
        (5, host.table.rows[1][5], "UNIT_UNVERIFIED"),
        (0, "bogus", "KEY_MISMATCH"),
        (8, -1, "COUNT_ANCESTRY"),
        (8, None, "COUNT_ANCESTRY"),
        (7, 0, "COUNT_ANCESTRY"),
        (8, True, "INVALID_SCHEMA"),
        (8, 1.5, "INVALID_SCHEMA"),
    ):
        request = parse(raw)
        request["table"]["rows"][0][index] = value
        refuse(host, canonical(request), code)
    for column in ("sample", "arm", "alpha", "cells", "mouse_tag", "delta"):
        request = parse(raw)
        columns = request["table"]["columns"]
        columns[columns.index(column)] = "arbitrary"
        refuse(host, canonical(request), "KEY_MISMATCH")
    request = parse(raw)
    request["table"]["rows"].pop()
    refuse(host, canonical(request), "KEY_MISMATCH")
    request["table"]["rows"].append(request["table"]["rows"][0])
    refuse(host, canonical(request), "KEY_MISMATCH")


def test_disjoint_categories_and_exact_cell_keys(tmp_path: Path) -> None:
    host = experiment(tmp_path)
    facts = host.reference.protocol
    a, b, d, c = facts.categories
    for categories in (
        (),
        (a, b, d, c, a),
        (a, Category(name="beta", labels=("B", "A")), d, c),
        (a, Category(name="beta", labels=()), d, c),
        (a, b, d, c, Category(name="total", labels=("E",))),
        (a, b, d, c, Category(name="run_id", labels=("E",))),
    ):
        host.change(categories=categories)
        refuse(host, host.submit(), "DESIGN_MISMATCH")
    host.change(categories=facts.categories)
    labels = facts.annotation.labels
    for change in (labels[1:], (*labels, labels[0]), (*labels, ("foreign", "A"))):
        host.change(annotation=facts.annotation.model_copy(update=dict(labels=change)))
        refuse(host, host.submit(), "KEY_MISMATCH")
    host.change(
        annotation=facts.annotation.model_copy(
            update=dict(labels=((labels[0][0], "unknown"), *labels[1:]))
        )
    )
    refuse(host, host.submit(), "DESIGN_MISMATCH")


def test_retained_reference_required(tmp_path: Path) -> None:
    host = experiment(tmp_path)
    host.reference = replace(host.reference, design="b" * 64)
    refuse(host, host.submit(), "INPUT_MISMATCH")
