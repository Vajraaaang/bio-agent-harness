"""Host-only fixture admission on the T01 domain writer. No publication or use grant."""

import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
from typing import Literal, Protocol

from devharness.bio.measurement_v3.blocks import Block, blocks
from devharness.bio.measurement_v3.errors import operational
from devharness.bio.measurement_v3.model import (
    CURRENT_PROOF,
    Alignment,
    Frozen,
    Matrix,
    Node,
    Plan,
    ProofVersion,
    align,
)
from devharness.bio.measurement_v3.verify import Audit, identity, reconstruct, scan, topology
from devharness.custody.v3.authority.identity import Cohort, Registry
from devharness.custody.v3.codec import (
    Codec,
    Record,
    Refusal,
    canonical,
    digest_key,
    require,
    timestamp,
)
from devharness.custody.v3.objects import Identity
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port

from .incidents import INCIDENTS, Incident, monitor
from .snapshot import Snapshots

RETAIN = "9999-12-31T23:59:59.999999Z"
STREAM = "measurement.fixture.v1"


@dataclass(frozen=True)
class Binding:
    """Independent host facts, never reconstructed from applicant labels."""

    manifest: str
    environment: str
    revision: str
    cohort: Cohort | None
    # Exact approved node digests, in plan order. None means unavailable.
    scales: tuple[str, ...] | None
    membership: tuple[str, ...] | None
    sources: tuple[bytes, ...]


class Curator(Protocol):
    def resolve(self, manifest: str) -> Binding | None: ...
    def current(self, binding: Binding) -> bool:
        """Fast local comparison of the complete frozen snapshot, including runtime."""
        ...


class Proof(Frozen):
    version: ProofVersion = CURRENT_PROOF
    manifest: str
    authority: str | None
    audits: tuple[Audit, ...]
    alignments: tuple[Alignment, ...]
    signed_sources: tuple[str, ...]
    refusal: str | None
    clinical_release_allowed: Literal[False] = False


class Receipt(Frozen):
    version: Literal["measurement.receipt/1"] = "measurement.receipt/1"
    manifest: str
    manifest_length: int
    proof: str
    length: int
    refusal: str | None


def reference(codec: Codec, matrix: Matrix) -> Record:
    definition = canonical(["measurement.matrix/1", matrix.format, "observation-by-feature"])
    schema = codec.make(
        "FormatSchema",
        dict(
            name=matrix.format,
            version="1",
            kind="binary",
            definition=sha256(definition).hexdigest(),
            columns=[],
        ),
    )
    return codec.make(
        "ObjectReference",
        dict(
            content_sha256=matrix.content,
            byte_length=matrix.size,
            media_type="application/octet-stream",
            format_schema=schema.digest,
            tree_manifest=None,
        ),
    )


def statement(codec: Codec, node: Node) -> Record:
    return codec.make(
        "SourceAttestation",
        dict(
            source=node.source,
            object=reference(codec, node.matrix).digest,
            assay=node.assay,
            layer=node.matrix.layer,
            kind=node.kind,
        ),
    )


def origin(policy: Port, node: Node, raw: bytes) -> str:
    codec = policy.trust.codec
    source = codec.decode(raw)
    require(
        node.attestation is not None
        and node.source == source.digest
        and source.name == "SourceRecord",
        "COUNT_ANCESTRY",
    )
    assert node.attestation is not None
    signed = policy.trust.verify(
        node.attestation.encode(), "Attestation", "curator", policy.clock()
    )
    subject = statement(codec, node)
    require(
        signed.payload["purpose"] == "source"
        and signed.payload["subject"] == subject.digest
        and signed.payload["actor_id"] != policy.principal.actor
        and source.payload["actor_id"] == signed.payload["actor_id"]
        and source.payload["original"] == subject.payload["object"]
        and source.payload["recorded_at"] <= policy.clock()
        and source.payload["source"] == "fixture"
        and source.payload["attribution"] == "observed",
        "COUNT_ANCESTRY",
    )
    return codec.make(
        "SignedSource", dict(statement=subject.digest, attestation=signed.digest)
    ).digest


def authorize(policy: Port, plan: Plan, binding: Binding, audits: list[Audit]) -> tuple[str, ...]:
    codec = policy.trust.codec
    require(digest_key(plan.environment) == binding.environment, "INPUT_MISMATCH")
    digest_key(binding.revision)
    require(binding.scales == tuple(n.digest() for n in plan.nodes), "COUNT_ANCESTRY")
    derived = tuple(n.digest() for n in plan.nodes if n.operation != "root")
    require(binding.membership == derived, "COUNT_ANCESTRY")
    roots = [n for n in plan.nodes if n.operation == "root"]
    require(len(binding.sources) == len(roots), "COUNT_ANCESTRY")
    for node, audit in zip(plan.nodes, audits, strict=True):
        expected = (
            "raw_integer_counts" if node.operation == "root" else "count_preserving_aggregate"
        )
        require(
            node.kind == expected and node.scale == "counts" and audit.count_storage(),
            "COUNT_ANCESTRY",
        )
    signed = tuple(origin(policy, n, s) for n, s in zip(roots, binding.sources, strict=True))
    cohort = binding.cohort
    if cohort is None:
        raise Refusal("UNIT_UNVERIFIED")
    identity(plan, Registry(codec, (cohort,)).partition(plan.partition))
    return signed


def inspect_matrix(files: Snapshots, matrix: Matrix, *, lengths: bool = False) -> Audit:
    with files.open(matrix.content, matrix.size) as file:
        return scan(file, matrix, lengths=lengths)


def require_length_storage(audit: Audit) -> None:
    require(
        audit.finite and audit.positive and not audit.transformed and not audit.aliased,
        "KEY_MISMATCH",
    )


def inspect_plan(policy: Port, files: Snapshots, plan: Plan, binding: Binding | None) -> Proof:
    ambient = sys.exception()
    audits: list[Audit] = []
    maps: list[Alignment] = []
    signed: tuple[str, ...] = ()
    reason = None

    def read(node: Node, index: int) -> Block:
        spec = node.matrix
        with files.open(spec.content, spec.size) as file:
            (block,) = blocks(file, spec, index, index + 1)
            return block

    try:
        require(0 < len(plan.nodes) <= 64, "RESOURCE_LIMIT")
        for node in plan.nodes:
            policy.trust.codec.validate("MeasurementKind", node.kind)
            maps.append(align(node))
            audits.append(inspect_matrix(files, node.matrix))
            if node.lengths:
                require_length_storage(inspect_matrix(files, node.lengths, lengths=True))
        topology(plan)
        if binding is None:
            raise Refusal("UNIT_UNVERIFIED")
        require(binding.manifest == plan.digest(), "INPUT_MISMATCH")
        signed = authorize(policy, plan, binding, audits)
        reconstruct(plan, read)
    except Refusal as exc:
        if operational(exc, ambient):
            raise RuntimeError("incomplete measurement inspection") from exc
        reason = str(exc)
    return Proof(
        manifest=plan.digest(),
        authority=fingerprint(binding),
        audits=tuple(audits),
        alignments=tuple(maps),
        signed_sources=signed,
        refusal=reason,
    )


def fingerprint(binding: Binding | None) -> str | None:
    if binding is None:
        return None
    return sha256(evidence(binding)).hexdigest()


def evidence(binding: Binding) -> bytes:
    fields = asdict(binding)
    fields["sources"] = [sha256(raw).hexdigest() for raw in binding.sources]
    return canonical(convert(fields))


def convert(value: object) -> object:
    if isinstance(value, tuple):
        return [convert(x) for x in value]
    if isinstance(value, dict):
        return {k: convert(v) for k, v in value.items()}
    return value


def live(policy: Port, plan: Plan, binding: Binding, curator: Curator) -> bool:
    if curator.current(binding) is not True:
        return False
    for node in plan.nodes:
        if node.attestation:
            fields = policy.trust.codec.decode(node.attestation.encode()).payload
            if not policy.trust.accepts(
                "curator", fields["public_key_id"], fields["actor_id"], policy.clock()
            ):
                return False
    return True


def preserve(store: Store, files: Snapshots, raw: bytes) -> None:
    key = sha256(raw).hexdigest()
    store.stage(BytesIO(raw), key, len(raw), retain_until=RETAIN)
    files.stamps[key] = store.objects.identity(key)


def retain(
    store: Store, files: Snapshots, binding: Binding | None, raw: bytes, proof: Proof
) -> None:
    # Re-stage verified streams one at a time. Store.stage extends the hold first,
    # then verifies bytes outside the writer without replacing existing content.
    for key, stamp in tuple(files.stamps.items()):
        with files.open(key, stamp[2]) as source:
            store.stage(source, key, stamp[2], retain_until=RETAIN)
    if binding is not None:
        for source_bytes in binding.sources:
            preserve(store, files, source_bytes)
        preserve(store, files, evidence(binding))
    preserve(store, files, raw)
    preserve(store, files, proof.encode())


def verify_inputs(files: Snapshots, plan: Plan, binding: Binding, proof: Proof) -> None:
    """Bind all retained originals to this pin, including dependencies of a derived target."""
    # Hash equality preserves the historical input, including declarations an
    # older reader missed. Reinspect each distinct annotated selection once per
    # pin, before either a page or an existing cache entry can be served.
    checked: dict[tuple[Matrix, bool], Audit] = {}
    for node, prior in zip(plan.nodes, proof.audits, strict=True):
        for matrix, lengths in ((node.matrix, False), (node.lengths, True)):
            if matrix is None:
                continue
            with files.open(matrix.content, matrix.size) as file:
                if matrix.format in ("u64", "f64"):
                    continue  # Native bytes have no embedded declarations.
                key = matrix, lengths
                if key not in checked:
                    checked[key] = scan(file, matrix, lengths=lengths)
                actual = checked[key]
                if lengths:
                    require_length_storage(actual)
                else:
                    require(actual == prior and actual.count_storage(), "COUNT_ANCESTRY")
    for raw in (evidence(binding), *binding.sources):
        with files.open(sha256(raw).hexdigest(), len(raw)):
            pass


type Read = Callable[[int, int], tuple[Block, ...]]


@dataclass(frozen=True)
class Session:
    """A pinned view for the host. Stamps are a copy for T10's final writer check."""

    plan: Plan
    proof: Proof
    binding: Binding
    read: Read
    stamps: dict[str, Identity]


class Admission:
    def __init__(self, store: Store, policy: Port, curator: Curator):
        require(
            store.authority is policy
            and store.codec is policy.trust.codec
            and policy.principal.mode == "public_only",
            "FORBIDDEN",
        )
        self.store = store
        self.policy = policy
        self.curator = curator

    def admit(self, raw: bytes, until: str) -> Proof:
        timestamp(until)
        plan = Plan.read(raw)
        store = self.store
        actor = self.policy.principal.actor
        key = plan.digest()
        require(self.policy.authorize(actor, "snapshot", key), "FORBIDDEN")
        with monitor(store, actor, key) as attempt:
            binding = self.curator.resolve(key)
            attempt.phase = "stage"
            with store.objects.pin():
                files = Snapshots(store.objects)
                store.stage(BytesIO(raw), key, len(raw), retain_until=until)
                attempt.phase = "inspect"
                proof = inspect_plan(self.policy, files, plan, binding)
                payload = proof.encode()
                attempt.phase = "retain"
                retain(store, files, binding, raw, proof)
                receipt = Receipt(
                    manifest=key,
                    manifest_length=len(raw),
                    proof=proof.digest(),
                    length=len(payload),
                    refusal=proof.refusal,
                )
                revision, _ = store.domain_read(STREAM)

                def current() -> bool:
                    return files.check() and (
                        proof.refusal is not None
                        or (
                            binding is not None
                            and live(self.policy, plan, binding, self.curator)
                            and self.policy.authorize(actor, "snapshot", key)
                        )
                    )

                attempt.phase = "commit"
                attempt.revision = revision + 1
                attempt.receipt = receipt.digest()
                store.domain_compare_exchange(
                    actor, STREAM, revision, receipt.encode(), guard=current
                )
                return proof

    def incidents(self, after: int = 0) -> Iterator[tuple[int, Incident]]:
        for revision, actor, raw in self.store.domain_history(INCIDENTS, after):
            require(actor == self.policy.principal.actor, "FORBIDDEN")
            yield revision, Incident.read(raw)

    def history(self, after: int = 0) -> Iterator[tuple[int, Receipt]]:
        for revision, actor, raw in self.store.domain_history(STREAM, after):
            require(actor == self.policy.principal.actor, "FORBIDDEN")
            yield revision, Receipt.read(raw)

    def _receipt(self, revision: int) -> Receipt:
        require(type(revision) is int and revision > 0, "STALE_REVISION")
        entry = next(self.history(revision - 1), None)
        if entry is None or entry[0] != revision:
            raise Refusal("STALE_REVISION")
        return entry[1]

    def _retained(self, files: Snapshots, record: Receipt) -> tuple[Plan, Proof]:
        with files.open(record.manifest, record.manifest_length) as file:
            plan = Plan.read(file.read(record.manifest_length))
        with files.open(record.proof, record.length) as file:
            proof = Proof.read(file.read(record.length))
        require(
            proof.manifest == record.manifest and proof.refusal == record.refusal,
            "INPUT_MISMATCH",
        )
        return plan, proof

    def historical(self, revision: int) -> tuple[Plan, Proof]:
        """Read committed evidence only. Never use this method for current authority."""
        record = self._receipt(revision)
        with self.store.objects.pin():
            return self._retained(Snapshots(self.store.objects), record)

    @contextmanager
    def pages(self, revision: int, raw: bytes) -> Iterator[Read]:
        """A bounded major-axis view, verified once per session. No inference authority."""
        with self.session(revision, Plan.read(raw).digest()) as current:
            yield current.read

    @contextmanager
    def session(
        self, revision: int, manifest: str, *, expected_proof: str | None = None
    ) -> Iterator[Session]:
        """Use one verified closure for direct pages, cache misses and cache hits."""
        record = self._receipt(revision)
        require(record.manifest == manifest, "INPUT_MISMATCH")
        if expected_proof is not None:
            require(record.proof == expected_proof and record.refusal is None, "COUNT_ANCESTRY")
        require(record.refusal is None, "INPUT_MISMATCH")
        require(
            self.policy.authorize(self.policy.principal.actor, "snapshot", manifest), "FORBIDDEN"
        )
        with self.store.objects.pin():
            files = Snapshots(self.store.objects)
            plan, proof = self._retained(files, record)
            require(
                proof.version == CURRENT_PROOF,
                "UNKNOWN_VERSION" if expected_proof is None else "COUNT_ANCESTRY",
            )
            require(
                len(proof.audits) == len(plan.nodes) > 0
                and all(audit.count_storage() for audit in proof.audits),
                "COUNT_ANCESTRY",
            )
            binding = self.curator.resolve(manifest)
            if binding is None or binding.manifest != manifest:
                raise Refusal("FORBIDDEN")
            require(proof.authority == fingerprint(binding), "INPUT_MISMATCH")
            spec = plan.nodes[-1].matrix

            def allowed() -> bool:
                return (
                    self.policy.authorize(self.policy.principal.actor, "snapshot", record.manifest)
                    and live(self.policy, plan, binding, self.curator)
                    and files.check()
                )

            require(allowed(), "FORBIDDEN")
            verify_inputs(files, plan, binding, proof)
            require(
                authorize(self.policy, plan, binding, list(proof.audits)) == proof.signed_sources,
                "COUNT_ANCESTRY",
            )
            with files.open(spec.content, spec.size) as file:

                def page(start: int, count: int) -> tuple[Block, ...]:
                    require(type(count) is int and 1 <= count <= 100 and type(start) is int)
                    require(not file.closed and allowed(), "FORBIDDEN")
                    result = tuple(blocks(file, spec, start, start + count))
                    require(allowed(), "FORBIDDEN")
                    return result

                require(allowed(), "FORBIDDEN")
                yield Session(plan, proof, binding, page, files.stamps.copy())
