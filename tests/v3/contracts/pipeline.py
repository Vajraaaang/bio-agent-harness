"""Fixture builder and independent relation checks. No processing, stores or execution."""

from __future__ import annotations

from collections.abc import Iterator
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from typing import Any

from .codec import digest, envelope, urn, verify
from .make_vectors import Corpus, uid
from .schema import CATALOG, STAMP, Record, example, validate, validate_envelope


def links(name: str, body: Record) -> Iterator[tuple[str, str]]:
    """Visit typed and byte references, including those in inline table rows."""
    for field, spelling in CATALOG["records"][name]["fields"].items():
        if body[field] is None:
            continue
        code = spelling.strip("+[]{}?")
        values = body[field] if spelling.startswith(("+", "[", "{")) else [body[field]]
        for value in values:
            if code.startswith(("@", "!")):
                yield code, value
            elif code in CATALOG["records"]:
                yield from links(code, value)


def check_graph(wires: dict[str, Record], raw: dict[str, bytes]) -> None:
    """Complete fixture-local closure, no implicit lookups or cross-context edges."""
    graph: dict[str, set[str]] = {}
    for key, wire in wires.items():
        validate_envelope(wire)
        name = wire["schema_version"].split(":")[-2]
        body = wire["payload"]
        if key != digest(name, wire):
            raise ValueError("INPUT_MISMATCH")
        if wire != envelope(name, body):
            raise ValueError("WRONG_DOMAIN")
        graph[key] = set()
        for target, identity in links(name, body):
            if target.startswith("!"):
                if identity not in raw or sha256(raw[identity]).hexdigest() != identity:
                    raise ValueError("INPUT_MISMATCH")
                if name == "ObjectReference" and len(raw[identity]) != body["byte_length"]:
                    raise ValueError("INPUT_MISMATCH")
                continue
            if identity not in wires:
                raise ValueError("REFERENCE_MISSING")
            if wires[identity]["schema_version"] not in {urn(n) for n in target[1:].split("|")}:
                raise ValueError("WRONG_DOMAIN")
            graph[key].add(identity)
    tuple(TopologicalSorter(graph).static_order())


class Pipeline:
    """Three non-analytical software fixture steps, with a single port on each side."""

    def __init__(self, steps: list[Record]) -> None:
        self.wires: dict[str, Record] = {}
        self.raw: dict[str, bytes] = {}
        self.defaults: dict[str, str] = {}
        self.outputs: list[str] = []
        self.winners: dict[str, str] = {}
        self.eligible: set[str] = set()
        self.revoked: set[str] = set()
        self.signers: dict[str, tuple[str, str]] = {}
        self.versions = self.add(
            "DependencyVersions", domain_id=uid(2), entries=[dict(entity_id=uid(8), revision=1)]
        )
        self.defaults["DependencyVersions"] = self.versions
        self.format = self.add("FormatSchema", name="fixture-byte", version="1")
        self.defaults["FormatSchema"] = self.format
        self.defaults["Principal"] = self.add(
            "Principal", id=uid(20), role="author", domain_id=uid(2)
        )
        self.defaults["Evidence"] = self.add("Evidence", verified_by=uid(99))
        self.defaults["Estimand"] = self.add(
            "Estimand",
            numerator="active",
            denominator="reference",
            direction="unspecified",
            outcome_scale="fixture units",
        )
        self.defaults["Contrast"] = self.add(
            "Contrast", numerator="active", denominator="reference"
        )
        self.defaults["Axis"] = self.add("Axis", keys=["x"])
        self.defaults["ObservationMap"] = self.add("ObservationMap", permutation=[0])
        self.defaults["MeasurementRequirements"] = self.add(
            "MeasurementRequirements", kinds=["unknown"], count_only=False
        )
        self.defaults["EligibilityPredicate"] = self.add(
            "EligibilityPredicate", sources=["software_fixture"]
        )
        self.defaults["ResourceBudget"] = self.add(
            "ResourceBudget",
            max_cpu_seconds=30,
            max_wall_seconds=30,
            max_output_bytes=32,
            max_storage_bytes=128,
            max_memory_bytes=1024,
        )
        self.root = self.artifact(0, None, [])
        self.eligible.add(self.root)
        admission = self.add("RootAdmission", artifacts=[self.root], operator_id=uid(50))
        self.prefix = self.add("Genesis", kind="events")
        cut = self.add(
            "Checkpoint",
            id=uid(21),
            study_id=uid(3),
            source_branch_id=uid(4),
            retained_artifacts=[self.root],
            eligibility_evaluation=admission,
            event_prefix=self.prefix,
        )
        self.defaults["Checkpoint"] = cut
        self.branch = self.add("Branch", id=uid(4), study_id=uid(3), checkpoint=cut)
        self.rules = self.add("DerivationRule", allowed_sources=["software_fixture"])
        self.defaults["DerivationRule"] = self.rules
        self.steps = [self.step(i, step) for i, step in enumerate(steps)]
        workflow = self.add(
            "WorkflowTemplate",
            id=uid(5),
            study_id=uid(3),
            branch_id=uid(4),
            root_inputs=[self.root],
            steps=[s["digest"] for s in self.steps],
            checkpoint=cut,
        )
        policy = self.add(
            "ApprovalPolicy", author=uid(20), reviewer=uid(22), valid_seconds=31536000
        )
        self.defaults["MethodIdentity"] = self.add(
            "MethodIdentity",
            method_id="fixture",
            method_version="1",
            output_contracts=[self.steps[-1]["output_contracts"][0]],
        )
        self.witness = self.add("Genesis", kind="witness")
        self.plan = self.add(
            "FrozenPlan",
            workflow=workflow,
            authorization_intent_id=uid(6),
            approval_policy=policy,
            aim=self.add("Aim", id=uid(7), study_id=uid(3)),
        )

    def raw_reference(self, value: bytes) -> str:
        key = sha256(value).hexdigest()
        self.raw[key] = value
        return key

    def fill(self, code: str, value: Any) -> Any:
        if value is None:
            return None
        if code.startswith(("+", "[", "{")):
            return [self.fill(code.strip("+[]{}"), v) for v in value]
        if code.startswith("!"):
            return self.raw_reference(b"x")
        target = code.strip("@?").split("|")[0]
        if code.startswith("@"):
            if target not in self.defaults:
                self.defaults[target] = self.add(target)
            return self.defaults[target]
        if target in CATALOG["records"]:
            return self.body(self.add(target))
        return value

    def add(self, kind_name: str, **changes: Any) -> str:
        payload = example(kind_name)
        for key, code in CATALOG["records"][kind_name]["fields"].items():
            if key not in changes:
                payload[key] = self.fill(code, payload[key])
        payload.update(changes)
        validate(kind_name, payload)
        wire = envelope(kind_name, payload)
        key = digest(kind_name, wire)
        self.wires[key] = wire
        return key

    def body(self, key: str) -> Record:
        result: Record = self.wires[key]["payload"]
        return result

    def artifact(self, index: int, publication: str | None, parents: list[str]) -> str:
        raw = self.raw_reference(bytes([index]))
        obj = self.add("ObjectReference", content_sha256=raw, media_type="application/octet-stream")
        deps = [self.add("Dependency", parent=p, role="COMPUTE") for p in parents]
        return self.add(
            "Artifact",
            id=uid(100 + index),
            object=obj,
            producer_publication=publication,
            source_class="software_fixture",
            parents=deps,
        )

    def step(self, i: int, step: Record) -> Record:
        binding = self.add(
            "InputBinding",
            port=step["source"],
            source="predecessor_output" if i else "root_artifact",
            artifact_digest=None if i else self.root,
            predecessor_step=uid(9 + i) if i else None,
            predecessor_port=step["source"] if i else None,
            required_schema=self.format,
            permitted_derivation=self.rules,
        )
        output = self.add(
            "OutputContract", port=step["output"], schema=self.format, derivation=self.rules
        )
        key = self.add(
            "StepTemplate",
            id=uid(10 + i),
            inputs=[binding],
            output_contracts=[output],
            operation=self.add("Operation", name=step["operation"]),
            dependencies=[uid(9 + i)] if i else [],
        )
        return self.body(key) | {
            "input": self.body(binding),
            "output": self.body(output),
            "digest": key,
        }

    def sign(self) -> set[str]:
        c = Corpus()
        self.approvals: list[str] = []
        for i, role in enumerate(("author", "independent_reviewer")):
            signer = uid(20 + 2 * i)
            signed = c.sign(
                role,
                "Approval",
                dict(
                    plan=self.plan,
                    scoped_revision=1,
                    dependency_versions=self.versions,
                    authorized_intent_id=uid(6),
                    witnessed_prefix=self.witness,
                    actor_id=signer,
                    role=role,
                    nonce=uid(30 + i),
                    expires_at="2031-01-01T00:00:00.000000Z",
                ),
            )
            self.signers[role] = (signer, c.records[role + "_key"]["digest"])
            self.approvals.append(signed)
        self.wires.update({v["digest"]: v["envelope"] for v in c.records.values()})
        return set(self.wires)

    def resolve(self, index: int) -> Record:
        step = self.steps[index]
        item = self.outputs[index - 1] if index else self.root
        parents = [self.winners[self.steps[index - 1]["id"]]] if index else []
        auth = self.add(
            "Authorization",
            approvals=sorted(self.approvals),
            policy=self.body(self.plan)["approval_policy"],
            witness=self.witness,
        )
        request = self.add(
            "CanUse", artifact=item, target_branch=self.branch, authorization_context=auth
        )
        proof = self.add(
            "EligibilityProof",
            requests=[request],
            event_prefix=self.prefix,
            decisions=[
                self.add(
                    "EligibilityDecision", applicable_evidence_ceiling="L1", evaluated_at_sequence=0
                )
            ],
        )
        return dict(
            plan=self.plan,
            workflow_step_id=step["id"],
            resolved_input_artifacts=[item],
            resolved_input_objects=[self.body(item)["object"]],
            resolved_parent_publications=parents,
            environment=step["environment"],
            parameters=step["parameters"],
            dependency_versions=self.versions,
            eligibility_proof=proof,
        )

    def publish(self, invocation: Record, index: int) -> None:
        step = invocation["workflow_step_id"]
        if step in self.winners:
            raise ValueError("ALREADY_PUBLISHED")
        key = self.add("Invocation", **invocation)
        pub_id = uid(40 + index)
        output = self.artifact(index + 1, pub_id, invocation["resolved_input_artifacts"])
        manifest = self.add(
            "OutputManifest",
            publication_id=pub_id,
            outputs=[
                dict(
                    port=self.steps[index]["output"]["port"],
                    artifact=output,
                    object=self.body(output)["object"],
                )
            ],
        )
        attempt = self.add(
            "Attempt",
            id=uid(60 + index),
            task_id=uid(70 + index),
            worker_id=uid(89),
            lease_expires_at="2030-01-01T00:01:30.000000Z",
            ended_at=STAMP,
            outcome="succeeded",
            resource_usage=self.add("Usage", remote_cost_microunits=0),
            lease_token_digest=self.raw_reference(bytes([index + 1]) * 32),
        )
        binding = self.add(
            "ExecutionBinding",
            invocation=key,
            attempt=attempt,
            ordered_inputs=invocation["resolved_input_artifacts"],
            consumed=invocation["resolved_input_objects"][0],
            verifier=uid(99),
            environment=invocation["environment"],
        )
        verified = self.add(
            "Verification",
            binding=binding,
            invocation=key,
            attempt=attempt,
            outputs=manifest,
            input_objects=invocation["resolved_input_objects"],
            verifier=uid(99),
        )
        self.winners[step] = self.add(
            "Publication",
            id=pub_id,
            task_id=uid(70 + index),
            attempt=attempt,
            invocation=key,
            outputs=manifest,
            verification=verified,
            evidence=invocation["eligibility_proof"],
        )
        self.outputs.append(output)
        self.eligible.add(output)

    def anchor_fixture(self, inv: Record) -> tuple[Record, Record]:
        """A first winner with an anchor intent. Only the later append hashes the event."""
        step = inv["workflow_step_id"]
        winner = self.winners[step]
        pub = self.body(winner)
        task = self.add(
            "Task",
            id=pub["task_id"],
            workflow=self.body(self.plan)["workflow"],
            plan=self.plan,
            step_id=step,
            state="SUCCEEDED",
            publication_id=pub["id"],
            attempt_id=self.body(pub["attempt"])["id"],
        )
        result = self.add("TaskResult", task=task, publication=winner)
        node = self.add(
            "DagNode",
            previous=self.add("Genesis", kind="execution"),
            publication=winner,
            objects=[self.body(self.outputs[0])["object"]],
        )
        intent = self.add("AnchorIntent", id=uid(401), publication=winner)
        message = self.add("Outbound", id=uid(402), request=intent, idempotency_key=uid(401))
        cmd = self.add(
            "Command",
            verb="publish",
            payload=winner,
            principal_id=uid(51),
            scope_id=uid(4),
            study_id=uid(3),
            idempotency_key=uid(403),
        )
        body = self.add(
            "ReceiptBody", entity_id=pub["task_id"], task_id=pub["task_id"], output=pub["outputs"]
        )
        receipt = self.add(
            "Receipt", id=uid(404), command=cmd, actor_id=uid(51), result=body, execution_root=node
        )
        event_body = self.add(
            "EventBody",
            entity=winner,
            node=node,
            receipt=receipt,
            outbound=[message],
            result=result,
        )
        event = self.add(
            "Event",
            event_id=uid(405),
            previous_event_sha256=self.prefix,
            command_sha256=cmd,
            actor_id=uid(51),
            study_id=uid(3),
            entity_id=pub["task_id"],
            event_kind="publication_committed",
            payload=event_body,
        )
        commit = self.add(
            "AtomicCommit",
            publication=winner,
            receipt=receipt,
            node=node,
            task=task,
            result=result,
            event=event,
            outbound=[message],
        )
        append = self.add(
            "WitnessAppend",
            intent_id=uid(401),
            intent_digest=intent,
            expected_previous_digest=self.witness,
            event_history_digest=event,
            execution_root_digest=node,
            exposure_registry_digest=self.add("Genesis", kind="exposure"),
            decision_budget_digest=self.add("Genesis", kind="budget"),
        )
        return self.body(commit), self.body(append)


def check_task(p: Pipeline, task: Record, pub: Record, inv: Record) -> None:
    attempt = p.body(pub["attempt"])
    if not (
        task["state"] == "SUCCEEDED"
        and attempt["outcome"] == "succeeded"
        and task["id"] == pub["task_id"] == attempt["task_id"]
        and task["revision"] == pub["task_revision"] == attempt["task_revision"]
        and task["generation"] == attempt["task_generation"]
        and task["attempt_id"] == attempt["id"]
        and task["step_id"] == inv["workflow_step_id"]
        and task["plan"] == inv["plan"] == p.plan
        and task["workflow"] == p.body(p.plan)["workflow"]
    ):
        raise ValueError("INVALID_RESULT")
    check_invocation(p, inv)


def check_history(p: Pipeline, commit: Record, task: Record, pub: Record) -> None:
    event = p.body(commit["event"])
    receipt = p.body(commit["receipt"])
    result = p.body(receipt["result"])
    command = p.body(receipt["command"])
    workflow = p.body(task["workflow"])
    if not (
        event["event_kind"] == "publication_committed"
        and receipt["outcome"] == "success"
        and receipt["execution_root"] == commit["node"]
        and receipt["command"] == event["command_sha256"]
        and command["verb"] == "publish"
        and command["payload"] == commit["publication"]
        and command["principal_id"] == receipt["actor_id"] == event["actor_id"]
        and command["study_id"] == event["study_id"] == workflow["study_id"]
        and command["scope_id"] == workflow["branch_id"]
        and result["task_id"] == result["entity_id"] == event["entity_id"] == task["id"]
        and result["revision"] == event["entity_revision"] == task["revision"]
        and result["output"] == pub["outputs"]
    ):
        raise ValueError("INVALID_RESULT")


def check_outputs(p: Pipeline, commit: Record, pub: Record, inv: Record) -> None:
    node = p.body(commit["node"])
    manifest = p.body(pub["outputs"])
    workflow = p.body(p.body(p.plan)["workflow"])
    step = next(p.body(k) for k in workflow["steps"] if p.body(k)["id"] == inv["workflow_step_id"])
    outputs = manifest["outputs"]
    if (
        node["publication"] != commit["publication"]
        or manifest["publication_id"] != pub["id"]
        or node["objects"] != sorted({out["object"] for out in outputs})
        or len(outputs) != len(step["output_contracts"])
    ):
        raise ValueError("INVALID_RESULT")
    for row, key in zip(outputs, step["output_contracts"], strict=True):
        artifact = p.body(row["artifact"])
        contract = p.body(key)
        if (
            row["port"] != contract["port"]
            or artifact["producer_publication"] != pub["id"]
            or artifact["object"] != row["object"]
            or p.body(row["object"])["format_schema"] != contract["schema"]
        ):
            raise ValueError("INVALID_RESULT")


def check_first_prefix(p: Pipeline, commit: Record, append: Record) -> None:
    """The isolated first publication has no prior events, nodes, exposures or spends."""
    event = p.body(commit["event"])
    node = p.body(commit["node"])
    if (
        event["previous_event_sha256"] != p.prefix
        or event["domain_sequence"] != 1
        or append["domain_sequence"] != 1
        or node["parents"]
    ):
        raise ValueError("PREFIX_DIVERGENCE")
    roots = {
        "execution": node["previous"],
        "events": p.prefix,
        "witness": p.witness,
        "budget": append["decision_budget_digest"],
        "exposure": append["exposure_registry_digest"],
    }
    for kind, key in roots.items():
        if key != digest("Genesis", envelope("Genesis", {"kind": kind})):
            raise ValueError("PREFIX_DIVERGENCE")


def check_commit(p: Pipeline, commit: Record, append: Record) -> None:
    check_first_prefix(p, commit, append)
    body = p.body(p.body(commit["event"])["payload"])
    winner = commit["publication"]
    pub = p.body(winner)
    if (
        commit["result"] != body["result"]
        or p.body(body["result"])["publication"] != winner
        or p.body(body["result"])["task"] != commit["task"]
        or p.body(commit["task"])["publication_id"] != pub["id"]
        or body["entity"] != winner
        or body["outbound"] != commit["outbound"]
        or body["node"] != commit["node"]
        or body["receipt"] != commit["receipt"]
    ):
        raise ValueError("INVALID_RESULT")
    task = p.body(commit["task"])
    inv = p.body(pub["invocation"])
    check_task(p, task, pub, inv)
    check_history(p, commit, task, pub)
    check_outputs(p, commit, pub, inv)
    if len(commit["outbound"]) != 1:
        raise ValueError("PREFIX_DIVERGENCE")
    outbound = p.body(commit["outbound"][0])
    intent = p.body(outbound["request"])
    if (
        append["expected_previous_digest"] != p.witness
        or intent["dependency_versions"] != inv["dependency_versions"]
        or append["event_history_digest"] != commit["event"]
        or append["intent_digest"] != outbound["request"]
        or intent["publication"] != winner
        or append["execution_root_digest"] != commit["node"]
        or append["intent_id"] != intent["id"]
    ):
        raise ValueError("PREFIX_DIVERGENCE")
    verified = p.body(pub["verification"])
    binding = p.body(verified["binding"])
    if (
        verified["outputs"] != pub["outputs"]
        or verified["input_objects"] != inv["resolved_input_objects"]
        or pub["evidence"] != inv["eligibility_proof"]
        or binding["ordered_inputs"] != inv["resolved_input_artifacts"]
        or binding["environment"] != inv["environment"]
        or binding["consumed"] != inv["resolved_input_objects"][0]
        or binding["realization"] != pub["realization"]
        or binding["verifier"] != verified["verifier"]
        or any(binding[k] != pub[k] or verified[k] != pub[k] for k in ("invocation", "attempt"))
    ):
        raise ValueError("INPUT_MISMATCH")


def check_template(steps: list[Record]) -> None:
    by_id = {s["id"]: s for s in steps}
    if len(by_id) != len(steps):
        raise ValueError("DUPLICATE_ID")
    try:
        tuple(TopologicalSorter({k: s["dependencies"] for k, s in by_id.items()}).static_order())
    except CycleError as e:
        raise ValueError("CYCLE") from e
    for step in steps:
        binding = step["input"]
        validate("InputBinding", binding)
        parent = binding["predecessor_step"]
        if parent is None:
            if step["dependencies"]:
                raise ValueError("PORT_MISMATCH")
            continue
        if parent not in by_id or [parent] != step["dependencies"]:
            raise ValueError("PORT_MISMATCH")
        out = by_id[parent]["output"]
        if (out["port"], out["schema"], out["derivation"], out["measurement"]) != (
            binding["predecessor_port"],
            binding["required_schema"],
            binding["permitted_derivation"],
            binding["required_measurement"],
        ):
            raise ValueError("PORT_MISMATCH")


def check_approval(p: Pipeline, approved: set[str], now: str) -> None:
    plan = p.body(p.plan)
    policy = p.body(plan["approval_policy"])
    if len(p.signers) != 2 or len(set(a for a, _ in p.signers.values())) != 2:
        raise ValueError("ROLE_CONFLICT")
    seen: set[str] = set()
    subjects: set[str] = set()
    for key in p.approvals:
        wire = p.wires[key]
        approval = wire["payload"]
        role = approval["role"]
        actor, pub = p.signers[role]
        point = p.body(pub)["key"]
        if pub in p.revoked:
            raise ValueError("REVOKED")
        if (
            actor != approval["actor_id"]
            or policy["author" if role == "author" else "reviewer"] != actor
            or approval["nonce"] in seen
            or point in subjects
        ):
            raise ValueError("ROLE_CONFLICT")
        verify(wire, p.wires[pub])
        seen.add(approval["nonce"])
        subjects.add(point)
        if now >= approval["expires_at"]:
            raise ValueError("EXPIRED")
        if (
            approval["plan"] != p.plan
            or p.plan not in approved
            or approval["dependency_versions"] != p.versions
            or plan["dependency_versions"] != p.versions
            or approval["scoped_revision"] != plan["revision"]
            or approval["authorized_intent_id"] != plan["authorization_intent_id"]
            or approval["witnessed_prefix"] != p.witness
        ):
            raise ValueError("SCOPE_CHANGED")
    if len(subjects) != 2:
        raise ValueError("ROLE_CONFLICT")


def check_invocation(p: Pipeline, inv: Record) -> None:
    validate("Invocation", inv)
    if inv["plan"] != p.plan or inv["dependency_versions"] != p.versions:
        raise ValueError("SCOPE_CHANGED")
    wf = p.body(p.body(p.plan)["workflow"])
    declared = {p.body(s)["id"]: p.body(s) for s in wf["steps"]}
    if inv["workflow_step_id"] not in declared:
        raise ValueError("EXPANSION_DENIED")
    step = declared[inv["workflow_step_id"]]
    binding = p.body(step["inputs"][0])
    parent = binding["predecessor_step"]
    parents = []
    item = binding["artifact_digest"]
    if parent is not None:
        winner = p.winners[parent]
        pub = p.body(winner)
        manifest = p.body(pub["outputs"])
        (out,) = manifest["outputs"]
        if (
            p.body(pub["invocation"])["workflow_step_id"] != parent
            or p.body(pub["invocation"])["plan"] != p.plan
            or out["port"] != binding["predecessor_port"]
            or manifest["publication_id"] != pub["id"]
            or p.body(out["artifact"])["producer_publication"] != pub["id"]
        ):
            raise ValueError("PORT_MISMATCH")
        item = out["artifact"]
        parents = [winner]
    elif item not in wf["root_inputs"]:
        raise ValueError("INPUT_MISMATCH")
    if item not in p.eligible:
        raise ValueError("INPUT_UNAVAILABLE")
    obj = p.body(item)["object"]
    if (
        inv["resolved_input_artifacts"] != [item]
        or inv["resolved_input_objects"] != [obj]
        or inv["resolved_parent_publications"] != parents
        or p.body(obj)["format_schema"] != binding["required_schema"]
        or inv["environment"] != step["environment"]
        or inv["parameters"] != step["parameters"]
        or not proof_matches(p, inv, item)
    ):
        raise ValueError("INPUT_MISMATCH")


def proof_matches(p: Pipeline, inv: Record, item: str) -> bool:
    proof = p.body(inv["eligibility_proof"])
    if len(proof["requests"]) != 1 or len(proof["decisions"]) != 1:
        return False
    request = p.body(proof["requests"][0])
    decision = p.body(proof["decisions"][0])
    auth = p.body(request["authorization_context"])
    return bool(
        request["artifact"] == item
        and request["target_branch"] == p.branch
        and request["intended_purpose"] == "exploration"
        and decision["eligible"]
        and decision["dependency_versions"] == request["dependency_revision"] == p.versions
        and auth["approvals"] == sorted(p.approvals)
        and auth["dependency_versions"] == p.versions
        and auth["principal"] == request["principal"] == p.defaults["Principal"]
        and auth["policy"] == p.body(p.plan)["approval_policy"]
        and auth["witness"] == p.witness
        and proof["event_prefix"] == p.prefix
        and decision["evaluated_at_sequence"] == 0
    )
