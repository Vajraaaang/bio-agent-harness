from dataclasses import replace
from math import log
from pathlib import Path
from struct import unpack

import pytest

from devharness.bio.estimands.design.compiler import compile_design, verify_consumption
from devharness.bio.estimands.design.inputs import Benchmark, Exposure
from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.estimands.question import Selector
from devharness.custody.v3.codec import canonical

from ..custody.fixtures import CODEC
from .fixtures import experiment


def test_a02_custom_units_and_consumption(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, technical="sum")
    candidate = compile_design(CODEC, host, req.encode())
    data = candidate.inputs
    assert len(set(data.units)) == 8
    assert data.observations == tuple(f"obs{i}" for i in range(8))
    assert data.source_rows == tuple(reversed(range(8)))
    assert data.source_columns == (1, 0)
    assert data.x == tuple((1.0, float(i % 2), float(i >= 4)) for i in range(8))
    assert data.c == (0.0, 0.0, 1.0)
    assert (data.rank, data.residual_df) == (3, 5)
    assert verify_consumption(CODEC, host, req.encode(), candidate.digest, data.encode()) == data


@pytest.mark.parametrize("technical,alias", [("repeat", False), ("single", True)])
def test_repeats_and_aliases(tmp_path: Path, technical: str, alias: bool) -> None:
    host, req = experiment(tmp_path, technical=technical, alias=alias)
    with pytest.raises(DesignRefusal, match="NOT_ESTIMABLE" if alias else "UNIT_UNVERIFIED"):
        compile_design(CODEC, host, req.encode())


def test_a14a_pairs_reconstructed_from_units(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, paired=True)
    result = compile_design(CODEC, host, req.encode())
    data = result.inputs
    expected = tuple(
        (*[float(i == j) for j in range(8)], arm) for i in range(8) for arm in (-0.5, 0.5)
    )
    assert data.x == expected
    assert data.c == (0.0,) * 8 + (1.0,)
    assert (data.rank, data.residual_df, data.denominators) == (9, 7, (8, 8))
    assert data.condition == pytest.approx(1.0, rel=0, abs=1e-10)
    assert data.log_offsets == tuple(log(i) for i in range(1, 17))
    # Reconstruct native little-endian X and c independently of the producer.
    from hashlib import sha256

    records = {r.digest: r.payload for r in result.evidence.records}
    objects = {sha256(value).hexdigest(): value for value in result.evidence.objects}
    realization = records[data.realization]
    for field, n, flat in (
        ("model_matrix", 16, tuple(v for row in expected for v in row)),
        ("contrast_vector", 9, (0.0,) * 8 + (1.0,)),
    ):
        obj = records[records[realization[field]]["values"]]
        assert unpack("<Q" + "d" * len(flat), objects[obj["content_sha256"]]) == (n, *flat)
    assert records[realization["pairing_map"]]["pairs"] == [
        dict(unit=data.units[2 * i], first=f"obs{i}0", second=f"obs{i}1") for i in range(8)
    ]
    formula = records[records[data.template]["formula_ast"]]
    assert formula["terms"] == [dict(operator="main", factors=[name]) for name in ("unit", "arm")]


def test_a31_only_blind_incomplete_pairs_can_be_excluded(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, paired=True, missing=True, permit=True)
    result = compile_design(CODEC, host, req.encode())
    data = result.inputs
    assert data.denominators == (7, 7) and data.excluded == ("obs70",)
    assert data.residual_df == 6 and len(set(data.units)) == 7
    with pytest.raises(DesignRefusal) as refusal:
        verify_consumption(
            CODEC,
            host,
            req.encode(),
            result.digest,
            data.model_copy(update=dict(excluded=())).encode(),
        )
    assert refusal.value.excluded == ("obs70",)
    assert refusal.value.spend is None
    for invalid in (
        {"incomplete": "least_responsive"},
        {"reference": "active"},
        {"incomplete": "refuse"},
        {"minimum_per_arm": 8},
    ):
        fields = req.model_dump(mode="json")
        fields["formula"].update(invalid)
        with pytest.raises(DesignRefusal):
            compile_design(CODEC, host, canonical(fields))


def test_missing_partner_or_unrelatedness_proof(tmp_path: Path) -> None:
    host, req = experiment(tmp_path / "miss", paired=True, missing=True)
    with pytest.raises(DesignRefusal, match="PAIR_INCOMPLETE"):
        compile_design(CODEC, host, req.encode())
    with pytest.raises(DesignRefusal, match="PAIR_INCOMPLETE"):
        compile_design(
            CODEC,
            host,
            req.model_copy(
                update=dict(
                    formula=req.formula.model_copy(update=dict(incomplete="drop_incomplete"))
                )
            ).encode(),
        )
    host, req = experiment(tmp_path / "related", related=True)
    with pytest.raises(DesignRefusal, match="UNIT_UNVERIFIED"):
        compile_design(CODEC, host, req.encode())


def test_a14b_population_and_explicit_all_cells(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, cells=True)
    data = compile_design(CODEC, host, req.encode()).inputs
    assert data.membership == tuple((f"obs{i}:0", f"obs{i}:1") for i in range(8))
    for selector in (
        None,
        Selector(mode="selected", annotation=None, population="alpha"),
        Selector(mode="selected", annotation="category", population=None),
        Selector(mode="selected", annotation="wrong", population="alpha"),
        Selector(mode="selected", annotation="category", population="other"),
        Selector(mode="all_cells", annotation="category", population=None),
    ):
        q = req.question.model_copy(update=dict(selector=selector))
        with pytest.raises(DesignRefusal):
            compile_design(CODEC, host, req.model_copy(update=dict(question=q)).encode())
    controls = host.snapshot.controls.model_copy(update=dict(annotation=None))
    host.snapshot = replace(host.snapshot, controls=controls)
    q = req.question.model_copy(
        update=dict(selector=Selector(mode="all_cells", annotation=None, population=None))
    )
    pooled = req.model_copy(update=dict(question=q, source=host.snapshot.digest()))
    assert compile_design(CODEC, host, pooled.encode()).inputs.aim != data.aim


def test_no_change_of_rows_response_nuisance_orientation_or_offsets(tmp_path: Path) -> None:
    host, req = experiment(tmp_path / "first")
    result = compile_design(CODEC, host, req.encode())
    data = result.inputs
    for change in (
        dict(x=tuple(row[::2] for row in data.x)),
        dict(c=(0.0, 0.0, -1.0)),
        dict(arms=data.arms[::-1]),
        dict(observations=data.observations[::-1]),
        dict(source_rows=data.source_rows[::-1]),
        dict(units=data.units[::-1]),
        dict(source_columns=(0, 1)),
        dict(response="1" * 64),
        dict(proof="2" * 64),
        dict(membership=data.membership[::-1]),
        dict(included=("b",)),
        dict(log_offsets=(0.0,) * 8),
        dict(method="e" * 64),
        dict(family="f" * 64),
    ):
        with pytest.raises(DesignRefusal, match="DESIGN_MISMATCH"):
            verify_consumption(
                CODEC, host, req.encode(), result.digest, data.model_copy(update=change).encode()
            )
    for formula in (
        dict(batch_levels=()),
        dict(batch_levels=("A", "B", "C")),
        dict(reference="active"),
        dict(minimum_per_arm=1),
    ):
        invalid = req.model_copy(update=dict(formula=req.formula.model_copy(update=formula)))
        with pytest.raises(DesignRefusal):
            compile_design(CODEC, host, invalid.encode())
    other, new = experiment(tmp_path / "second", size=4)
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        verify_consumption(CODEC, other, new.encode(), result.digest, data.encode())
    host.host.active = False
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        verify_consumption(CODEC, host, req.encode(), result.digest, data.encode())


def test_controls_and_benchmark(tmp_path: Path) -> None:
    host, req = experiment(tmp_path)
    controls = host.snapshot.controls

    def changed(**kwargs: object) -> None:
        host.snapshot = replace(host.snapshot, controls=controls.model_copy(update=kwargs))

    for changes in (
        dict(exposures=controls.exposures[1:]),
        dict(exposures=(Exposure(key="obs0", size=0.0), *controls.exposures[1:])),
        dict(included_features=("b", "a")),
        dict(included_features=("bogus",)),
    ):
        changed(**changes)
        with pytest.raises(DesignRefusal):
            compile_design(
                CODEC, host, req.model_copy(update=dict(source=host.snapshot.digest())).encode()
            )
    changed(included_features=("a",))
    req = req.model_copy(update=dict(source=host.snapshot.digest()))
    prelim = compile_design(CODEC, host, req.encode())
    assert len(prelim.family.ordered) == 2 and prelim.inputs.included == ("a",)
    criteria = Benchmark(
        candidates=(controls.profile.method, "1" * 64),
        settings=(prelim.inputs.parameters, "2" * 64),
        score="absolute_error",
        maximum_error=0.01,
        ties="no_winner",
        failures="abstain",
        budget="3" * 64,
        exclusions="none",
    )
    bench = req.model_copy(update=dict(mode="benchmark", benchmark=criteria))
    result = compile_design(CODEC, host, bench.encode())
    assert result.inputs.selection and result.digest != prelim.digest
    revised = bench.model_copy(
        update=dict(benchmark=criteria.model_copy(update=dict(maximum_error=0.5)))
    )
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        verify_consumption(CODEC, host, revised.encode(), result.digest, result.inputs.encode())
    host.stale = host.calls + 2
    with pytest.raises(DesignRefusal, match="STALE_REVISION"):
        compile_design(CODEC, host, bench.encode())


def test_saturated_and_stricter_method_limits(tmp_path: Path) -> None:
    host, req = experiment(tmp_path / "saturated", saturated=True)
    with pytest.raises(DesignRefusal, match="NOT_ESTIMABLE"):
        compile_design(CODEC, host, req.encode())
    host, req = experiment(tmp_path / "partial")
    original = host.snapshot.controls
    for limits in (dict(min_df=6), dict(max_condition=1.1), dict(max_units=7)):
        profile = original.profile.model_copy(update=limits)
        controls = original.model_copy(update=dict(profile=profile))
        host.snapshot = replace(host.snapshot, controls=controls)
        with pytest.raises(DesignRefusal):
            compile_design(
                CODEC, host, req.model_copy(update=dict(source=host.snapshot.digest())).encode()
            )
