"""Exploration-only, exact column sums. There is no caller-supplied cache value."""

from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from struct import iter_unpack, pack
from typing import Literal

from devharness.bio.measurement_v3.blocks import Block
from devharness.bio.measurement_v3.model import Plan
from devharness.custody.v3.checkpoints.model import Digest, Message
from devharness.custody.v3.codec import canonical, require
from devharness.runtime.eligibility.service import Coordinator, encode

from .access import Access, Scope, Source
from .admission import RETAIN, Admission, Proof, fingerprint, live

STREAM = "offline.reductions.v1"


class Semantics(Message):
    """Host-pinned semantic records. Authorize the complete key against the trusted registry."""

    membership: Digest
    training: Digest
    method: Digest
    parameters: Digest
    environment: Digest
    randomization: Digest
    reproducibility: Digest


class Receipt(Message):
    version: Literal["offline.sum/1"] = "offline.sum/1"
    invocation: str
    origin: str
    key: Digest
    output: Digest
    clinical_release_allowed: Literal[False] = False


class Sums(Message):
    sums: tuple[int, ...]
    features: tuple[str, ...]
    hit: bool
    origin: str
    output: Digest


def reduce_blocks(read: Callable[[int, int], tuple[Block, ...]], plan: Plan, proof: Proof) -> bytes:
    """Use Python integer accumulation to detect overflow. Never densify sparse blocks."""
    spec = plan.nodes[-1].matrix
    totals = [0] * len(spec.features)
    major = len(spec.features) if proof.audits[-1].transposed else len(spec.observations)
    for start in range(0, major, 100):
        for block in read(start, min(100, major - start)):
            block.require_counts()
            if block.indices is None:
                for row in block.values:
                    for i, value in enumerate(row):
                        totals[i] += int(value)
            elif block.transposed:
                assert block.pointers is not None
                for i in range(block.stop - block.start):
                    lo, hi = block.pointers[i : i + 2]
                    totals[block.start + i] += sum(map(int, block.values[lo:hi]))
            else:
                for col, value in zip(block.indices, block.values, strict=True):
                    totals[int(col)] += int(value)
    require(all(0 <= v < 2**64 for v in totals), "INVALID_RESULT")
    return b"".join(pack("<Q", totals[i]) for i in proof.alignments[-1].expression_columns)


class Cache:
    def __init__(self, c: Coordinator, admission: Admission):
        require(
            c.store is admission.store and c.store.authority is admission.policy, "WRONG_DOMAIN"
        )
        self.c = c
        self.admission = admission

    def verify(self, access: Access) -> tuple[Plan, Proof]:
        source = access.source
        refs = source.counts
        require(refs is not None, "COUNT_ANCESTRY")
        assert refs is not None
        plan, proof = self.admission.historical(refs.revision)
        spec = plan.nodes[-1].matrix
        require(
            proof.version == "measurement.proof/3"
            and proof.refusal is None
            and plan.digest() == refs.manifest
            and proof.digest() == refs.proof
            and spec.content == source.content
            and spec.size == source.size,
            "COUNT_ANCESTRY",
        )
        files = access.files
        for node in plan.nodes:
            for matrix in (node.matrix, node.lengths):
                if matrix:
                    with files.open(matrix.content, matrix.size):
                        pass
        for key in (refs.manifest, refs.proof):
            files.stamps[key] = files.objects.verify(key, None)
        return plan, proof

    def reduce(self, scope: Scope, source: Source, settings: Semantics, invocation: str) -> Sums:
        access = Access(self.c, scope, source)
        access.codec.validate("I", invocation)
        settings = Semantics.model_validate(settings)
        with access.store.objects.pin():
            plan, proof = self.verify(access)
            refs = access.source.counts
            assert refs
            require(settings.environment == plan.environment, "INPUT_MISMATCH")
            binding = self.admission.curator.resolve(plan.digest())
            require(binding and proof.authority == fingerprint(binding), "COUNT_ANCESTRY")
            assert binding is not None
            for raw in binding.sources:
                key = sha256(raw).hexdigest()
                access.files.stamps[key] = access.files.objects.verify(key, len(raw))
            assert proof.authority is not None
            access.files.stamps[proof.authority] = access.files.objects.verify(
                proof.authority, None
            )
            key_record = access.codec.make(
                "CacheKey",
                dict(
                    inputs=[access.request.artifact],
                    objects=[access.source.object(access.codec).digest],
                    ancestry=access.decision.dependency_versions,
                    partitions=[plan.partition],
                    authorization=access.request.authorization_context,
                    mode="exploratory",
                    **settings.model_dump(),
                ),
            )
            closure = sorted(access.graph.ancestors({access.request.artifact}))
            key = sha256(
                canonical(
                    [
                        "offline.sum/1",
                        key_record.digest,
                        access.scope.model_dump(mode="json"),
                        [access.graph.assets[k].model_dump(mode="json") for k in closure],
                    ]
                )
            ).hexdigest()

            def valid() -> bool:
                return access.port.authorize(access.actor, "authorized", key) and live(
                    access.port, plan, binding, self.admission.curator
                )

            require(valid(), "FORBIDDEN")
            with self.admission.pages(refs.revision, plan.encode()) as read:
                return self._lookup(access, plan, proof, read, key, invocation, valid)

    def _lookup(
        self,
        access: Access,
        plan: Plan,
        proof: Proof,
        read: Callable[[int, int], tuple[Block, ...]],
        key: str,
        invocation: str,
        valid: Callable[[], bool],
    ) -> Sums:
        origin = None
        prior = None
        revision = 0
        for seq, who, raw in access.store.domain_history(STREAM):
            require(seq == revision + 1, "UNKNOWN_HISTORY")
            revision = seq
            record = Receipt.model_validate_json(raw)
            require(who == access.actor and raw == encode(record), "UNKNOWN_HISTORY")
            if record.invocation == invocation:
                require(prior is None and record.key == key, "KEY_CONFLICT")
                prior = record
            if record.key == key:
                if origin is None:
                    require(record.origin == record.invocation, "CACHE_INELIGIBLE")
                    origin = record
                require(
                    record.origin == origin.invocation and record.output == origin.output,
                    "CACHE_INELIGIBLE",
                )
        features = proof.alignments[-1].features
        if origin is None:
            result = reduce_blocks(read, plan, proof)
            output = sha256(result).hexdigest()
            access.store.stage(BytesIO(result), output, len(result), retain_until=RETAIN)
        else:
            output = origin.output
        with access.files.open(output, len(features) * 8) as file:
            data = file.read(len(features) * 8)
        receipt = Receipt(
            invocation=invocation,
            origin=origin.invocation if origin else invocation,
            key=key,
            output=output,
        )
        if prior is None:
            access.commit(STREAM, revision, encode(receipt), valid)
        else:
            require(receipt == prior, "KEY_CONFLICT")
        access.check()
        require(valid(), "FORBIDDEN")
        return Sums(
            sums=tuple(v for (v,) in iter_unpack("<Q", data)),
            features=features,
            hit=receipt.origin != invocation,
            origin=receipt.origin,
            output=output,
        )
