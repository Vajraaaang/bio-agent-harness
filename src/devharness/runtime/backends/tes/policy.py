"""Pinned operator authority for the one-step public mock. No provider configuration from jobs."""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from sys import version
from typing import Annotated

from pydantic import Field

from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.checkpoints.model import Message
from devharness.custody.v3.codec import Codec, Record, canonical, require, timestamp
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port, local
from devharness.runtime.backends import local as offline
from devharness.runtime.resources.budget import LOCK_TYPE, Host, Profile, digest
from devharness.runtime.workflows.template import Plan, Template, check_port, compile_plan

PROVIDER = "memory-fixture"
PROTOCOL = "devharness.tes.mock/1"
type Wire = Annotated[str, Field(min_length=1, max_length=4096)]


def identity() -> bytes:
    """Lock the installed mock, verifier, profile and fixture implementation, outside the writer."""
    root = Path(__file__).resolve().parents[2]
    names = [
        "backends/tes/" + name + ".py"
        for name in ("__init__", "batch", "journal", "mock", "policy", "verification")
    ] + ["publication/fixture.py", "resources/budget.py", "scheduling/service.py"]
    files: dict[str, str] = {}
    for name in names:
        with (root / name).open("rb") as stream:
            files[name] = file_digest(stream, "sha256").hexdigest()
    return sha256(canonical([PROTOCOL, version, files, offline.identity(Host())])).digest()


def decode(codec: Codec, wire: str, name: str) -> Record:
    record = codec.decode(wire.encode())
    require(record.name == name and record.raw == wire.encode(), "WRONG_DOMAIN")
    return record


class Permit(Message):
    grant: Wire
    approval: Wire
    ceiling: Wire


@dataclass(frozen=True, slots=True)
class TransferPolicy:
    """Install as the T03 Port decision on the trusted host, including on reopen.

    T10 pins the submission subject as its launch binding. T09 will thus recheck
    this operator approval *inside* both publication guards, even for direct calls.
    """

    trust: Trust
    clock: Callable[[], str]
    decision: Callable[[str, str, str], bool]
    spec: Template
    permit: Permit
    host: Host = Host()

    def subject(self, operation: str) -> str:
        return sha256(
            canonical(
                [PROTOCOL, operation, digest(self.spec), digest(self.permit), digest(self.host)]
            )
        ).hexdigest()

    def __call__(self, actor: str, verb: str, key: str) -> bool:
        if self.decision(actor, verb, key) is not True:
            return False
        if verb == "authorized" and key in (self.subject("submit"), self.subject("preflight")):
            self.verify(actor)
        return True

    def verify(self, actor: str) -> None:
        codec = self.trust.codec
        grant = decode(codec, self.permit.grant, "TransferGrant")
        approval = decode(codec, self.permit.approval, "Attestation")
        self.trust.verify(approval.raw, "Attestation", "operator", self.clock())
        a = approval.payload
        require(a["actor_id"] != actor, "ROLE_CONFLICT")
        require(a["purpose"] == "transfer" and a["subject"] == grant.digest, "FORBIDDEN")
        require(timestamp(self.clock()) < grant.payload["expires_at"], "EXPIRED")


def principal(store: Store, port: Port, actor: str) -> None:
    ctx = store.codec.context
    require(
        check_port(store) is port
        and local(port.principal, ctx.privacy_domain_id, ctx.workspace_mode, "service")
        and port.principal.actor == actor
        and port.owns(ctx.privacy_domain_id, store.objects.root),
        "PRIVATE_DENIED",
    )


def ceiling(codec: Codec, profile: Profile) -> Record:
    return codec.make(
        "ResourceBudget",
        dict(
            max_cpu_seconds=profile.cpus * profile.wall_seconds,
            max_memory_bytes=profile.memory_bytes,
            max_wall_seconds=profile.wall_seconds,
            max_storage_bytes=profile.disk,
            max_output_bytes=profile.output_bytes,
            max_parallel_tasks=1,
            max_agent_turns=0,
            max_model_tokens=0,
            max_remote_cost_microunits=profile.wall_seconds,
            currency="XTS",
        ),
    )


@dataclass(frozen=True, slots=True)
class Scope:
    plan: Plan
    profile: Profile
    budget: Record
    schema: str
    content: str


def validate(store: Store, policy: TransferPolicy) -> Scope:
    codec = store.codec
    spec = policy.spec
    require(len(canonical(spec.model_dump(mode="json"))) <= 320 * 1024)
    rows = {r.digest: r for r in (codec.decode(raw.encode()) for raw in spec.records)}
    require(
        all(
            r.payload["privacy_class"] == "public"
            and r.payload["source_class"] == "software_fixture"
            and not any(
                r.payload[k]
                for k in (
                    "measurement",
                    "training_lineage",
                    "cohort",
                    "observation_map",
                    "feature_map",
                )
            )
            for r in rows.values()
            if r.name == "Artifact"
        ),
        "PRIVATE_DENIED",
    )
    plan = compile_plan(store, spec)
    require(len(plan.steps) == len(plan.roots) == 1, "SCOPE_UNSUPPORTED")
    workflow = rows[plan.workflow].payload
    step = rows[workflow["steps"][0]].payload
    root = plan.roots[0]
    obj = rows[plan.objects[0]].payload
    lock = rows[rows[step["environment"]].payload["lock"]].payload
    require(
        len(step["inputs"]) == len(step["output_contracts"]) == 1
        and rows[step["operation"]].payload["name"] == "inspect"
        and obj["media_type"] == "application/octet-stream"
        and obj["tree_manifest"] is None
        and rows[obj["format_schema"]].payload["kind"] == "binary"
        and rows[obj["format_schema"]].payload["name"] == "fixture-byte"
        and rows[obj["format_schema"]].payload["version"] == "1"
        and rows[step["output_contracts"][0]].payload["schema"] == obj["format_schema"]
        and lock["media_type"] == LOCK_TYPE
        and lock["byte_length"] == 32
        and lock["content_sha256"] == sha256(identity()).hexdigest(),
        "SCOPE_UNSUPPORTED",
    )
    permit = policy.permit
    grant = decode(codec, permit.grant, "TransferGrant").payload
    require(
        grant["dataset"] == root
        and grant["transfer"] == plan.objects[0]
        and grant["operation"] == step["operation"]
        and grant["destination"] == PROVIDER
        and grant["profile"] == step["resource_profile"],
        "SCOPE_CHANGED",
    )
    profile = Profile.model_validate(rows[step["resource_profile"]].payload)
    cap = ceiling(codec, profile)
    budget = rows[workflow["budget"]]
    require(
        grant["ceiling"] == cap.digest
        and decode(codec, permit.ceiling, "ResourceBudget") == cap
        and budget.payload["currency"] == "XTS"
        and profile.wall_seconds <= budget.payload["max_remote_cost_microunits"],
        "BUDGET_EXCEEDED",
    )
    return Scope(plan, profile, budget, obj["format_schema"], obj["content_sha256"])
