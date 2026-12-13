"""Closed synthetic T00 input and test-only authority ports."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

from devharness.custody.v3.codec import Codec
from devharness.custody.v3.proofs import AnchorEvaluation, Evaluation
from devharness.custody.v3.store import Binding, Proposal, Store

from ..contracts.make_vectors import uid
from ..contracts.pipeline import Pipeline as ContractPipeline
from ..contracts.pipeline import check_commit, check_graph
from ..contracts.schema import STAMP, Record
from .proof_fixture import supply
from .test_codec import CONTEXT, PIN

STEPS = json.loads((Path(__file__).parents[1] / "contracts/workflow_cases.json").read_bytes())[
    "steps"
]
TOKEN = b"\x01" * 32
ACTOR = uid(51)
CODEC = Codec(CONTEXT, PIN)


class Pipeline(ContractPipeline):
    """Give T01 verification evidence an accountable synthetic source."""

    def add(self, kind_name: str, **changes: Any) -> str:
        if kind_name == "SourceRecord":
            changes.setdefault("actor_id", uid(97))
        return super().add(kind_name, **changes)


@dataclass
class Double:
    now: str = STAMP
    denied: str = ""
    witness: str = ""
    root: Path | None = None

    def owns(self, domain: str, root: Path) -> bool:
        if self.root is None:
            self.root = root
        return self.root == root and domain == uid(2)

    def authorize(self, actor: str, operation: str, subject: str) -> bool:
        return actor == ACTOR and operation != self.denied and len(subject) == 64

    def accepts(self, purpose: str, key: str, actor: str) -> bool:
        if purpose == "witness":
            return key == self.witness
        return purpose in ("author", "independent_reviewer") and actor in (uid(20), uid(22))

    def anchor_proof(self, request: AnchorEvaluation) -> bytes | None:
        return supply(request)

    def proofs(self, request: Evaluation) -> bytes | None:
        return supply(request)

    def clock(self) -> str:
        return self.now


def build() -> Pipeline:
    p = Pipeline(STEPS)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    commit, append = p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)
    check_commit(p, commit, append)
    return p


def ids(p: Pipeline) -> dict[str, str]:
    return {wire["schema_version"].split(":")[-2]: k for k, wire in p.wires.items()}


def proposal(p: Pipeline) -> Proposal:
    keys = ids(p)
    return Proposal(
        keys["AtomicCommit"],
        keys["WitnessAppend"],
        tuple(json.dumps(w).encode() for w in p.wires.values()),
    )


def binding(p: Pipeline) -> Binding:
    keys = ids(p)
    task = p.body(keys["Task"]) | {"state": "STAGING", "publication_id": None}
    attempt = p.body(keys["Attempt"]) | {"outcome": None, "ended_at": None, "resource_usage": None}
    lease = dict(
        attempt_id=attempt["id"],
        task_id=task["id"],
        revision=task["revision"],
        epoch=attempt["coordinator_epoch"],
        generation=task["generation"],
        worker_id=attempt["worker_id"],
        token_digest=attempt["lease_token_digest"],
        expires_at=attempt["lease_expires_at"],
        heartbeat=attempt["started_at"],
    )
    return Binding(
        CODEC.make("Task", task).raw,
        CODEC.make("Attempt", attempt).raw,
        CODEC.make("Lease", lease).raw,
        keys["Invocation"],
        CODEC.make("DependencyVersions", p.body(p.versions)).raw,
        1,
    )


def ready(
    root: Path, p: Pipeline, authority: Double, hook: Callable[[str], None] = lambda _: None
) -> Store:
    store = Store.create(root, CODEC, authority, hook=hook)
    store.bind(ACTOR, binding(p))
    for digest, data in p.raw.items():
        if digest != sha256(TOKEN).hexdigest():
            store.stage(
                BytesIO(data), digest, len(data), retain_until="2030-01-02T00:00:00.000000Z"
            )
    return store


def rewrite(p: Pipeline, kind: str, field: str, value: object, *, only: str | None = None) -> None:
    """Propagate one contradiction through every incoming edge in construction order."""
    mapping: dict[str, str] = {}
    for key, wire in list(p.wires.items()):
        name = wire["schema_version"].split(":")[-2]
        body: Record = wire["payload"].copy()
        if name == kind and (only is None or key == only):
            body[field] = value
        encoded = json.dumps(body)
        for old, new in mapping.items():
            encoded = encoded.replace(old, new)
        changed = p.add(name, **json.loads(encoded))
        if key != changed:
            mapping[key] = changed
    for old in mapping:
        del p.wires[old]
    check_graph(p.wires, p.raw)
