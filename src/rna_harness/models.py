"""Strict study facts and canonical, finite JSON shared by storage and callers."""

import json
import math
import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class Refusal(ValueError):
    """A rejected operation. Only the code is intended for callers."""


def require(test: object, code: str = "INVALID_SCHEMA") -> None:
    if not test:
        raise Refusal(code)


def digest_key(value: str) -> str:
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value))
    return value


def timestamp(value: str) -> str:
    try:
        require(type(value) is str and len(value) == 27)
        stamp = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
        require(stamp.isoformat(timespec="microseconds") + "Z" == value)
    except ValueError as exc:
        raise Refusal("INVALID_SCHEMA") from exc
    return value


def _pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    require(len(result) == len(items))
    return result


def _number(token: str) -> float:
    literal = Decimal(token)
    number = float(literal)
    require(math.isfinite(number) and (not number.is_integer() or literal == Decimal(str(number))))
    return number


def canonical(value: object) -> str:
    try:
        raw = json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=False
        )
        raw.encode("utf-8")  # Reject lone surrogates before handing text to SQLite.
        return raw
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise Refusal("INVALID_SCHEMA") from exc


def parse(raw: bytes) -> Any:
    """Keep integer tokens exact and reject duplicate keys and non-finite numbers."""
    require(type(raw) is bytes)
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_pairs,
            parse_float=_number,
            parse_constant=_number,
        )
        canonical(value)
        return value
    except (ValueError, InvalidOperation, RecursionError, OverflowError) as exc:
        raise Refusal("INVALID_SCHEMA") from exc


Text = Annotated[str, Field(min_length=1)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Revision = Annotated[int, Field(ge=0)]


class Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False, revalidate_instances="always"
    )


class Study(Model):
    study_id: Text
    objective: Text
    clinical_release_allowed: Literal[False] = False

    @field_validator("clinical_release_allowed", mode="before")
    @classmethod
    def only_false(cls, value: object) -> object:
        require(value is False)
        return value


class State(Study):
    head_seq: Revision
    head_hash: Digest
    metadata_rev: Revision
    created_at_utc: str
    updated_at_utc: str

    _timestamps = field_validator("created_at_utc", "updated_at_utc")(timestamp)


class Artifact(Model):
    digest: Digest
    kind: Text
    media_type: Text
    byte_size: Annotated[int, Field(ge=0)]
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class Dependency(Model):
    parent_id: Text
    role: Literal["INPUT", "METADATA", "DESIGN", "AGGREGATION", "FREEZE", "DERIVED", "EXPOSURE"]


class Run(Model):
    """A completed observation. Withdrawal is exclusively a ledger operation."""

    run_id: Text
    lane: Literal["exploratory_unverified", "governed_exploratory", "governed_confirmatory"]
    evidence_tier: Literal["exploratory_unverified", "L1_verified", "L2_compared", "L3_replicated"]
    status: Literal["succeeded", "failed", "abstained"]
    method: Text
    isolation: Literal["oci", "process_only"]
    metadata_rev: Revision
    dependencies: tuple[Dependency, ...]
    freeze_id: Text | None = None
    spec_digest: Digest | None = None
    output_digest: Digest | None = None
    env_provenance: dict[str, JsonValue]
    usage: dict[str, JsonValue]
    failure_reason: Text | None = None

    @model_validator(mode="after")
    def check_run(self) -> Self:
        unverified = self.lane == "exploratory_unverified"
        # Legacy inspections may also be unverified. Scripts must always be.
        require(self.method != "run_code" or unverified, "INVALID_LANE")
        require(unverified == (self.evidence_tier == "exploratory_unverified"), "INVALID_TIER")
        require(
            not unverified or any(d.role == "EXPOSURE" for d in self.dependencies),
            "EXPOSURE_REQUIRED",
        )
        require(
            (self.lane == "governed_confirmatory") == (self.freeze_id is not None), "INVALID_FREEZE"
        )
        require(self.status != "failed" or self.failure_reason, "FAILURE_REASON_REQUIRED")
        return self


class Governance(Model):
    record_id: Text
    kind: Literal["escalation", "freeze"]
    spec: Annotated[dict[str, JsonValue], Field(min_length=1)]


class Answer(Model):
    record_id: Text
    requested_at_rev: Revision
    text: Text


class PatchMetadata(Model):
    changed_node_id: Text
    digest: Digest
    reason: Text
    # An operator can register a new correction and apply it in one event.
    artifact: Artifact | None = None

    @model_validator(mode="after")
    def correction(self) -> Self:
        if self.artifact is not None:
            require(self.artifact.digest == self.digest and self.artifact.kind == "metadata")
        return self


class WorkerHandle(Model):
    supervisor_pid: Annotated[int, Field(gt=1)]
    supervisor_started_utc: str
    pid: Annotated[int, Field(gt=1)] | None = None
    started_utc: str | None = None
    container_owner: Digest | None = None

    _supervisor_clock = field_validator("supervisor_started_utc")(timestamp)

    @model_validator(mode="after")
    def worker_clock(self) -> Self:
        require((self.pid is None) == (self.started_utc is None))
        if self.started_utc is not None:
            timestamp(self.started_utc)
        return self


class JobSpec(Model):
    """Immutable execution inputs, stored once in the CAS, including retry policy inputs."""

    method: Text
    inputs: dict[Text, Digest]
    parameters: dict[str, JsonValue]
    dependencies: tuple[Dependency, ...] = ()
    isolation: Literal["process_only", "oci"] = "oci"
    image: Text | None = None
    quota_bytes: Annotated[int, Field(gt=0)] = 8 << 30
    cpus: Annotated[int, Field(gt=0)] = 2
    memory_mb: Annotated[int, Field(gt=0)] = 8192

    def lineage(self, digest: str) -> tuple[Dependency, ...]:
        if self.method == "run_code":
            return self.dependencies + tuple(
                Dependency(parent_id=d, role="EXPOSURE") for d in (*self.inputs.values(), digest)
            )
        return self.dependencies + tuple(
            Dependency(parent_id=d, role="INPUT") for d in self.inputs.values()
        )

    @model_validator(mode="after")
    def isolation_choice(self) -> Self:
        if self.method == "run_code":
            require(
                self.parameters.get("language") in ("python", "R")
                and isinstance(self.parameters.get("script"), str),
                "INVALID_SCRIPT",
            )
        if self.method in ("run_de", "aggregate_pseudobulk"):
            require(any(d.role == "METADATA" for d in self.dependencies), "METADATA_REQUIRED")
        if self.isolation == "oci":
            require(
                self.image
                and re.fullmatch(
                    r"(?:[a-zA-Z0-9][a-zA-Z0-9./:_-]*@)?sha256:[0-9a-f]{64}", self.image
                ),
                "IMAGE_DIGEST_REQUIRED",
            )
        else:
            require(self.image is None)
        return self


def validate_job_output(
    run: Mapping[str, Any], status: str, output: str | None, provenance: Mapping[str, Any]
) -> None:
    """The immutable environment names both the admitted job and its harvested files."""
    env = dict(provenance)
    digest = env.pop("environment_digest", None)
    files = env.get("outputs")
    if not isinstance(files, dict) or not output:
        raise Refusal("INVALID_PROVENANCE")
    require(
        run.get("worker_handle_json")
        and run.get("spec_digest")
        and all(
            env.get(k) == run.get(k)
            for k in ("run_id", "method", "lane", "freeze_id", "spec_digest", "isolation")
        )
        and digest == sha256(canonical(env).encode()).hexdigest(),
        "INVALID_PROVENANCE",
    )
    expected = (
        files.get("work/results.parquet")
        if status == "succeeded"
        else sha256(canonical(files).encode()).hexdigest()
    )
    require(output == expected, "INVALID_PROVENANCE")


class QueueRun(Model):
    run_id: Text
    lane: Literal["exploratory_unverified", "governed_exploratory", "governed_confirmatory"]
    method: Text
    isolation: Literal["oci", "process_only"]
    spec_digest: Digest
    dependencies: tuple[Dependency, ...]
    freeze_id: Text | None = None
    worker_handle: WorkerHandle

    @model_validator(mode="after")
    def admission(self) -> Self:
        require(self.worker_handle.pid is None and self.worker_handle.container_owner is None)
        unverified = self.lane == "exploratory_unverified"
        require(unverified == (self.method == "run_code"), "INVALID_LANE")
        if unverified:
            require(any(d.role == "EXPOSURE" for d in self.dependencies), "EXPOSURE_REQUIRED")
        require(
            (self.lane == "governed_confirmatory") == (self.freeze_id is not None), "INVALID_FREEZE"
        )
        return self


class DispatchRun(Model):
    run_id: Text
    worker_handle: WorkerHandle

    @model_validator(mode="after")
    def dispatched(self) -> Self:
        require(self.worker_handle.pid is not None)
        return self


class CompleteRun(Model):
    run_id: Text
    status: Literal["succeeded", "abstained", "failed", "needs_reconciliation"]
    usage: Annotated[dict[str, Revision], Field(min_length=1)]
    env_provenance: dict[str, JsonValue]
    output_digest: Digest | None = None
    failure_reason: Text | None = None

    @model_validator(mode="after")
    def outcome(self) -> Self:
        require(self.status != "succeeded" or self.output_digest, "MISSING_OUTPUT")
        require(
            self.status not in ("failed", "needs_reconciliation") or self.failure_reason,
            "FAILURE_REASON_REQUIRED",
        )
        return self


class ReconcileRun(Model):
    run_id: Text
    decision: Literal["mark_failed", "retry"]
    failure_reason: Text
    retry: QueueRun | None = None

    @model_validator(mode="after")
    def new_attempt(self) -> Self:
        require((self.decision == "retry") == (self.retry is not None))
        require(self.retry is None or self.retry.run_id != self.run_id)
        return self


type Change = (
    Artifact
    | Run
    | Governance
    | Answer
    | PatchMetadata
    | QueueRun
    | DispatchRun
    | CompleteRun
    | ReconcileRun
)


class Mutation(Model):
    actor: Text
    branch: Text = "main"
    expected_rev: Revision
    idempotency_key: Text
    change: Change

    @field_validator("expected_rev", mode="before")
    @classmethod
    def integer_revision(cls, value: object) -> object:
        require(type(value) is int, "INVALID_REVISION")
        return value
