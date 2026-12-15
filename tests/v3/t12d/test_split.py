"""Thinning cannot change WHO supplied an observation or how labels were learned."""

from math import sqrt
from pathlib import Path

import pytest

from devharness.bio.methods.representations.adapter import freeze
from devharness.bio.methods.representations.split import split
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import digest, study
from .test_influence import leaked


def test_a11_streaming_conservation_and_identity(tmp_path: Path) -> None:
    host = study(tmp_path)
    frozen = freeze(CODEC, host)
    pages = list(split(CODEC, host, frozen.digest, page_size=3))
    assert [len(p.rows) for p in pages] == [3, 3, 3, 3, 3, 1] * 2
    all_rows = [r for p in pages for r in p.rows]
    assert all_rows == [r for p in split(CODEC, host, frozen.digest) for r in p.rows]
    for i, offset in enumerate((0, 16)):
        rows = all_rows[offset : offset + 16]
        first = total = 0
        for j, row in enumerate(rows):
            donor, state = divmod(j, 2)
            assert row.key == f"p{i}-{donor}:{state}"
            assert row.unit == host.sources[i].snapshot.admission.cohort.units[donor]
            x, y = ((3, 31), (31, 3))[state]
            if donor % 2:
                x, y = x * 4 + 3, y * 4 + 3
            expected = (x, y, 1, 1 + i, 7)
            assert tuple(a + b for a, b in zip(row.first, row.second, strict=True)) == expected
            assert min(*row.first, *row.second) >= 0
            first += sum(row.first)
            total += sum(expected)
        p = pages[i * 6]
        assert not p.independent and not p.split_exemption and not p.clinical_release_allowed
        assert p.diagnostic.total == total and p.diagnostic.first == first
        assert p.diagnostic.deviation == pytest.approx((2 * first - total) / sqrt(total), abs=1e-10)


def test_a11_whole_data_labels_survive(tmp_path: Path) -> None:
    host = leaked(study(tmp_path))
    page = next(split(CODEC, host, freeze(CODEC, host).digest))
    assert page.label_source == host.pins.panels[0].annotation
    assert digest("whole-data labels") in page.derivatives
    assert digest("disclosed") in page.prior
    assert set(page.partitions) == {
        live.snapshot.admission.cohort.partition_id for live in host.sources
    }
    assert not page.split_exemption and not page.independent


def test_a11_no_diagnostic_bypass_or_stale_resume(tmp_path: Path) -> None:
    host = study(tmp_path)
    frozen = freeze(CODEC, host)
    pages = split(CODEC, host, frozen.digest, page_size=2)
    next(pages)
    host.sources[0].host.active = False
    with pytest.raises(Refusal):
        next(pages)
    host.sources[0].host.active = True
    for size in (True, 0, -1, 101):
        with pytest.raises(Refusal):
            next(split(CODEC, host, frozen.digest, page_size=size))
    host.pins = host.pins.model_copy(update=dict(split_diagnostic=False))
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        next(split(CODEC, host, frozen.digest))
