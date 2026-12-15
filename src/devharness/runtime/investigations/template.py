"""Construct and replay one closed, non-expanding three-step fixture template."""

from dataclasses import dataclass, fields

from devharness.bio.estimands.design.blind import Preflight, checked, complete_family
from devharness.bio.estimands.evidence import Builder, Evidence, distinct
from devharness.bio.selection.policy import Registration
from devharness.custody.v3.checkpoints.model import Version
from devharness.custody.v3.codec import Codec, Record, canonical, require
from devharness.custody.v3.ledger import genesis


@dataclass(frozen=True, slots=True)
class Image:
    """Immutable fixture runtime bytes resolved and endorsed by the host, never filenames."""

    code: bytes
    handler: bytes
    adapter: bytes
    native: bytes
    reference: bytes
    lock: bytes
    interpreter: bytes
    image: bytes
    seed_policy: bytes

    def bind(self, wire: Builder) -> tuple[str, str, str]:
        keys = {}
        for field in fields(self):
            data = getattr(self, field.name)
            require(type(data) is bytes and 0 < len(data) <= 65536, "INPUT_MISMATCH")
            keys[field.name] = wire.artifact(field.name, data, "binary")
        implementation = wire.add(
            "Implementation",
            code=keys["code"],
            handler=keys["handler"],
            adapter=keys["adapter"],
            native_dependencies=[keys["native"]],
            reference_data=[keys["reference"]],
        )
        environment = wire.add(
            "Environment",
            os="software_fixture",
            architecture="portable",
            lock=keys["lock"],
            image=keys["image"],
            interpreter=keys["interpreter"],
            libraries=[keys["native"]],
            numerical_policy=wire.add("Tolerance", comparison="exact", absolute=0, relative=0),
        )
        randomization = wire.add(
            "Randomization", generator="none", stream="exact", seed_commitment=keys["seed_policy"]
        )
        return implementation, environment, randomization


@dataclass(frozen=True, slots=True)
class Scope:
    workflow: str
    branch: str
    checkpoint: str
    steps: tuple[str, str, str]
    roots: tuple[str, str]
    versions: tuple[Version, ...]
    revision: int
    operator: str
    worker: str
    verifier: str
    author: str
    reviewer: str
    # External fixture premise only. Cannot be resolved as a live qualification.
    premise: str
    valid_seconds: int


@dataclass(frozen=True, slots=True)
class Input:
    artifact: str
    obj: str
    content: bytes
    publication: str | None = None


@dataclass(frozen=True, slots=True)
class Frozen:
    plan: Record
    family: Record
    branch: Record
    admission: Record
    roots: tuple[Input, ...]
    steps: tuple[Record, ...]
    evidence: Evidence

    def record(self, key: str, name: str) -> Record:
        from devharness.custody.v3.codec import Refusal

        for record in self.evidence.records:
            if record.digest == key and record.name == name:
                return record
        raise Refusal("REFERENCE_MISSING")


def artifact(
    wire: Builder,
    identity: str,
    name: str,
    content: bytes,
    *,
    publication: str | None = None,
    parents: tuple[Input, ...] = (),
) -> Input:
    obj = wire.artifact(name, content)
    dependencies = sorted(
        wire.add("Dependency", parent=value.artifact, role="COMPUTE", revision=1)
        for value in parents
    )
    key = wire.add(
        "Artifact",
        id=identity,
        object=obj,
        source_class="software_fixture",
        privacy_class="public",
        measurement=None,
        observation_map=None,
        feature_map=None,
        cohort=None,
        training_lineage=None,
        parents=dependencies,
        producer_publication=publication,
    )
    return Input(key, obj, content)


def output_schema(wire: Builder, name: str) -> str:
    return wire.add(
        "FormatSchema",
        name=name,
        version="1",
        kind="json",
        columns=[],
        definition=wire.raw(canonical(["t07/1", name, "json", []])),
    )


def contracts(wire: Builder) -> tuple[str, tuple[str, ...]]:
    rule = wire.add(
        "DerivationRule", transformations=[], allowed_sources=["software_fixture"], measurement=None
    )
    outputs = tuple(
        wire.add(
            "OutputContract",
            port=p,
            schema=output_schema(wire, p),
            measurement=None,
            derivation=rule,
        )
        for p in ("roster", "units", "summary")
    )
    return rule, outputs


def budget(wire: Builder) -> str:
    # No compute is dispatched. Fixed tiny envelopes bound the synthetic checks.
    return wire.add(
        "ResourceBudget",
        max_cpu_seconds=540,
        max_memory_bytes=1 << 20,
        max_wall_seconds=540,
        max_storage_bytes=16 << 20,
        max_output_bytes=1 << 20,
        max_parallel_tasks=1,
        max_agent_turns=0,
        max_model_tokens=0,
        max_remote_cost_microunits=0,
        currency=None,
    )


def protocol(wire: Builder, implementation: str, method: str, parameters: str) -> str:
    """Single eligible fixture method, frozen before discovery. No score-based method switch."""

    def rule(value: str) -> str:
        return wire.add(
            "Rule",
            algorithm=implementation,
            parameters=parameters,
            outcome_access="blind",
            justification=wire.definition("fixed", value),
        )

    return wire.add(
        "SelectionProtocol",
        candidates=[method],
        settings=[parameters],
        scores=[rule("single candidate")],
        thresholds=rule("all checks"),
        exclusions=rule("none"),
        ties=rule("abstain"),
        budget=budget(wire),
        failures=wire.add("FailurePolicy", codes=["INVALID_RESULT"], action="abstain"),
    )


def pipeline(
    wire: Builder, scope: Scope, pre: Preflight, roots: tuple[Input, ...], image: Image
) -> tuple[Record, ...]:
    implementation, environment, randomization = image.bind(wire)
    method = checked(wire.codec, "MethodIdentity", pre.snapshot.method).payload
    impl = wire.records[implementation].payload
    rule, outputs = contracts(wire)
    e = pre.snapshot.enrollment
    require(
        method["environment_digest"] == environment
        and method["implementation_digest"] == e.profile.implementation == implementation
        and method["adapter_digest"] == impl["adapter"]
        and method["output_contracts"] == list(outputs)
        and method["input_contracts"]
        == [output_schema(wire, n) for n in ("descriptor", "decision")]
        and e.selection_protocol
        == protocol(wire, implementation, e.profile.method, pre.parameters),
        "SNAPSHOT_MISMATCH",
    )
    bindings = []
    for name, root in zip(("descriptor", "decision"), roots, strict=True):
        bindings.append(
            wire.add(
                "InputBinding",
                port=name,
                source="root_artifact",
                artifact_digest=root.artifact,
                predecessor_step=None,
                predecessor_port=None,
                required_schema=output_schema(wire, name),
                required_measurement=None,
                permitted_derivation=rule,
            )
        )
    steps = []
    for index, name in enumerate(("inspect", "aggregate", "summarize")):
        operation = wire.add(
            "Operation",
            name=name,
            implementation=implementation,
            handler=impl["handler"],
            adapter=impl["adapter"],
        )
        step = wire.add(
            "StepTemplate",
            id=scope.steps[index],
            operation=operation,
            dependencies=sorted(scope.steps[:index]),
            inputs=bindings[:2] if not index else bindings[2:],
            parameters=pre.parameters,
            output_contracts=[outputs[index]],
            environment=environment,
            randomization=randomization,
            resource_profile=wire.add(
                "ResourceProfile",
                cpus=1,
                memory_bytes=1 << 20,
                storage_bytes=1 << 20,
                wall_seconds=90,
                output_bytes=65536,
                verification_bytes=65536,
                cleanup_bytes=65536,
            ),
            retry_policy=wire.add(
                "RetryPolicy",
                mode="transient_only",
                max_attempts=2,
                initial_delay_seconds=1,
                backoff_factor=2,
            ),
            checkpoint_policy=wire.add(
                "CheckpointPolicy", mode="step", chunk_size=None, order=None
            ),
            failure_policy=wire.add("FailurePolicy", action="block", codes=["INVALID_RESULT"]),
        )
        steps.append(wire.records[step])
        if index < 2:
            port = wire.records[outputs[index]].payload
            bindings.append(
                wire.add(
                    "InputBinding",
                    port=port["port"],
                    source="predecessor_output",
                    artifact_digest=None,
                    predecessor_step=scope.steps[index],
                    predecessor_port=port["port"],
                    required_schema=port["schema"],
                    required_measurement=None,
                    permitted_derivation=rule,
                )
            )
    return tuple(steps)


def build(
    codec: Codec,
    scope: Scope,
    image: Image,
    pre: Preflight,
    registration: Registration,
    exposure: str,
    selection: str,
) -> Frozen:
    """Construct the only permitted workflow. Never import a proposed graph or fitted design."""
    distinct([scope.workflow, scope.branch, scope.checkpoint, *scope.steps, *scope.roots])
    wire = Builder(codec)
    e = pre.snapshot.enrollment
    method = checked(codec, "MethodIdentity", pre.snapshot.method).payload
    versions = wire.add(
        "DependencyVersions",
        domain_id=codec.context.privacy_domain_id,
        entries=[v.model_dump() for v in scope.versions],
    )
    require(
        [v.entity_id for v in scope.versions] == sorted({v.entity_id for v in scope.versions})
        and all(v.revision > 0 for v in scope.versions),
        "SNAPSHOT_MISMATCH",
    )
    descriptor = artifact(wire, scope.roots[0], "descriptor", pre.snapshot.object_commitment)
    # Bind the entire decision history and independent review premise into the plan.
    decision = artifact(
        wire,
        scope.roots[1],
        "decision",
        canonical(
            [
                "selection.fixture/1",
                registration.decision.digest,
                registration.manifest.digest,
                e.slot_id,
                exposure,
                selection,
                pre.digest,
                scope.worker,
                scope.verifier,
            ]
        ),
    )
    roots = (descriptor, decision)
    steps = pipeline(wire, scope, pre, roots, image)
    admitted = sorted(r.artifact for r in roots)
    admission = wire.add(
        "RootAdmission",
        artifacts=admitted,
        evidence=[e.profile.blind_evidence],
        operator_id=scope.operator,
        dependency_versions=versions,
    )
    study = e.profile.scope.study
    checkpoint = wire.add(
        "Checkpoint",
        id=scope.checkpoint,
        study_id=study,
        source_branch_id=scope.branch,
        retained_nodes=[],
        retained_artifacts=admitted,
        dependency_versions=versions,
        eligibility_evaluation=admission,
        event_prefix=genesis(codec).event,
    )
    reason = wire.add("Reason", category="scientific", explanation="blind fixture", evidence=[])
    branch = wire.add(
        "Branch",
        id=scope.branch,
        study_id=study,
        parent_branch_id=None,
        checkpoint=checkpoint,
        excluded_nodes=[],
        status="active",
        reason=reason,
    )
    workflow = wire.add(
        "WorkflowTemplate",
        id=scope.workflow,
        revision=scope.revision,
        study_id=study,
        branch_id=scope.branch,
        checkpoint=checkpoint,
        root_inputs=admitted,
        steps=[s.digest for s in steps],
        expansion_policy=None,
        budget=budget(wire),
    )
    plan = wire.add(
        "FrozenPlan",
        aim=pre.objective.aim,
        mode="confirmatory",
        workflow=workflow,
        design=pre.template.design,
        estimand=pre.objective.estimand,
        method=e.profile.method,
        implementation_snapshot=method["implementation_digest"],
        environment_snapshot=e.profile.environment,
        parameter_manifest=pre.parameters,
        testing_family=pre.family.key,
        qualification_scope=scope.premise,
        required_diagnostics=method["diagnostic_requirements"],
        selection_protocol=e.selection_protocol,
        disclosure_policy=wire.add(
            "DisclosurePolicy",
            recipients=[],
            opens_at=registration.manifest.payload["frozen_at"],
            duration_seconds=1,
            neutral_bytes=1,
        ),
        approval_policy=wire.add(
            "ApprovalPolicy",
            author=scope.author,
            reviewer=scope.reviewer,
            valid_seconds=scope.valid_seconds,
        ),
        dependency_versions=versions,
        authorization_intent_id=e.intent,
        revision=scope.revision,
    )
    record = wire.records[plan]
    return Frozen(
        record,
        complete_family(codec, pre, record.raw),
        wire.records[branch],
        wire.records[admission],
        roots,
        steps,
        wire.freeze(),
    )
