"""Finite, predictable discovery choices on authenticated public fixture inventories."""

from dataclasses import asdict, dataclass
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256

from devharness.bio.estimands.design.blind import Preflight, checked
from devharness.bio.estimands.evidence import Builder, Evidence, distinct
from devharness.bio.estimands.support import MAX_PAIRS
from devharness.custody.v3.authority.identity import Cohort, Registry
from devharness.custody.v3.codec import Codec, Record, Refusal, canonical, digest_key, require


@dataclass(frozen=True, slots=True)
class Influence:
    """One application site in the curator's exhaustive, domain-wide lineage DAG."""

    key: str
    partition: str
    fit: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    features: tuple[str, ...] = ()
    annotations: tuple[str, ...] = ()
    nuisance: tuple[str, ...] = ()
    split: bool = False
    diagnostic: bool = True

    def parents(self) -> tuple[str, ...]:
        return self.fit + self.labels + self.features + self.annotations + self.nuisance

    def fingerprint(self) -> str:
        fields = {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items()}
        return sha256(canonical(fields)).hexdigest()


def check_independence(
    codec: Codec, cohorts: tuple[Cohort, ...], lineage: tuple[Influence, ...], target: str
) -> dict[str, frozenset[str]]:
    """Derive complete influence before examining a selection or a requested slice."""
    registry = Registry(codec, cohorts)
    registry.partition(target)
    require(1 <= len(lineage) <= 4096, "INCOMPLETE_CLOSURE")
    distinct([n.key for n in lineage], "DUPLICATE_ID")
    nodes = {n.key: n for n in lineage}
    require(
        {n.partition for n in lineage} == {c.partition_id for c in cohorts}
        and all(set(n.parents()) <= nodes.keys() for n in lineage),
        "INCOMPLETE_CLOSURE",
    )
    graph = TopologicalSorter({n.key: n.parents() for n in lineage})
    closure: dict[str, frozenset[str]] = {}
    try:
        for key in graph.static_order():
            node = nodes[key]
            origins = frozenset([node.partition]).union(*(closure[p] for p in node.parents()))
            require(
                node.diagnostic is True
                and node.split is False
                and (target not in origins or (origins == {target} and not node.parents())),
                "EXPOSURE_UNSAFE",
            )
            closure[key] = origins
    except CycleError as exc:
        raise Refusal("CYCLE") from exc
    return closure


def check_resolution(pairs: int, allocation: int, count: int) -> None:
    """Exact integer comparison of 1/2^pairs with the first Holm threshold."""
    require(type(pairs) is int and 2 <= pairs <= MAX_PAIRS, "UNSUPPORTED_DESIGN")
    require(type(count) is int and count > 0, "FAMILY_MISMATCH")
    require(type(allocation) is int and 0 < allocation <= 50_000_000, "ALLOCATION_DENIED")
    require(5 * 10**9 * count <= (4 * allocation) << pairs, "RESOLUTION_UNATTAINABLE")


@dataclass(frozen=True, slots=True)
class Slot:
    id: str
    allocation: int
    partition: bytes
    discovery_key: str
    # Digest of each permitted T07 blind request in score order.
    alternatives: tuple[str, ...]


@dataclass(frozen=True, slots=True, repr=False)
class Program:
    id: str
    curator: str
    frozen_at: str
    scope: str
    algorithm: str
    total: int
    discovery: bytes
    cohorts: tuple[Cohort, ...]
    lineage: tuple[Influence, ...]
    slots: tuple[Slot, ...]

    def manifest(self, codec: Codec) -> Record:
        discovery = checked(codec, "Partition", self.discovery)
        protected = [checked(codec, "Partition", slot.partition) for slot in self.slots]
        return codec.make(
            "PartitionManifest",
            dict(
                discovery=[discovery.digest],
                protected=sorted(p.digest for p in protected),
                curator_id=self.curator,
                frozen_at=self.frozen_at,
            ),
        )

    def enrollment(self, codec: Codec, exposure: str) -> "Registration":
        """Construct the wire preregistration and its typed slots without plan back-edges."""
        require(1 <= len(self.slots) <= 16, "ALLOCATION_DENIED")
        require(type(self.total) is int and 0 < self.total <= 50_000_000, "ALLOCATION_DENIED")
        require(
            all(type(s.allocation) is int and s.allocation > 0 for s in self.slots)
            and sum(s.allocation for s in self.slots) <= self.total,
            "ALLOCATION_DENIED",
        )
        distinct([self.id, *(s.id for s in self.slots)], "DUPLICATE_ID")
        require(len(self.cohorts) == 1 + len(self.slots), "PARTITION_MISMATCH")
        manifest = self.manifest(codec)
        wire = Builder(codec)
        definitions = []
        slots = []
        for i, slot in enumerate(self.slots, 1):
            partition = checked(codec, "Partition", slot.partition)
            self.check_partition(codec, partition, i)
            target = self.cohorts[i].partition_id
            graph = check_independence(codec, self.cohorts, self.lineage, target)
            require(
                graph.get(slot.discovery_key) == frozenset([self.cohorts[0].partition_id]),
                "EXPOSURE_UNSAFE",
            )
            distinct(slot.alternatives, "SLOT_SCOPE")
            scope = wire.definition(
                "ordered discovery choices",
                [
                    slot.discovery_key,
                    [digest_key(d) for d in slot.alternatives],
                ],
            )
            definitions.append(
                dict(
                    id=slot.id,
                    ordinal=i,
                    allocation_ppb=slot.allocation,
                    partition=partition.digest,
                    scope=scope,
                )
            )
            slots.append(
                codec.make(
                    "TestingSlot",
                    dict(
                        id=slot.id,
                        ordinal=i,
                        program_id=self.id,
                        allocation_ppb=slot.allocation,
                        permitted_partition=partition.digest,
                        permitted_hypothesis_scope=scope,
                        state="available",
                    ),
                )
            )
        self.check_partition(codec, checked(codec, "Partition", self.discovery), 0)
        adaptations = wire.add(
            "Rule",
            algorithm=self.algorithm,
            parameters=wire.parameters({"slots": definitions}),
            outcome_access="discovery",
            justification=wire.definition("adaptation", "unique maximum of first score vector"),
        )
        stop = wire.add(
            "Rule",
            algorithm=self.algorithm,
            parameters=wire.parameters({"total": self.total}),
            outcome_access="blind",
            justification=wire.definition("stop", "tie, refusal, interruption or exhausted slots"),
        )
        policy = wire.add(
            "Rule",
            algorithm=self.algorithm,
            outcome_access="discovery",
            parameters=wire.parameters({"adaptation": adaptations, "stop": stop}),
            justification=self.scope,
        )
        preregistration = wire.add(
            "Preregistration",
            scope=self.scope,
            slots=definitions,
            policy=policy,
            signed_at=self.frozen_at,
        )
        decision = codec.make(
            "DecisionProgram",
            dict(
                id=self.id,
                identity_domain=codec.context.privacy_domain_id,
                scientific_scope=self.scope,
                preregistration=preregistration,
                allowed_adaptations=adaptations,
                stopping_policy=stop,
                total_alpha_ppb=self.total,
                ordered_slots=[s.id for s in self.slots],
                exposure_prefix=exposure,
            ),
        )
        # This private subject includes the restricted source hashes. Never show it to signers.
        subject = sha256(
            canonical(
                [
                    "selection.fixture/1",
                    decision.digest,
                    manifest.digest,
                    [c.wire() for c in self.cohorts],
                    [n.fingerprint() for n in self.lineage],
                ]
            )
        ).hexdigest()
        return Registration(decision, manifest, tuple(slots), subject, wire.freeze())

    def check_partition(self, codec: Codec, record: Record, index: int) -> None:
        body = record.payload
        require(
            body["id"] == self.cohorts[index].partition_id
            and body["source"] == "software_fixture"
            and body["prior_use"] == "known",
            "PARTITION_MISMATCH",
        )

    def selected(
        self,
        codec: Codec,
        closed: tuple[str, ...],
        scores: tuple[int, ...],
        exposed: set[str],
        pre: Preflight,
    ) -> Slot:
        require(
            len(closed) < len(self.slots)
            and closed == tuple(s.id for s in self.slots[: len(closed)]),
            "ALLOCATION_DENIED",
        )
        slot = self.slots[len(closed)]
        e = pre.snapshot.enrollment
        require(
            len(scores) == len(slot.alternatives)
            and scores
            and all(type(s) is int for s in scores)
            and scores.count(max(scores)) == 1,
            "DECISION_REQUIRED",
        )
        require(
            slot.alternatives[scores.index(max(scores))] == pre.request.digest()
            and slot.id == e.slot_id
            and slot.allocation == e.allocation_ppb,
            "SLOT_SCOPE",
        )
        require(e.partition not in exposed, "EXPOSURE_UNSAFE")
        cohort = self.cohorts[len(closed) + 1]
        require(
            e.partition == cohort.partition_id
            and e.partition_manifest == self.manifest(codec).digest
            and tuple(p.unit for p in e.pairs.pairs) == cohort.units
            and tuple(p.block for p in e.pairs.pairs) == cohort.relationships,
            "PARTITION_MISMATCH",
        )
        records = {r.digest: r for r in pre.evidence.records}
        compiled = records[records[pre.template.design].payload["cohort"]].payload
        registered = checked(codec, "Partition", slot.partition).payload
        require(
            compiled["unit_membership"] == registered["units"]
            and compiled["relatedness_map"] == registered["relatedness"]
            and compiled["overlap_evidence"] == registered["overlap"],
            "PARTITION_MISMATCH",
        )
        check_resolution(len(cohort.units), slot.allocation, len(pre.family.ordered))
        return slot


@dataclass(frozen=True, slots=True)
class Registration:
    decision: Record
    manifest: Record
    slots: tuple[Record, ...]
    subject: str
    evidence: Evidence
