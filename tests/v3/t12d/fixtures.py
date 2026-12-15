"""Synthetic truth, T06 admission and host-owned pins for two public panels."""

from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from struct import pack

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import (
    Admission,
    Controls,
    Exposure,
    Formula,
    Request,
    Snapshot,
)
from devharness.bio.estimands.question import Selector
from devharness.bio.measurement_v3.model import Observation
from devharness.bio.methods.representations.inputs import Origin, Panel, Program, Study, Truth
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.codec import require

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t03.fixtures import END, make
from ..t06.test_admission import Host, group, matrix
from ..t07.fixtures import Live, facts, question

GENES = ("a", "b", "c", "d", "null")
STATES = ("early", "late")
METHODS = ("unintegrated", "batch_center", "pooled_centroid")


def digest(name: str) -> str:
    return sha256(name.encode()).hexdigest()


@dataclass
class Fixture:
    pins: Study
    sources: tuple[Live, Live]
    objects: dict[str, bytes]
    reads: int = 0

    def current(self) -> bytes:
        return self.pins.encode()

    def resolve(self, key: str) -> Snapshot | None:
        for live in self.sources:
            if live.snapshot.digest() == key:
                return live.resolve(key)
        return None

    def read(self, digest: str, size: int) -> bytes:
        self.reads += 1
        raw = self.objects[digest]
        require(len(raw) == size)
        return raw


def _counts(panel: int, i: int, state: int, batch: bool, change: str) -> tuple[int, ...]:
    a, b = ((3, 31), (31, 3), (3, 3))[state]
    if batch and i % 2:
        a, b = 4 * (1 + a) - 1, 4 * (1 + b) - 1
    values = (a, b, 1, 1 + panel, 7)
    if change == "perturb" and i < 4:
        return (2 * a + 1, *values[1:])
    if change == "depth" and i >= 4:
        return (a * 32, b * 32, 1024, 2048, 7)
    if change == "erased" and state == 2:
        # Only a modest third-axis signal distinguishes this state from the first.
        return (15, 127, 2, 1 + panel, 7) if batch and i % 2 else (3, 31, 2, 1 + panel, 7)
    if change == "flat":
        return (1, 1, 1, 1 + panel, 7)
    return values


def _encode(rows: dict[str, tuple[int, ...]]) -> bytes:
    values = tuple(x for key in reversed(rows) for x in reversed(rows[key]))
    return pack("<Q" + "Q" * len(values), len(rows), *values)


def _panel(
    tmp: Path,
    index: int,
    batch: bool,
    change: str,
    states: tuple[str, ...],
    objects: dict[str, bytes],
    origins: list[Origin],
) -> tuple[Live, Panel]:
    tmp.mkdir()
    h = Host(tmp)
    profile, method = facts()
    profile = profile.model_copy(
        update=dict(
            scope=profile.scope.model_copy(update=dict(observations="cells")),
            cohort_id=uid(7100 + index),
        )
    )
    partition = uid(7200 + index)
    donors = tuple(uid(3000 + 100 * index + i) for i in range(8))
    blocks = tuple(uid(5000 + 100 * index + i) for i in range(8))
    rows, cells, groups, truth = [], [], [], []
    raw: dict[str, tuple[int, ...]] = {}
    sums: dict[str, tuple[int, ...]] = {}
    for i, donor in enumerate(donors):
        key = f"p{index}-{i}"
        row = Observation(
            key=key,
            sample=key,
            library="aggregate-" + key,
            aliquot=None,
            specimen=key,
            unit=donor,
            block=blocks[i],
            arm="control" if i % 4 < 2 else "active",
            batch="AB"[i % 2],
        )
        rows.append(row)
        members = []
        schedule = list(range(len(states)))
        if change == "absent" and i >= 4 and i % 2:
            schedule = [0, 0]
        if change == "composition":
            schedule += [i % 2] * 6
        if change == "unstable" and i < 3:
            schedule = [0, 0]
        for j, state in enumerate(schedule):
            cell = f"{key}:{j}"
            cells.append(row.model_copy(update=dict(key=cell, library=key, barcode=str(j))))
            raw[cell] = _counts(index, i, state, batch, change)
            truth.append(Truth(key=cell, state=states[state], exposure=1))
            members.append(("cells", cell))
        groups.append(group(key, *members))
        sums[key] = tuple(sum(raw[k][g] for _, k in members) for g in range(len(GENES)))
    nodes = []
    for name, table, metadata in (("cells", raw, cells), ("totals", sums, rows)):
        body = _encode(table)
        spec = matrix(body, tuple(reversed(table)), GENES[::-1])
        objects[spec.content] = body
        node = h.signed_matrix(name, body, spec).model_copy(
            update=dict(metadata=tuple(metadata), features=GENES)
        )
        nodes.append(node)
    aggregate = nodes[1].model_copy(
        update=dict(
            operation="sum",
            kind="count_preserving_aggregate",
            parents=("cells",),
            groups=tuple(reversed(groups)),
            source=None,
            attestation=None,
        )
    )
    plan = h.approve(nodes[0], aggregate).model_copy(update=dict(partition=partition))
    cohort = Cohort(partition, donors, blocks, (nodes[0].matrix.content,), "known")
    assert h.binding
    h.binding = replace(h.binding, cohort=cohort, manifest=plan.digest())
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal is None and proof.authority
    rev, receipt = next(h.api.history())
    admission = Admission(
        rev, receipt.encode(), plan.encode(), proof.encode(), proof.authority, cohort
    )
    controls = Controls(
        profile=profile,
        incomplete_units=(),
        annotation=None,
        minimum_cells=2,
        exposures=tuple(Exposure(key=r.key, size=1.0) for r in rows),
        included_features=GENES,
    )
    snap = Snapshot(admission, controls, method)
    live = Live(h, snap)
    request = Request(
        version="design.fixture/1",
        source=snap.digest(),
        question=question(Selector(mode="all_cells", annotation=None, population=None)),
        formula=Formula(
            kind="independent",
            batch_levels=("A", "B"),
            reference="control",
            incomplete="refuse",
            minimum_per_arm=2,
        ),
        mode="exploratory",
        benchmark=None,
        normalization="fixed",
        dispersion="tagwise",
        test="wald",
    )
    design = compile_design(CODEC, live, request.encode())
    inputs = tuple(
        digest(partition + k) for k in ("root", "metadata", "mask", "training", "held-out")
    )
    for source in inputs:
        origins.append(Origin(artifact=source, kind="observation", partitions=(partition,)))
    panel = Panel(
        request=request.encode().decode(),
        actual=design.inputs.encode().decode(),
        retained=design.digest,
        counts=inputs[0],
        metadata=inputs[1],
        features=inputs[2],
        annotation=inputs[3],
        test_truth=inputs[4],
        fit_units=donors[:4],
        labels=tuple(reversed(truth)),
    )
    return live, panel


def study(
    tmp: Path,
    *,
    batch: bool = True,
    changes: tuple[str, str] = ("", ""),
    states: tuple[str, ...] = STATES,
) -> Fixture:
    tmp.mkdir(exist_ok=True)
    objects: dict[str, bytes] = {}
    origins: list[Origin] = []
    left, right = (
        _panel(tmp / str(i), i, batch, change, states, objects, origins)
        for i, change in enumerate(changes)
    )
    origin = digest("fixture-curated")
    origins.append(Origin(artifact=origin, kind="reference", partitions=()))
    identities = [
        make(
            "MethodIdentity",
            method_id="t12d." + k,
            method_version="1",
            environment_digest=left[0].snapshot.controls.profile.environment,
            implementation_digest=digest(k),
            supported_assays=["rna"],
        ).raw.decode()
        for k in METHODS
    ]
    pins = Study(
        version="representations.fixture/1",
        source="software_fixture",
        panels=(left[1], right[1]),
        origins=tuple(origins),
        states=states,
        program=Program(
            reference=origin,
            members=("a", "b"),
            regulator="a",
            targets=("b", "c"),
            motif_hits=("b", "d"),
            ligand="b",
            receptor="a",
        ),
        normalization="fixed",
        fit="separate",
        methods=(identities[0], identities[1], identities[2]),
        compatibility=digest("compatible fixture population and representation estimand"),
        budget=make(
            "ResourceBudget",
            max_memory_bytes=512 * 2**20,
            max_output_bytes=2**20,
            max_cpu_seconds=180,
            max_wall_seconds=180,
            max_storage_bytes=64 * 2**20,
        ).raw.decode(),
        split_seed=17,
        split_diagnostic=True,
        clinical_release_allowed=False,
    )
    return Fixture(pins, (left[0], right[0]), objects)
