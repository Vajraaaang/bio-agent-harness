"""C02-05. Check the retained inventory and the consumed design separately."""

from pathlib import Path

import pytest

from devharness.bio.estimands.design.inputs import Controls, Exposure, Formula, Request, Snapshot
from devharness.bio.estimands.question import Selector
from devharness.bio.methods.pseudobulk.membership import Recovery, Roster
from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends.expression.pins import pin
from devharness.runtime.backends.expression.worker import STREAM

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t06.test_admission import Host
from ..t07.fixtures import Live, facts, question
from .fixtures import Case, admitted, aggregate, case, observations
from .test_worker import diagnostic


def paired(path: Path, permit: bool) -> Case:
    host = Host(path)
    pins = pin(CODEC, Method.LEGACY)
    ident = pins.registration.identity
    base, _ = facts()
    profile = base.model_copy(
        update=dict(
            scope=base.scope.model_copy(update=dict(observations="cells")),
            method=ident.digest,
            environment=pins.environment,
            implementation=ident.payload["implementation_digest"],
        )
    )
    features = ("g1", "g2")
    template = observations(True, False, False)[0]
    rows = []
    totals = []
    groups = []
    for i in range(1, 10):
        for j, arm in enumerate(("control", "active")):
            key = f"D{i}-{j}"
            unit = uid(999 + i)
            n = 0 if (i, j) == (9, 1) else 2
            groups.append(
                Recovery(
                    unit=unit,
                    arm=arm,
                    time="t1",
                    population="all_cells",
                    collected=2,
                    after_qc=n,
                    selected=n,
                )
            )
            if n:
                rows.append(
                    template.model_copy(
                        update=dict(
                            key=key,
                            sample=key,
                            library=key,
                            specimen=key,
                            unit=unit,
                            block=uid(1999 + i),
                            arm=arm,
                            time="t1",
                        )
                    )
                )
                totals.append((0 if (i, j) in ((1, 1), (9, 0)) else 2 * i, 2))
    nodes = aggregate(
        host, tuple(rows), tuple(totals), True, True, features=features, balanced=True
    )
    source, worker = admitted(host, nodes, pins, units=9)
    controls = Controls(
        profile=profile,
        incomplete_units=(uid(1008),) if permit else (),
        exposures=tuple(Exposure(key=r.key, size=1.0) for r in rows),
        annotation=None,
        included_features=features,
        minimum_cells=2,
    )
    snapshot = Snapshot(source, controls, ident.raw)
    req = Request(
        version="design.fixture/1",
        source=snapshot.digest(),
        question=question(Selector(mode="all_cells", annotation=None, population=None)).model_copy(
            update=dict(time="t1")
        ),
        formula=Formula(
            kind="paired",
            batch_levels=(),
            reference="control",
            incomplete="drop_incomplete" if permit else "refuse",
            minimum_per_arm=2,
        ),
        mode="exploratory",
        benchmark=None,
        normalization="fixed",
        dispersion="tagwise",
        test="wald",
    )
    return Case(
        Method.LEGACY,
        Live(host, snapshot),
        worker,
        req,
        tuple(totals),
        Roster(groups=tuple(groups)),
    )


def test_recovery_and_gene_zero(tmp_path: Path) -> None:
    c = paired(tmp_path, True)
    result = c.run()
    data = result.design.inputs
    assert result.counts.roster == c.roster and c.roster
    assert len(c.roster.groups) == 18 and sum(g.selected for g in c.roster.groups) == 34
    assert data.excluded == ("D9-0",)
    assert data.rank == 9 and data.residual_df == 7
    assert data.log_offsets == (0.0,) * 16
    assert data.x == tuple(
        (*(float(i == k) for k in range(8)), side) for i in range(8) for side in (-0.5, 0.5)
    )
    assert data.observations == tuple(f"D{i}-{j}" for i in range(1, 9) for j in (0, 1))
    assert result.counts.values == tuple((0 if k == 1 else 2 * (1 + k // 2), 2) for k in range(16))
    records = {r.digest: r.payload for r in result.evidence.records}
    for index, row in enumerate(result.rows):
        groups = records[row.payload["group_denominators"]]["groups"]
        assert groups == [
            dict(
                group=arm,
                independent_units=8,
                observations=8,
                absent_population=j,
                missing_measurement=0,
                observed_zero=int(index == 0 and j == 1),
            )
            for j, arm in enumerate(("control", "active"))
        ]
        details = diagnostic(result, index)["details"]
        assert isinstance(details, dict)
        assert details["recovery"] == dict(
            roster=c.roster.digest(),
            scope="inventory_only",
            groups=[
                dict(group=arm, not_collected=0, zero_recovery=j, no_selected_members=0)
                for j, arm in enumerate(("control", "active"))
            ],
        )


@pytest.mark.parametrize(
    "collected,after_qc,reason",
    [(0, 0, "not_collected"), (8, 0, "zero_recovery"), (8, 6, "no_selected_members")],
)
def test_inventory_reason(tmp_path: Path, collected: int, after_qc: int, reason: str) -> None:
    c = case(tmp_path, cells=True, missing=True, permit=True)
    assert c.roster
    *others, last = c.roster.groups
    c.roster = Roster(
        groups=(*others, last.model_copy(update=dict(collected=collected, after_qc=after_qc)))
    )
    result = c.run()
    details = diagnostic(result, 3)["details"]
    assert isinstance(details, dict)
    recovery = details["recovery"]
    assert isinstance(recovery, dict)
    assert recovery["groups"][0] == dict(
        group="control",
        not_collected=int(reason == "not_collected"),
        zero_recovery=int(reason == "zero_recovery"),
        no_selected_members=int(reason == "no_selected_members"),
    )


@pytest.mark.parametrize(
    "change,code",
    [
        ("unapproved", "PAIR_INCOMPLETE"),
        ("omitted", "DESIGN_MISMATCH"),
        ("invented", "PAIR_INCOMPLETE"),
        ("zero_row", "COUNT_ANCESTRY"),
    ],
)
def test_invalid_recovery(tmp_path: Path, change: str, code: str) -> None:
    c = paired(tmp_path, change != "unapproved")
    assert c.roster
    groups = list(c.roster.groups)
    if change == "omitted":
        groups.pop()
    elif change == "invented":
        groups[-1] = groups[-1].model_copy(update=dict(after_qc=2, selected=2))
    elif change == "zero_row":
        groups[1] = groups[1].model_copy(update=dict(after_qc=0, selected=0))
    c.roster = Roster(groups=tuple(groups))
    with pytest.raises(Refusal, match=code):
        c.run()
    assert c.live.host.store.domain_read(STREAM)[0] == 0


@pytest.mark.parametrize(
    "change,code", [("missing", "INPUT_MISMATCH"), ("transformed", "COUNT_ANCESTRY")]
)
def test_root_change_before_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, code: str
) -> None:
    """A complete inventory cannot substitute for a measured, eligible parent."""
    import json
    from collections.abc import Iterator
    from dataclasses import replace
    from typing import BinaryIO
    from unittest.mock import Mock

    from devharness.bio.measurement_v3.blocks import Block, blocks
    from devharness.bio.measurement_v3.model import Matrix
    from devharness.runtime.backends.expression import worker

    c = paired(tmp_path, True)

    def changed(file: BinaryIO, matrix: Matrix) -> Iterator[Block]:
        for block in blocks(file, matrix):
            if change == "missing":
                yield replace(block, stop=block.stop - 1, values=block.values[:-1])
            else:
                yield replace(block, transformed=True)

    fit = Mock(side_effect=AssertionError("unexpected fit"))
    monkeypatch.setattr(worker, "blocks", changed)
    monkeypatch.setattr(worker, "fit_counts", fit)
    with pytest.raises(Refusal, match=code):
        c.run()
    fit.assert_not_called()
    history = [json.loads(raw) for _, _, raw in c.live.host.store.domain_history(STREAM, 0)]
    assert [entry["state"] for entry in history] == ["started", "refused"]
    assert history[-1]["reason"] == code
