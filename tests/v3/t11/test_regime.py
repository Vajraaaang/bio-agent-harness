"""A02. An external host profile cannot enlarge the registered method regime."""

from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import Exposure
from devharness.bio.measurement_v3.model import Observation
from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends.expression.pins import pin
from devharness.runtime.backends.expression.worker import STREAM, Trial

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t06.test_admission import Host
from ..t07.fixtures import Live
from .fixtures import admitted, case, keyed


@pytest.mark.parametrize("units", [256, 258])
def test_registry_limit_before_attempt(tmp_path: Path, units: int) -> None:
    c = case(tmp_path / "small", technical=False)
    host = Host(tmp_path)
    rows = tuple(
        Observation(
            key=f"r{i}",
            sample=f"s{i}",
            specimen=f"v{i}",
            library=f"l{i}",
            aliquot=None,
            unit=uid(1000 + i),
            block=uid(2000 + i),
            arm="control" if i < units // 2 else "active",
            batch="AB"[i % 2],
        )
        for i in range(units)
    )
    node = keyed(
        host,
        "root",
        rows,
        ("a",),
        tuple((10 + i % 7 + int(i >= units // 2) * 5,) for i in range(units)),
    )
    cut, worker = admitted(host, (node,), pin(CODEC, c.method), units)
    controls = c.live.snapshot.controls
    controls = controls.model_copy(
        update=dict(
            exposures=tuple(Exposure(key=r.key, size=1.0) for r in rows),
            included_features=("a",),
            profile=controls.profile.model_copy(update=dict(max_units=258)),
        )
    )
    snapshot = replace(c.live.snapshot, admission=cut, controls=controls)
    live = Live(host, snapshot)
    raw = c.request.model_copy(update=dict(source=snapshot.digest())).encode()
    frozen = compile_design(CODEC, live, raw)
    assert len(set(frozen.inputs.units)) == units
    trial = Trial(c.method, frozen.digest)
    if units == 256:
        result = worker.counts(trial, live, raw, frozen.inputs.encode())
        assert result.rows[0].payload["biological_unit_count"] == 256
        assert result.rows[0].payload["status"] == "estimated"
    else:
        with pytest.raises(Refusal, match="UNSUPPORTED_DESIGN"):
            worker.counts(trial, live, raw, frozen.inputs.encode())
        assert host.store.domain_read(STREAM)[0] == 0


def test_catalog_condition_and_residual_degrees_of_freedom(tmp_path: Path) -> None:
    from devharness.bio.measurement_v3.model import Plan

    c = case(tmp_path)
    data = compile_design(CODEC, c.live, c.request.encode()).inputs
    registry = pin(CODEC, c.method).registration
    plan = Plan.read(c.live.snapshot.admission.manifest)
    registry.check_realization(data, plan)
    for change in (
        dict(condition=1001.0),
        dict(residual_df=0),
        dict(rank=8),
        dict(units=data.units[:1], blocks=data.blocks[:1]),
    ):
        with pytest.raises(Refusal, match="UNSUPPORTED_DESIGN"):
            registry.check_realization(data.model_copy(update=change), plan)
