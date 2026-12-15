"""Pre-result fixture manifest, using T07's separate selection port and T00 wire types."""

from dataclasses import dataclass
from hashlib import sha256

from devharness.bio.estimands.design.inputs import Benchmark, Profile, Request
from devharness.bio.estimands.design.records import method, rule, selection
from devharness.bio.estimands.evidence import Builder, Evidence
from devharness.bio.measurement_v3.model import Keys
from devharness.custody.v3.codec import MAX_RECORD, Codec, canonical, digest_key, require
from devharness.custody.v3.graph import MAX_METADATA

from .inputs import ALGORITHMS, TOL, Algorithm, Host, Study, current

MAX_ERROR = 0.25
MIN_RETENTION = 0.5


@dataclass(frozen=True, slots=True)
class Strategy:
    algorithm: Algorithm
    identity: str
    implementation: str
    settings: str


@dataclass(frozen=True, slots=True)
class Freeze:
    digest: str
    protocol: str
    strategies: tuple[Strategy, ...]
    evidence: Evidence
    output_limit: int


def _strategy(
    wire: Builder, study: Study, profile: Profile, algorithm: Algorithm, identity: str
) -> Strategy:
    record = wire.codec.decode(identity.encode())
    spec = record.payload
    require(
        record.name == "MethodIdentity"
        and spec["method_id"] == "t12d." + algorithm
        and spec["method_version"] == "1",
        "INVALID_PROCEDURE",
    )
    registered = profile.model_copy(
        update=dict(method=record.digest, implementation=spec["implementation_digest"])
    )
    method(wire, registered, identity.encode())
    wire.add("MethodIdentity", **spec)
    transform = wire.add(
        "Transformation",
        algorithm="integrate" if algorithm != "unintegrated" else "identity",
        implementation=registered.implementation,
        parameters=wire.parameters({"algorithm": algorithm, "fit": study.fit}),
    )
    options = wire.add(
        "IntegrationOptions",
        transform=transform,
        conservation=rule(wire, registered, "perfect_held_out_recall", True),
        mixing=rule(wire, registered, "max_conditional_batch_distance_over_gap", MAX_ERROR),
        stability=rule(wire, registered, "all_training_donor_deletions", True),
        collapse=rule(wire, registered, "minimum_pairwise_retention", MIN_RETENTION),
    )
    collection = Request.read(study.panels[0].request.encode()).question.time
    trajectory = wire.add(
        "TrajectoryOptions",
        ordering=rule(wire, registered, "project_onto_training_centroids", list(study.states)),
        collection_reference=wire.add("Axis", keys=[] if collection is None else [collection]),
        association_only=True,
    )
    settings = wire.parameters(
        {
            "normalization": study.normalization,
            "trajectory_options": trajectory,
            "states": list(study.states),
            "program": study.program.model_dump(mode="json"),
            "numerical_tolerance": TOL,
            "embedding": "top_two_variable_coordinates",
            "annotation": "nearest_training_centroid",
            "missing_state": "abstain",
        },
        options=options,
    )
    return Strategy(algorithm, record.digest, registered.implementation, settings)


def register(wire: Builder, study: Study, host: Host) -> Freeze:
    """Freeze before the adapter reads counts. The host owns this roster, budget and scope."""
    digest_key(study.compatibility)
    key = Request.read(study.panels[0].request.encode()).source
    snapshot = host.resolve(key)
    require(snapshot and snapshot.digest() == key, "INPUT_MISMATCH")
    assert snapshot is not None
    profile = snapshot.controls.profile
    strategies = tuple(
        _strategy(wire, study, profile, a, identity)
        for a, identity in zip(ALGORITHMS, study.methods, strict=True)
    )
    budget = wire.codec.decode(study.budget.encode())
    require(
        budget.name == "ResourceBudget"
        and budget.raw == study.budget.encode()
        and budget.payload["max_remote_cost_microunits"] == 0
        and budget.payload["currency"] is None
        and budget.payload["max_memory_bytes"] >= 512 * 2**20
        and budget.payload["max_storage_bytes"] >= MAX_METADATA
        and all(
            budget.payload[k] > 0
            for k in (
                "max_output_bytes",
                "max_wall_seconds",
                "max_parallel_tasks",
                "max_cpu_seconds",
            )
        ),
        "RESOURCE_LIMIT",
    )
    wire.add("ResourceBudget", **budget.payload)
    settings: Keys = tuple(s.settings for s in strategies)
    benchmark = Benchmark(
        candidates=tuple(s.identity for s in strategies),
        settings=settings,
        score="absolute_error",
        maximum_error=MAX_ERROR,
        budget=budget.digest,
        ties="no_winner",
        failures="abstain",
        exclusions="none",
    )
    base = strategies[0]
    selector = profile.model_copy(
        update=dict(method=base.identity, implementation=base.implementation)
    )
    protocol = selection(wire, selector, benchmark, settings[0])
    raw = canonical(["representations.freeze/1", study.digest(), protocol])
    current(host, study)
    cap = min(MAX_RECORD, budget.payload["max_output_bytes"])
    return Freeze(sha256(raw).hexdigest(), protocol, strategies, wire.freeze(), cap)


def freeze(codec: Codec, host: Host) -> Freeze:
    wire = Builder(codec)
    return register(wire, Study.read(host.current()), host)
