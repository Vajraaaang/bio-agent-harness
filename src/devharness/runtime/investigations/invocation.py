"""Internal fake-worker port. No path resolution, scientific operation or disclosure."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from devharness.bio.estimands.design.blind import checked
from devharness.bio.estimands.evidence import Builder
from devharness.custody.v3.codec import Codec, Fields, Record, canonical, require

from .approval import Permission, Validated
from .template import Image, Input, artifact, output_schema


@dataclass(frozen=True, slots=True, repr=False)
class Job:
    invocation: Record
    attempt: Record
    inputs: tuple[Input, ...]
    image: Image
    roster: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True, slots=True, repr=False)
class Result:
    """Independently observed fixture bytes, never a scientific result."""

    job: Job
    content: bytes


def resolve(codec: Codec, case: Validated, state: Fields, step: str) -> tuple[Input, ...]:
    """Walk only the authenticated winners in publication order. No caller-supplied port map."""
    frozen = case.frozen
    index = len(state["winners"])
    require(
        index < len(frozen.steps) and frozen.steps[index].payload["id"] == step, "PORT_MISMATCH"
    )
    if index == 0:
        return frozen.roots
    bindings = frozen.steps[index].payload["inputs"]
    require(len(bindings) == index, "PORT_MISMATCH")
    result = []
    for j, (binding, entry) in enumerate(zip(bindings, state["winners"], strict=True)):
        b = frozen.record(binding, "InputBinding").payload
        pub = checked(codec, "Publication", entry["publication"].encode())
        invocation = checked(codec, "Invocation", entry["invocation"].encode())
        manifest = checked(codec, "OutputManifest", entry["manifest"].encode())
        output = manifest.payload["outputs"][0]
        contract = frozen.record(
            frozen.steps[j].payload["output_contracts"][0], "OutputContract"
        ).payload
        require(
            pub.payload["invocation"] == invocation.digest
            and invocation.payload["plan"] == frozen.plan.digest
            and invocation.payload["workflow_step_id"]
            == b["predecessor_step"]
            == frozen.steps[j].payload["id"]
            and manifest.digest == pub.payload["outputs"]
            and manifest.payload["publication_id"] == pub.payload["id"]
            and contract["port"] == output["port"] == b["predecessor_port"]
            and b["permitted_derivation"] == contract["derivation"]
            and b["required_schema"] == contract["schema"],
            "PORT_MISMATCH",
        )
        value = entry["content"].encode()
        record = checked(codec, "Artifact", entry["artifact"].encode())
        obj = checked(codec, "ObjectReference", entry["object"].encode())
        require(
            record.digest == output["artifact"]
            and record.payload["producer_publication"] == pub.payload["id"]
            and record.payload["object"] == output["object"] == obj.digest
            and obj.payload["format_schema"] == contract["schema"]
            and obj.payload["content_sha256"] == sha256(value).hexdigest()
            and obj.payload["byte_length"] == len(value),
            "INPUT_MISMATCH",
        )
        result.append(Input(record.digest, obj.digest, value, pub.digest))
    return tuple(result)


def invocation(
    codec: Codec, case: Validated, step: str, inputs: tuple[Input, ...], permission: Permission
) -> Record:
    plan = case.frozen.plan
    return codec.make(
        "Invocation",
        dict(
            plan=plan.digest,
            workflow_step_id=step,
            resolved_input_artifacts=[i.artifact for i in inputs],
            resolved_input_objects=[i.obj for i in inputs],
            resolved_parent_publications=[i.publication for i in inputs if i.publication],
            environment=plan.payload["environment_snapshot"],
            parameters=plan.payload["parameter_manifest"],
            dependency_versions=plan.payload["dependency_versions"],
            eligibility_proof=permission.proof.digest,
        ),
    )


def winner(
    codec: Codec,
    case: Validated,
    job: Job,
    content: bytes,
    index: int,
    realization: str | None,
    now: str,
    proof: Record,
) -> Fields:
    """Verify a complete blind roster projection against the independently compiled enrollment."""
    wire = Builder(codec)
    pairs = case.pre.snapshot.enrollment.pairs.pairs
    values = ([[p.unit, p.first, p.second] for p in pairs], [p.unit for p in pairs], len(pairs))
    require(type(content) is bytes and content == canonical(values[index]), "INVALID_RESULT")
    step = case.frozen.steps[index]
    contract = case.frozen.record(step.payload["output_contracts"][0], "OutputContract").payload
    name = contract["port"]
    publication = str(uuid4())
    out = artifact(wire, str(uuid4()), name, content, publication=publication, parents=job.inputs)
    require(output_schema(wire, name) == contract["schema"], "PORT_MISMATCH")
    usage = wire.add(
        "Usage",
        cpu_seconds=0,
        peak_memory_bytes=0,
        wall_seconds=0,
        storage_bytes=len(content),
        output_bytes=len(content),
        parallel_tasks=1,
        agent_turns=0,
        model_tokens=0,
        remote_cost_microunits=0,
        currency=None,
    )
    attempt = wire.add(
        "Attempt",
        **(job.attempt.payload | dict(ended_at=now, outcome="succeeded", resource_usage=usage)),
    )
    manifest = wire.add(
        "OutputManifest",
        publication_id=publication,
        outputs=[dict(port=name, object=out.obj, artifact=out.artifact)],
        diagnostics=wire.add("Diagnostics", evidence=[], warnings=[]),
    )
    inputs = job.invocation.payload
    consumed = wire.artifact("ordered fixture inputs", canonical(inputs["resolved_input_objects"]))
    binding = wire.add(
        "ExecutionBinding",
        invocation=job.invocation.digest,
        attempt=attempt,
        realization=realization,
        ordered_inputs=inputs["resolved_input_artifacts"],
        consumed=consumed,
        environment=inputs["environment"],
        verifier=case.trial.scope.verifier,
    )
    check = wire.add(
        "Verification",
        invocation=job.invocation.digest,
        attempt=attempt,
        outputs=manifest,
        input_objects=inputs["resolved_input_objects"],
        verifier=case.trial.scope.verifier,
        checks=[case.pre.snapshot.enrollment.profile.blind_evidence],
        binding=binding,
    )
    pub = wire.add(
        "Publication",
        id=publication,
        task_id=job.attempt.payload["task_id"],
        task_revision=job.attempt.payload["task_revision"],
        attempt=attempt,
        invocation=job.invocation.digest,
        outputs=manifest,
        realization=realization,
        verification=check,
        evidence=proof.digest,
        committed_at=now,
    )
    return dict(
        publication=wire.records[pub].raw.decode(),
        invocation=job.invocation.raw.decode(),
        manifest=wire.records[manifest].raw.decode(),
        artifact=wire.records[out.artifact].raw.decode(),
        object=wire.records[out.obj].raw.decode(),
        content=content.decode(),
        proof=proof.raw.decode(),
        evidence=[
            r.raw.decode()
            for r in wire.records.values()
            if r.digest not in (manifest, out.artifact, out.obj, pub)
        ],
    )
