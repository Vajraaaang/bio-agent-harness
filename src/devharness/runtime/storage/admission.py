"""Host-only fixture admission on the T01 domain writer. No publication or use grant."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
from typing import Literal, Protocol

from devharness.bio.measurement_v3.blocks import Block, blocks
from devharness.bio.measurement_v3.errors import operational
from devharness.bio.measurement_v3.model import Alignment, Frozen, Matrix, Node, Plan, align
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
    version: Literal["measurement.proof/1", "measurement.proof/2", "measurement.proof/3"] = (
        "measurement.proof/3"
    )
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
            node.kind == expected
            and node.scale == "counts"
            and audit.compatible()
            and audit.exact_storage
            and not audit.transformed
            and not audit.aliased,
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


def inspect_plan(policy: Port, files: Snapshots, plan: Plan, binding: Binding | None) -> Proof:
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
                lengths = inspect_matrix(files, node.lengths, lengths=True)
                require(
                    lengths.finite
                    and lengths.positive
                    and not lengths.transformed
                    and not lengths.aliased,
                    "KEY_MISMATCH",
                )
        topology(plan)
        if binding is None:
            raise Refusal("UNIT_UNVERIFIED")
        require(binding.manifest == plan.digest(), "INPUT_MISMATCH")
        signed = authorize(policy, plan, binding, audits)
        reconstruct(plan, read)
    except Refusal as exc:
        if operational(exc):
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

    def historical(self, revision: int) -> tuple[Plan, Proof]:
        """Read committed evidence only. Never use this method for current authority."""
        require(type(revision) is int and revision > 0, "STALE_REVISION")
        entry = next(self.history(revision - 1), None)
        if entry is None or entry[0] != revision:
            raise Refusal("STALE_REVISION")
        record = entry[1]
        with self.store.objects.pin():
            files = Snapshots(self.store.objects)
            with files.open(record.manifest, record.manifest_length) as file:
                plan = Plan.read(file.read(record.manifest_length))
            with files.open(record.proof, record.length) as file:
                proof = Proof.read(file.read(record.length))
            require(
                proof.manifest == record.manifest and proof.refusal == record.refusal,
                "INPUT_MISMATCH",
            )
            return plan, proof

    @contextmanager
    def pages(self, revision: int, raw: bytes) -> Iterator[Callable[[int, int], tuple[Block, ...]]]:
        """A bounded major-axis view, verified once per session. No inference authority."""
        plan = Plan.read(raw)
        receipt = next(self.history(revision - 1), None)
        require(receipt is not None and receipt[0] == revision, "STALE_REVISION")
        assert receipt is not None
        record = receipt[1]
        require(record.refusal is None and record.manifest == plan.digest(), "INPUT_MISMATCH")
        binding = self.curator.resolve(record.manifest)
        if binding is None or binding.manifest != record.manifest:
            raise Refusal("FORBIDDEN")
        spec = plan.nodes[-1].matrix
        with self.store.objects.pin():
            files = Snapshots(self.store.objects)
            with files.open(record.proof, record.length) as source:
                proof = Proof.read(source.read(record.length))
            require(proof.version == "measurement.proof/3", "UNKNOWN_VERSION")
            require(
                proof.authority == fingerprint(binding)
                and proof.refusal is None
                and proof.manifest == record.manifest,
                "INPUT_MISMATCH",
            )

            def allowed() -> bool:
                return (
                    self.policy.authorize(self.policy.principal.actor, "snapshot", record.manifest)
                    and live(self.policy, plan, binding, self.curator)
                    and files.check()
                )

            require(allowed(), "FORBIDDEN")
            with files.open(spec.content, spec.size) as file:

                def page(start: int, count: int) -> tuple[Block, ...]:
                    require(type(count) is int and 1 <= count <= 100 and type(start) is int)
                    require(not file.closed and allowed(), "FORBIDDEN")
                    result = tuple(blocks(file, spec, start, start + count))
                    require(allowed(), "FORBIDDEN")
                    return result

                yield page
