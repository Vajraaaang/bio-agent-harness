"""Synthetic T06 admission, T07 controls and current T10 use on one disposable store."""

from dataclasses import dataclass, replace
from pathlib import Path
from struct import pack

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import (
    Admission,
    Annotation,
    Controls,
    Exposure,
    Formula,
    Request,
    Snapshot,
)
from devharness.bio.estimands.question import Selector
from devharness.bio.measurement_v3.model import Keys, Node, Observation, Plan
from devharness.bio.methods.bulk.results import Report
from devharness.bio.methods.pseudobulk.membership import Recovery, Roster
from devharness.bio.methods.registry import Method
from devharness.custody.v3.authority.identity import Cohort
from devharness.runtime.backends.expression.pins import Pins, pin
from devharness.runtime.backends.expression.worker import FixtureWorker, Trial
from devharness.runtime.storage import Counts, Source

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t03.fixtures import END, PART
from ..t06.test_admission import Host, group, matrix
from ..t07.fixtures import Live, facts, question
from ..t10.test_storage import current
from .test_reference import SIZES, Y

type Values = tuple[tuple[int, ...], ...]
FEATURES = ("a", "b", "c", "d_zero", "e_separated", "f_masked")


@dataclass
class Case:
    method: Method
    live: Live
    worker: FixtureWorker
    request: Request
    truth: Values
    roster: Roster | None

    def run(self) -> Report:
        raw = self.request.encode()
        frozen = compile_design(CODEC, self.live, raw)
        return self.worker.counts(
            Trial(self.method, frozen.digest, self.roster), self.live, raw, frozen.inputs.encode()
        )


def approved(host: Host, nodes: tuple[Node, ...], pins: Pins, units: int = 8) -> Plan:
    base = host.approve(*nodes)
    plan = base.model_copy(update=dict(environment=pins.environment))
    assert host.binding
    roots = tuple(n.matrix.content for n in nodes if n.operation == "root")
    cohort = Cohort(
        PART,
        tuple(uid(1000 + i) for i in range(units)),
        tuple(uid(2000 + i) for i in range(units)),
        roots,
        "known",
    )
    host.binding = replace(
        host.binding, manifest=plan.digest(), environment=pins.environment, cohort=cohort
    )
    return plan


def admitted(
    host: Host, nodes: tuple[Node, ...], pins: Pins, units: int = 8
) -> tuple[Admission, FixtureWorker]:
    plan = approved(host, nodes, pins, units)
    proof = host.api.admit(plan.encode(), END)
    assert proof.refusal is None and proof.authority
    rev, receipt = next(host.api.history())
    assert host.binding and host.binding.cohort
    source = Admission(
        rev, receipt.encode(), plan.encode(), proof.encode(), proof.authority, host.binding.cohort
    )
    output = nodes[-1].matrix
    descriptor = Source(
        id=uid(11),
        content=output.content,
        size=output.size,
        counts=Counts(revision=rev, manifest=plan.digest(), proof=proof.digest()),
    )
    coordinator, scope = current(host, descriptor)
    return source, FixtureWorker(coordinator, host.api, scope, descriptor)


def keyed(
    host: Host,
    name: str,
    rows: tuple[Observation, ...],
    features: Keys,
    values: Values,
    shuffle: bool = False,
) -> Node:
    physical = tuple(reversed(rows)) if shuffle else rows
    source = features[::-1] if shuffle else features
    data = {r.key: dict(zip(features, v, strict=True)) for r, v in zip(rows, values, strict=True)}
    numbers = [data[r.key][g] for r in physical for g in source]
    raw = pack(f"<{1 + len(numbers)}Q", len(rows), *numbers)
    node = host.signed_matrix(name, raw, matrix(raw, tuple(r.key for r in physical), source))
    return node.model_copy(
        update=dict(features=features, metadata=rows[1:] + rows[:1] if shuffle else rows)
    )


def observations(paired: bool, missing: bool, alias: bool) -> tuple[Observation, ...]:
    result = []
    for i in range(8):
        for side in range(2 if paired else 1):
            if missing and i == 7 and side:
                continue
            active = side == ((2 >> i) & 1) if paired else i >= 4
            k = f"obs{i}{side}" if paired else f"obs{i}"
            result.append(
                Observation(
                    key=k,
                    sample=k,
                    library=k,
                    aliquot=None,
                    specimen=k,
                    unit=uid(1000 + i),
                    block=uid(2000 + i),
                    arm="active" if active else "control",
                    batch=None if paired else "AB"[int(active) if alias else i % 2],
                )
            )
    return tuple(result)


def aggregate(
    host: Host,
    rows: tuple[Observation, ...],
    truth: Values,
    cells: bool,
    shuffle: bool,
    *,
    features: Keys = FEATURES,
    balanced: bool = False,
) -> tuple[Node, Node]:
    members = []
    values = []
    for i, (row, counts) in enumerate(zip(rows, truth, strict=True)):
        n = 2 + i % 2 if cells and not balanced else 2
        for j in range(n):
            key = f"lib{row.key}:{j}"
            members.append(
                row.model_copy(
                    update=dict(
                        key=key,
                        library="lib" + row.key if cells else key,
                        barcode=str(j) if cells else None,
                    )
                )
            )
            values.append(tuple(v // n + int(j < v % n) for v in counts))
    parent = keyed(host, "root", tuple(members), features, tuple(values), shuffle)
    target = keyed(host, "total", rows, features, truth, not shuffle)
    groups = tuple(
        group(k, *(("root", m.key) for m in members if m.specimen == k))
        for k in target.matrix.observations
    )
    return parent, target.model_copy(
        update=dict(
            operation="sum",
            kind="count_preserving_aggregate",
            parents=("root",),
            groups=groups,
            source=None,
            attestation=None,
        )
    )


def case(
    tmp: Path,
    method: Method = Method.LEGACY,
    *,
    shuffle: bool = False,
    cells: bool = False,
    pooled: bool = False,
    missing: bool = False,
    permit: bool = False,
    alias: bool = False,
    technical: bool = True,
) -> Case:
    tmp.mkdir(exist_ok=True)
    host = Host(tmp)
    pins = pin(CODEC, method)
    profile, _ = facts()
    ident = pins.registration.identity
    profile = profile.model_copy(
        update=dict(
            method=ident.digest,
            environment=pins.environment,
            implementation=ident.payload["implementation_digest"],
        )
    )
    rows = observations(cells, missing, alias)
    selector = None
    roster = None
    if cells:
        profile = profile.model_copy(
            update=dict(scope=profile.scope.model_copy(update=dict(observations="cells")))
        )
        rows = tuple(r.model_copy(update=dict(time="t1")) for r in rows)
        selector = (
            Selector(mode="all_cells", annotation=None, population=None)
            if pooled
            else Selector(mode="selected", annotation="labels", population="P")
        )
        groups = tuple(
            Recovery(
                unit=str(r.unit),
                arm=r.arm,
                time="t1",
                population="all_cells" if pooled else "P",
                collected=8,
                after_qc=(2 + i % 2 if i < len(rows) else 0) if pooled else 6,
                selected=2 + i % 2 if i < len(rows) else 0,
            )
            for i, r in enumerate(observations(True, False, False))
        )
        roster = Roster(groups=groups)
    truth = tuple(
        (*map(int, Y[i % 8]), 0, 70 if r.arm == "active" else 0, 10) for i, r in enumerate(rows)
    )
    nodes: tuple[Node, ...] = (
        aggregate(host, rows, truth, cells, shuffle)
        if technical
        else (keyed(host, "root", rows, FEATURES, truth, shuffle),)
    )
    source, worker = admitted(host, nodes, pins)
    annotation = (
        None
        if not cells or pooled
        else Annotation(
            column="labels", lineage="f" * 64, labels=tuple((r.key, "P") for r in nodes[0].metadata)
        )
    )
    controls = Controls(
        profile=profile,
        incomplete_units=(uid(1007),) if permit else (),
        exposures=tuple(
            reversed([Exposure(key=r.key, size=float(SIZES[i % 8])) for i, r in enumerate(rows)])
        ),
        annotation=annotation,
        included_features=FEATURES[:-1],
        minimum_cells=2 if cells else 0,
    )
    snapshot = Snapshot(source, controls, ident.raw)
    spec = Formula(
        kind="paired" if cells else "independent",
        batch_levels=() if cells else ("A", "B"),
        reference="control",
        incomplete="drop_incomplete" if permit else "refuse",
        minimum_per_arm=2,
    )
    req = Request(
        version="design.fixture/1",
        source=snapshot.digest(),
        question=question(selector).model_copy(update=dict(time="t1" if cells else None)),
        formula=spec,
        mode="exploratory",
        benchmark=None,
        normalization="fixed",
        dispersion="tagwise",
        test="wald",
    )
    return Case(method, Live(host, snapshot), worker, req, truth, roster)
