"""Current host inputs. Only the T06 bio types and lower custody ports cross this boundary."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal, Protocol

from devharness.bio.estimands.evidence import AuditTrail, Builder, distinct
from devharness.bio.estimands.question import Question, Scope
from devharness.bio.measurement_v3.model import (
    Alignment,
    Frozen,
    Keys,
    Matrix,
    Node,
    Observation,
    Plan,
    align,
)
from devharness.bio.measurement_v3.verify import Audit, identity, topology
from devharness.custody.v3.authority.identity import Cohort, Registry
from devharness.custody.v3.codec import Codec, canonical, digest_key, require


def object_reference(wire: Builder, matrix: Matrix) -> str:
    """Reconstruct T06's typed orientation, format, content and length."""
    definition = canonical(["measurement.matrix/1", matrix.format, "observation-by-feature"])
    schema = wire.add(
        "FormatSchema",
        name=matrix.format,
        version="1",
        kind="binary",
        definition=wire.raw(definition),
        columns=[],
    )
    return wire.add(
        "ObjectReference",
        content_sha256=matrix.content,
        byte_length=matrix.size,
        media_type="application/octet-stream",
        format_schema=schema,
        tree_manifest=None,
    )


def signed_source(wire: Builder, node: Node) -> str:
    """Reproduce the T06 SignedSource link. The current host authenticates the signer."""
    require(node.attestation is not None and node.source is not None, "COUNT_ANCESTRY")
    assert node.attestation is not None
    attestation = wire.codec.decode(node.attestation.encode())
    statement = wire.add(
        "SourceAttestation",
        source=node.source,
        object=object_reference(wire, node.matrix),
        assay=node.assay,
        layer=node.matrix.layer,
        kind=node.kind,
    )
    require(
        attestation.name == "Attestation"
        and attestation.payload["purpose"] == "source"
        and attestation.payload["subject"] == statement,
        "COUNT_ANCESTRY",
    )
    return wire.add("SignedSource", statement=statement, attestation=attestation.digest)


class MeasurementProof(Frozen):
    """Closed read projection of T06 proof 3. Historical 1 and 2 cannot enter."""

    version: Literal["measurement.proof/3"]
    manifest: str
    authority: str
    audits: tuple[Audit, ...]
    alignments: tuple[Alignment, ...]
    signed_sources: Keys
    refusal: None
    clinical_release_allowed: Literal[False]


class Receipt(Frozen):
    version: Literal["measurement.receipt/1"]
    manifest: str
    manifest_length: int
    proof: str
    length: int
    refusal: None


@dataclass(frozen=True, slots=True)
class Admission:
    revision: int
    receipt: bytes
    manifest: bytes
    proof: bytes
    authority: str
    cohort: Cohort

    def root(self) -> str:
        return sha256(
            canonical(
                [
                    "t06-binding/1",
                    self.revision,
                    *[sha256(x).hexdigest() for x in (self.receipt, self.manifest, self.proof)],
                    self.authority,
                    self.cohort.wire(),
                ]
            )
        ).hexdigest()

    def read(self, codec: Codec, audit: AuditTrail) -> Plan:
        with audit.checking("T06 current accepted receipt, manifest, binding and proof revision 3"):
            receipt = Receipt.read(self.receipt)
            proof = MeasurementProof.read(self.proof)
            plan = Plan.read(self.manifest)
            require(
                type(self.revision) is int
                and self.revision > 0
                and receipt.length == len(self.proof)
                and receipt.manifest_length == len(self.manifest)
                and receipt.proof == proof.digest()
                and receipt.manifest == proof.manifest == plan.digest()
                and proof.authority == digest_key(self.authority),
                "INPUT_MISMATCH",
            )
        with audit.checking("all COUNT-1 ancestors and complete keyed permutations"):
            topology(plan)
            identity(plan, Registry(codec, (self.cohort,)).partition(plan.partition))
            require(proof.alignments == tuple(map(align, plan.nodes)), "KEY_MISMATCH")
            wire = Builder(codec)
            roots = [node for node in plan.nodes if node.operation == "root"]
            require(
                len(proof.audits) == len(plan.nodes)
                and proof.signed_sources == tuple(signed_source(wire, root) for root in roots),
                "COUNT_ANCESTRY",
            )
            for node, scan in zip(plan.nodes, proof.audits, strict=True):
                expected = (
                    "raw_integer_counts"
                    if node.operation == "root"
                    else ("count_preserving_aggregate")
                )
                require(
                    scan.compatible()
                    and scan.exact_storage
                    and not scan.transformed
                    and not scan.aliased
                    and scan.inspected == len(node.metadata) * len(node.features)
                    and node.kind == expected
                    and node.scale == "counts",
                    "COUNT_ANCESTRY",
                )
                # No unreviewed subset, attrition or length correction in this profile.
                require(node.operation != "subset" and node.lengths is None, "UNSUPPORTED_DESIGN")
        return plan


class Profile(Frozen):
    """Independent host constraints for the registered fixture implementation."""

    scope: Scope
    arms: tuple[str, str]
    cohort_id: str
    cohort_revision: int
    identity_evidence: str
    assignment_evidence: str | None
    overlap_evidence: str
    blind_evidence: str
    implementation: str
    method: str
    environment: str
    min_per_arm: int
    min_df: int
    max_units: int
    max_condition: float


class Formula(Frozen):
    kind: Literal["independent", "paired"]
    batch_levels: Keys
    reference: str
    incomplete: Literal["refuse", "drop_incomplete"]
    minimum_per_arm: int


class Benchmark(Frozen):
    """All candidate and setting digests refer to independent host records."""

    candidates: Keys
    settings: Keys
    score: Literal["absolute_error", "calibration_error"]
    maximum_error: float
    budget: str
    ties: Literal["no_winner"]
    failures: Literal["abstain"]
    exclusions: Literal["none"]


class Request(Frozen):
    version: Literal["design.fixture/1"]
    source: str
    question: Question
    formula: Formula
    normalization: Literal["fixed"]
    dispersion: Literal["tagwise"]
    test: Literal["wald"]
    mode: Literal["exploratory", "benchmark"]
    benchmark: Benchmark | None


class Exposure(Frozen):
    key: str
    size: float


class Annotation(Frozen):
    column: str
    labels: tuple[tuple[str, str], ...]
    lineage: str


class Controls(Frozen):
    """Outcome-independent facts supplied separately from the applicant."""

    profile: Profile
    incomplete_units: Keys
    exposures: tuple[Exposure, ...]
    annotation: Annotation | None
    included_features: Keys
    minimum_cells: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    admission: Admission
    controls: Controls
    method: bytes

    def digest(self) -> str:
        return sha256(
            canonical(
                [
                    "design.source/1",
                    self.admission.root(),
                    self.controls.digest(),
                    sha256(self.method).hexdigest(),
                ]
            )
        ).hexdigest()


class Source(Protocol):
    def resolve(self, key: str) -> Snapshot | None:
        """Only current T06 and T02 eligible software fixtures with authenticated controls."""
        ...


def measurement(plan: Plan, profile: Profile) -> None:
    scope = profile.scope
    node = plan.nodes[-1]
    require(
        plan.environment == profile.environment
        and (node.assay, node.matrix.layer, node.unit, node.namespace, node.build)
        == (scope.assay, scope.layer, scope.unit, scope.namespace, scope.build),
        "INPUT_MISMATCH",
    )


def membership(plan: Plan) -> dict[str, Keys]:
    """Recover original technical and cell keys from the exact admitted DAG."""
    leaves: dict[tuple[str, str], Keys] = {}
    for node in plan.nodes:
        if node.operation == "root":
            for k in node.matrix.observations:
                leaves[node.name, k] = (k,)
        else:
            require(
                tuple(g.output for g in node.groups) == node.matrix.observations, "KEY_MISMATCH"
            )
            for g in node.groups:
                group = tuple(
                    k for m in g.members for k in leaves.get((m.parent, m.observation), ())
                )
                distinct(group)
                leaves[node.name, g.output] = group
    target = plan.nodes[-1]
    result = {k: leaves[target.name, k] for k in target.matrix.observations}
    actual = [k for group in result.values() for k in group]
    expected = [k for n in plan.nodes if n.operation == "root" for k in n.matrix.observations]
    distinct(expected)
    require(sorted(actual) == sorted(expected), "KEY_MISMATCH")
    return result


def population(plan: Plan, controls: Controls, q: Question, groups: dict[str, Keys]) -> None:
    roots = [r for node in plan.nodes if node.operation == "root" for r in node.metadata]
    selector = q.selector
    annotation = controls.annotation
    if selector is None:
        require(
            all(r.barcode is None for r in roots)
            and annotation is None
            and controls.minimum_cells == 0,
            "DESIGN_MISMATCH",
        )
        return
    require(
        all(r.barcode is not None for r in roots)
        and plan.nodes[-1].operation == "sum"
        and controls.minimum_cells >= 1
        and all(len(keys) >= controls.minimum_cells for keys in groups.values()),
        "UNSUPPORTED_DESIGN",
    )
    if selector.mode == "all_cells":
        require(annotation is None, "DESIGN_MISMATCH")
        return
    require(annotation is not None and annotation.column == selector.annotation, "DESIGN_MISMATCH")
    assert annotation is not None
    digest_key(annotation.lineage)
    distinct([k for k, _ in annotation.labels])
    require(
        set(dict(annotation.labels)) == {r.key for r in roots}
        and all(label == selector.population for _, label in annotation.labels),
        "DESIGN_MISMATCH",
    )


def independent(rows: tuple[Observation, ...]) -> None:
    blocks: dict[str, str] = {}
    units: dict[str, str] = {}
    for row in rows:
        require(row.unit and row.block and not row.pool, "UNIT_UNVERIFIED")
        assert row.unit is not None and row.block is not None
        require(
            blocks.setdefault(row.block, row.unit) == row.unit
            and units.setdefault(row.unit, row.block) == row.block,
            "UNIT_UNVERIFIED",
        )
