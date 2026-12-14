"""Disposable T06 admission and independently held T07 and annotation inputs."""

from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from struct import pack

import pytest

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
from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.estimands.question import Selector
from devharness.bio.measurement_v3.model import Observation
from devharness.bio.methods.composition import compile_composition
from devharness.bio.methods.composition.model import (
    Category,
    Gap,
    Protocol,
    Reference,
    Submission,
    Table,
)
from devharness.custody.v3.authority.identity import Cohort

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t03.fixtures import END, PART, make
from ..t06.test_admission import ENV, Host, group, matrix
from ..t07.fixtures import Live, data, facts, question

# Each letter is a single captured cell. Triples were counted by hand.
CELLS = ("BBBC", "ABBC", "AABBBBCC", "AABC", "AABC", "AAAAAACC", "AAAAABCC", "AABC")
COUNTS = ((0, 3, 1), (1, 2, 1), (2, 4, 2), (2, 1, 1), (2, 1, 1), (6, 0, 2), (5, 1, 2), (2, 1, 1))
TOTALS = (4, 4, 8, 4, 4, 8, 8, 4)


@dataclass
class Trial:
    live: Live
    reference: Reference
    table: Table

    def resolve(self, key: str) -> Snapshot | None:
        return self.live.resolve(key)

    def composition(self, key: str) -> Reference | None:
        return self.reference if self.reference.digest() == key else None

    def submit(self) -> bytes:
        return Submission(
            version="composition.fixture/1", source=self.reference.digest(), table=self.table
        ).encode()

    def change(self, **kwargs: object) -> None:
        protocol = self.reference.protocol.model_copy(update=kwargs)
        self.reference = replace(self.reference, protocol=protocol)


def experiment(
    tmp: Path,
    *,
    paired: bool = False,
    unchanged: bool = False,
    repeat: bool = False,
    incomplete: bool = False,
    batch: bool = False,
    related: bool = False,
    split_library: bool = False,
    reverse_pairs: bool = False,
) -> Trial:
    tmp.mkdir(exist_ok=True)
    host = Host(tmp)
    profile, method = facts()
    profile = profile.model_copy(
        update=dict(scope=profile.scope.model_copy(update=dict(observations="cells")))
    )
    n = 7 if incomplete else 8
    rows = []
    labels = []
    table = []
    cells = []
    for i in range(n):
        j = 7 - i if unchanged and i >= 4 else i
        k = f"s{i}"
        u = 0 if repeat and i == 1 else i % 4 if paired else i
        row = Observation(
            key=k,
            sample=k,
            library="sum-" + k,
            specimen=k,
            aliquot=None,
            unit=uid(1000 + u),
            block=uid(2000 + (0 if related else u)),
            arm="control" if (i < 4) != (reverse_pairs and i % 2 == 1) else "active",
            batch="xy"[i % 2] if batch else None,
        )
        rows.append(row)
        for index, label in enumerate(CELLS[j]):
            library = "technical" if split_library and i == index == 0 else k
            key = f"{library}:{index}"
            cells.append(row.model_copy(update=dict(key=key, library=library, barcode=str(index))))
            labels.append((key, label))
        a, b, c = COUNTS[j]
        table.append((k, 901 + i, row.arm, c, TOTALS[j], row.unit, b, None, a, TOTALS[j]))
    # One invariant transcript per cell, independent of its population.
    root = data(host, "root", tuple(cells), 1, ("gene",))
    keys = tuple(r.key for r in reversed(rows))
    sizes = [sum(r.sample == k for r in cells) for k in keys]
    raw = pack(f"<{n + 1}Q", n, *sizes)
    groups = tuple(group(k, *(("root", r.key) for r in cells if r.sample == k)) for k in keys)
    total = host.signed_matrix("sum", raw, matrix(raw, keys, ("gene",))).model_copy(
        update=dict(
            operation="sum",
            kind="count_preserving_aggregate",
            parents=("root",),
            groups=groups,
            source=None,
            attestation=None,
            metadata=tuple(rows),
            features=("gene",),
        )
    )
    plan = host.approve(root, total)
    cohort = Cohort(
        PART,
        tuple(sorted({str(r.unit) for r in rows})),
        tuple(sorted({str(r.block) for r in rows})),
        (root.matrix.content,),
        "known",
    )
    assert host.binding
    host.binding = replace(host.binding, cohort=cohort)
    proof = host.api.admit(plan.encode(), END)
    assert proof.refusal is None and proof.authority
    revision, receipt = next(host.api.history())
    admission = Admission(
        revision, receipt.encode(), plan.encode(), proof.encode(), proof.authority, cohort
    )
    controls = Controls(
        profile=profile,
        incomplete_units=(),
        annotation=None,
        exposures=tuple(Exposure(key=k, size=1.0) for k in keys),
        included_features=("gene",),
        minimum_cells=1,
    )
    live = Live(host, Snapshot(admission, controls, method))
    req = Request(
        version="design.fixture/1",
        source=live.snapshot.digest(),
        question=question(Selector(mode="all_cells", annotation=None, population=None)),
        formula=Formula(
            kind="paired" if paired else "independent",
            batch_levels=("x", "y") if batch else (),
            reference="control",
            incomplete="refuse",
            minimum_per_arm=2,
        ),
        normalization="fixed",
        dispersion="tagwise",
        test="wald",
        mode="exploratory",
        benchmark=None,
    )
    proposal = Table(
        columns=(
            "sample",
            "run_id",
            "arm",
            "gamma",
            "cells",
            "mouse_tag",
            "beta",
            "delta",
            "alpha",
            "total",
        ),
        rows=tuple(reversed(table)),
    )
    protocol = Protocol(
        aim=uid(413),
        requirements=(sha256(b"composition fixture").hexdigest(),),
        observation="sample",
        arm="arm",
        unit="mouse_tag",
        paired=paired,
        denominator="cells",
        other_totals=("total",),
        metadata=("run_id",),
        categories=tuple(
            Category(name=name, labels=(label,))
            for name, label in (("alpha", "A"), ("beta", "B"), ("delta", "D"), ("gamma", "C"))
        ),
        annotation=Annotation(column="state", labels=tuple(reversed(labels)), lineage="a" * 64),
        gaps=tuple(
            Gap(observation=k, population="delta", reason="MISSING_POPULATION") for k in keys
        ),
        sampling_evidence="b" * 64,
        retention_evidence="c" * 64,
    )
    identity = make(
        "MethodIdentity",
        method_id="donor_arcsine_wald",
        method_version="1",
        supported_assays=["rna"],
        environment_digest=ENV,
        implementation_digest=sha256(b"synthetic implementation").hexdigest(),
    )
    design = (
        "0" * 64
        if related or repeat or (incomplete and paired)
        else compile_design(CODEC, live, req.encode()).digest
    )
    reference = Reference(req.encode(), design, protocol, identity.raw, proposal.digest())
    return Trial(live, reference, proposal)


def refuse(host: Trial, raw: bytes, code: str) -> None:
    with pytest.raises(DesignRefusal, match=f"^{code}$") as err:
        compile_composition(CODEC, host, raw)
    assert err.value.condition and err.value.evidence == sha256(raw).hexdigest()
    assert len(list(host.live.host.api.history())) == 1
