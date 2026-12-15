"""Synthetic H5AD, current host facts and the T10 to bio port for these tests."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np
from scipy.sparse import csr_matrix

from devharness.bio.estimands.design.inputs import Admission
from devharness.bio.measurement_v3.model import Observation
from devharness.bio.methods.spatial import Design, Frame, Region, Snapshot
from devharness.bio.methods.spatial.model import Point
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.codec import require
from devharness.runtime.storage import Counts, Source
from devharness.runtime.storage.access import Access
from devharness.runtime.storage.admission import fingerprint

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t03.fixtures import END, PART, make
from ..t06.test_admission import ENV, Host, matrix
from ..t10.test_storage import current


class RejectedIntake(Exception):
    """A retained T06 refusal before any T02 registration or spatial source exists."""

    def __init__(self, host: Host, code: str):
        super().__init__(code)
        self.host = host


@dataclass
class Live:
    host: Host
    access: Access
    admission: Admission
    method: bytes
    design: Design
    logged: tuple[tuple[float, ...], ...]
    reads: int = 0
    expire: bool = False

    @property
    def key(self) -> str:
        return self.design.digest()

    def change(self, **changes: object) -> None:
        assert changes.keys() <= Design.model_fields.keys()
        self.design = self.design.model_copy(update=changes)

    def resolve(self, key: str) -> Snapshot | None:
        if key != self.key:
            return None
        self.access.check()
        a = self.admission
        api = self.host.api
        plan, proof = api.historical(a.revision)
        spec = plan.nodes[-1].matrix
        source = self.access.source
        receipt = next(api.history(a.revision - 1))[1]
        binding = self.host.binding
        require(
            source.counts
            == Counts(revision=a.revision, manifest=plan.digest(), proof=proof.digest())
            and (source.content, source.size) == (spec.content, spec.size)
            and a.manifest == plan.encode()
            and a.proof == proof.encode()
            and a.receipt == receipt.encode()
            and binding is not None
            and a.cohort == binding.cohort
            and a.authority == fingerprint(binding),
            "INPUT_MISMATCH",
        )
        with api.pages(a.revision, a.manifest):
            return Snapshot(a, self.method, self.design.encode(), source.artifact(CODEC).digest)

    @contextmanager
    def open(self, snapshot: Snapshot) -> Iterator[BinaryIO]:
        require(snapshot == self.resolve(self.key), "INPUT_MISMATCH")
        self.reads += 1
        src = self.access.source
        with self.host.store.objects.pin(), self.access.files.open(src.content, src.size) as file:
            yield file
        if self.expire:
            self.host.active = False


def rectangle(x: int, y: int, w: int, h: int) -> tuple[Point, ...]:
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


def frame(i: int) -> Frame:
    return Frame(
        donor=uid(1000 + i // 4),
        specimen=f"specimen{i // 4}",
        section=f"section{i % 4}",
        coordinate_frame="local",
        physical_unit="um",
        transform=((1, 0, 0), (0, 1, 0)),
        regions=(Region(outer=rectangle(-1000, -1000, 5000, 2000), holes=()),),
    )


def observation(i: int, j: int, f: Frame) -> Observation:
    return Observation(
        key=f"L{i}:{j}",
        sample=f"s{i}",
        library=f"L{i}",
        barcode=str(j),
        aliquot=None,
        specimen=f.specimen,
        unit=f.donor,
        block=uid(2000 + i // 4),
        arm="observed",
    )


def put(root: h5py.Group, path: str, rows: object, sparse: bool) -> None:
    if not sparse:
        root.create_dataset(path, data=rows)
        return
    csr = csr_matrix(rows)
    group = root.create_group(path)
    group.attrs["encoding-type"] = "csr_matrix"
    group.attrs["shape"] = csr.shape
    for field in ("indices", "data", "indptr"):
        group.create_dataset(field, data=getattr(csr, field))


def experiment(
    tmp: Path,
    *,
    sections: int = 1,
    frames: tuple[Frame, ...] | None = None,
    layer: str = "counts",
    points: tuple[Point, ...] = ((0, 0), (1, 0), (2, 0), (3, 0)),
    counts: tuple[tuple[int, int], ...] | None = None,
    sparse: bool = False,
    mutate: Callable[[h5py.File], None] | None = None,
    radius: int = 1000,
) -> Live:
    tmp.mkdir(exist_ok=True)
    h = Host(tmp)
    frames = frames or tuple(frame(i) for i in range(sections))
    spots = tuple(
        (observation(i, j, f), f) for i, f in enumerate(frames) for j in range(len(points))
    )
    keys = tuple(obs.key for obs, _ in spots)[::-1]
    counts = counts or tuple((j + 1, 5) for j in range(len(points)))
    logged = tuple(
        tuple(float((1 + Decimal(n * 1000) / sum(row)).ln()) if sum(row) else 0.0 for n in row)
        for row in counts
    )
    stream = BytesIO()
    with h5py.File(stream, "w") as root:
        root.create_dataset("obs/_index", data=keys)
        root.create_dataset("var/_index", data=["b", "a"])
        for name in ("donor", "specimen", "section", "coordinate_frame", "physical_unit"):
            root.create_dataset("obs/" + name, data=[getattr(f, name) for _, f in reversed(spots)])
        root.create_dataset("obsm/spatial", data=(points * len(frames))[::-1])
        put(root, "layers/counts", np.array(counts * len(frames), dtype="u8")[::-1, ::-1], sparse)
        put(root, "X", np.array(logged * len(frames))[::-1, ::-1], sparse)
        root["X"].attrs.update(scale="log_normalized", transformation="log1p", target_sum=1000)
        if mutate:
            mutate(root)
    data = stream.getvalue()
    spec = matrix(data, keys).model_copy(update=dict(format="h5ad", layer="counts"))
    node = h.signed_matrix("spots", data, spec).model_copy(
        update=dict(metadata=tuple(obs for obs, _ in spots))
    )
    plan = h.approve(node)
    cohort = Cohort(
        PART,
        tuple(sorted({f.donor for f in frames})),
        tuple(sorted({str(obs.block) for obs, _ in spots})),
        (spec.content,),
        "known",
    )
    assert h.binding
    h.binding = replace(h.binding, cohort=cohort)
    proof = h.api.admit(plan.encode(), END)
    if proof.refusal is not None:
        raise RejectedIntake(h, proof.refusal)
    assert proof.version == "measurement.proof/4" and proof.authority
    rev, receipt = next(h.api.history())
    a = Admission(rev, receipt.encode(), plan.encode(), proof.encode(), proof.authority, cohort)
    src = Source(
        id=uid(91),
        content=spec.content,
        size=spec.size,
        counts=Counts(revision=rev, manifest=plan.digest(), proof=proof.digest()),
    )
    coordinator, scope = current(h, src)
    method = make(
        "MethodIdentity",
        method_id="component_moran",
        method_version="1",
        upstream_identity="devharness",
        supported_assays=["rna"],
        environment_digest=ENV,
    )
    design = Design(
        version="spatial.design/1",
        admission=a.root(),
        method=method.digest,
        artifact=src.artifact(CODEC).digest,
        identity_evidence="1" * 64,
        assignment_evidence="2" * 64,
        frames=frames,
        radius_nm=radius,
        features=("a", "b"),
        layer=layer,
        scale="counts" if layer == "counts" else "log_normalized",
        target_sum=10000 if layer == "counts" else 1000,
    )
    return Live(h, Access(coordinator, scope, src), a, method.raw, design, logged)
