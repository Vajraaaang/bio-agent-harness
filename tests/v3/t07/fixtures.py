"""Disposable T01/T03/T06 intake and externally held compiler facts."""

from dataclasses import dataclass, replace
from pathlib import Path
from struct import pack

from devharness.bio.estimands.design.inputs import (
    Admission,
    Annotation,
    Controls,
    Exposure,
    Formula,
    Profile,
    Request,
    Snapshot,
)
from devharness.bio.estimands.question import Question, Scope, Selector
from devharness.bio.measurement_v3.model import Node, Observation
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.codec import Refusal
from devharness.runtime.storage.admission import fingerprint

from ..contracts.make_vectors import uid
from ..t03.fixtures import END, PART, make
from ..t06.test_admission import ENV, Host, group, matrix


@dataclass
class Live:
    host: Host
    snapshot: Snapshot
    calls: int = 0
    stale: int = 0

    def resolve(self, key: str) -> Snapshot | None:
        self.calls += 1
        if self.calls == self.stale or key != self.snapshot.digest():
            return None
        source = self.snapshot.admission
        try:
            if type(source.revision) is not int or source.revision < 1:
                return None
            api = self.host.api
            item = next(api.history(source.revision - 1), None)
            if item is None or item[0] != source.revision or item[1].encode() != source.receipt:
                return None
            plan, proof = api.historical(source.revision)
            binding = self.host.resolve(plan.digest())
            if (
                plan.encode() != source.manifest
                or proof.encode() != source.proof
                or binding is None
                or source.cohort != binding.cohort
                or source.authority != fingerprint(binding)
            ):
                return None
            with api.pages(source.revision, plan.encode()):
                return self.snapshot
        except Refusal:
            return None


def facts(arms: tuple[str, str] = ("control", "active")) -> tuple[Profile, bytes]:
    m = make("MethodIdentity", supported_assays=["rna"], environment_digest=ENV)
    scope = Scope(
        study=uid(400),
        aim=uid(401),
        requirements=("d" * 64,),
        assay="rna",
        observations="bulk",
        unit_field="mouse_tag",
        namespace="genes",
        build="v1",
        layer="X",
        unit="UMI",
    )
    profile = Profile(
        scope=scope,
        arms=arms,
        cohort_id=uid(402),
        cohort_revision=1,
        identity_evidence="1" * 64,
        assignment_evidence="2" * 64,
        overlap_evidence="3" * 64,
        blind_evidence="4" * 64,
        implementation="5" * 64,
        method=m.digest,
        environment=ENV,
        min_per_arm=2,
        min_df=1,
        max_units=100,
        max_condition=1000.0,
    )
    return profile, m.raw


def question(selector: Selector | None = None) -> Question:
    return Question(
        question="How does expression differ by arm?",
        population="observed",
        unit_field="mouse_tag",
        exposure="arm",
        numerator="active",
        denominator="control",
        time=None,
        assumptions=("independent biological units", "fixed exposure"),
        selector=selector,
        target="log_rate_ratio",
        direction="two_sided",
    )


def data(
    host: Host, name: str, rows: tuple[Observation, ...], size: int, features: tuple[str, ...]
) -> Node:
    keys = tuple(r.key for r in reversed(rows))
    values = tuple(range(size, size * (len(features) + 1), size)) * len(rows)
    raw = pack(f"<{len(values) + 1}Q", len(rows), *values)
    return host.signed_matrix(name, raw, matrix(raw, keys, features[::-1])).model_copy(
        update=dict(metadata=rows, features=features)
    )


def experiment(
    tmp: Path,
    *,
    technical: str = "single",
    alias: bool = False,
    saturated: bool = False,
    paired: bool = False,
    missing: bool = False,
    permit: bool = False,
    related: bool = False,
    cells: bool = False,
    mask: int = 255,
    size: int = 1,
    features: tuple[str, ...] = ("a", "b"),
) -> tuple[Live, Request]:
    tmp.mkdir(exist_ok=True)
    host = Host(tmp)
    profile, method = facts()
    if cells:
        profile = profile.model_copy(
            update=dict(scope=profile.scope.model_copy(update=dict(observations="cells")))
        )
    result = []
    for i in range(8):
        for side in range(2 if paired else 1):
            active = (side == ((mask >> i) & 1)) if paired else i >= 4
            if missing and i == 7 and side == 1:
                continue
            k = f"obs{i}{side}" if paired else f"obs{i}"
            batch = None if paired else ("AB"[int(active) if alias else i % 2])
            if saturated:
                batch = "ABCDAEFG"[i]
            result.append(
                Observation(
                    key=k,
                    sample=k,
                    library="aggregate-" + k if cells else k,
                    aliquot=None,
                    specimen=k,
                    unit=uid(1000 + i),
                    block=uid(2000 + (0 if related else i)),
                    arm="active" if active else "control",
                    batch=batch,
                )
            )
    rows = tuple(result)
    roots = rows
    if technical != "single" or cells:
        roots = tuple(
            r.model_copy(
                update=dict(
                    key=f"{r.key}:{j}",
                    library=r.key if cells else f"{r.key}:{j}",
                    barcode=str(j) if cells else None,
                )
            )
            for r in rows
            for j in (0, 1)
        )
    parent = data(host, "root", roots, size, features)
    nodes: tuple[Node, ...] = (parent,)
    if technical == "sum" or cells:
        groups = tuple(
            group(r.key, ("root", r.key + ":0"), ("root", r.key + ":1")) for r in reversed(rows)
        )
        target = data(host, "sum", rows, 2 * size, features).model_copy(
            update=dict(
                operation="sum",
                kind="count_preserving_aggregate",
                parents=("root",),
                groups=groups,
                source=None,
                attestation=None,
            )
        )
        nodes = (parent, target)
    plan = host.approve(*nodes)
    cohort = Cohort(
        PART,
        tuple(uid(1000 + i) for i in range(8)),
        tuple(uid(2000 + i) for i in range(1 if related else 8)),
        (parent.matrix.content,),
        "known",
    )
    assert host.binding
    host.binding = replace(host.binding, cohort=cohort)
    proof = host.api.admit(plan.encode(), END)
    assert proof.refusal is None and proof.authority
    rev, receipt = next(host.api.history())
    admission = Admission(
        rev, receipt.encode(), plan.encode(), proof.encode(), proof.authority, cohort
    )
    annotation = None
    selector = None
    if cells:
        annotation = Annotation(
            column="category", labels=tuple((r.key, "alpha") for r in roots), lineage="f" * 64
        )
        selector = Selector(mode="selected", annotation="category", population="alpha")
    controls = Controls(
        profile=profile,
        incomplete_units=(uid(1007),) if permit else (),
        exposures=tuple(
            Exposure(key=r.key, size=float(i + 1)) for i, r in enumerate(nodes[-1].metadata)
        ),
        annotation=annotation,
        included_features=features,
        minimum_cells=2 if cells else 0,
    )
    snap = Snapshot(admission, controls, method)
    formula = Formula(
        kind="paired" if paired else "independent",
        batch_levels=tuple("ABCDEFG") if saturated else (() if paired else ("A", "B")),
        reference="control",
        incomplete="drop_incomplete" if permit else "refuse",
        minimum_per_arm=2,
    )
    req = Request(
        version="design.fixture/1",
        source=snap.digest(),
        question=question(selector),
        formula=formula,
        mode="exploratory",
        benchmark=None,
        normalization="fixed",
        dispersion="tagwise",
        test="wald",
    )
    return Live(host, snap), req
