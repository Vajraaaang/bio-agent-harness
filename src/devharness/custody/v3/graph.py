"""Bounded structural checks before entering a serialized transaction."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256

from .codec import UNSIGNED, Codec, Fields, Record, Refusal, digest_key, require
from .objects import Identity, Objects, tree_names

# Facts that assert something has occurred. Expiry, retry deadlines and
# disclosure windows describe future limits, not acquisition of evidence.
OCCURRENCES = {
    "Study": ("created_at",),
    "Event": ("created_at",),
    "Attempt": ("started_at", "ended_at"),
    "Exposure": ("created_at",),
    "Seal": ("issued_at",),
    "SourceRecord": ("recorded_at",),
    "Session": ("started_at",),
    "PartitionManifest": ("frozen_at",),
    "Preregistration": ("signed_at",),
    "Lease": ("heartbeat",),
    "Coordinator": ("acquired_at",),
    "Publication": ("committed_at",),
    "Receipt": ("recorded_at",),
}

MAX_RECORDS = 4096
MAX_METADATA = 16 << 20


@dataclass(frozen=True, slots=True)
class Proposal:
    commit: str
    append: str
    records: tuple[bytes, ...]


class Graph:
    """Follow only reachable typed references. Retain no capability preimages."""

    def __init__(
        self,
        codec: Codec,
        objects: Objects,
        roots: dict[str, str],
        supplied: tuple[bytes, ...],
        lookup: Callable[[str], bytes | None],
        *,
        prior: Callable[[str], bytes | None] | None = None,
    ):
        require(len(supplied) <= MAX_RECORDS and sum(map(len, supplied)) <= MAX_METADATA)
        self.codec = codec
        self.objects = objects
        self.records: dict[str, Record] = {}
        self.identities: dict[str, tuple[str, str, int]] = {}
        self.approvals: list[tuple[str, str, str, str]] = []
        self.exposures: list[tuple[int, str, str]] = []
        self.files: dict[str, Identity] = {}
        batch = {rec.digest: rec for rec in map(codec.decode, supplied)}
        self.edges: dict[str, set[str]] = {}
        self.available: dict[str, str] = {}
        edges = self.edges
        queue: list[tuple[str, tuple[str, ...]]] = [
            (digest_key(key), (name,)) for key, name in roots.items()
        ]
        # Only walk the current commit. Prior event, DAG and witness prefixes
        # already verified by this authority do not consume its graph budget.
        self._prior = prior or lookup
        self._protected = set(roots)
        # Pin both current heads before an append can encounter either as a predecessor.
        queue.sort(key=lambda pair: pair[1] == ("AtomicCommit",))
        size = 0
        while queue:
            key, kinds = queue.pop()
            if key in self.records:
                require(self.records[key].name in kinds, "WRONG_DOMAIN")
                continue
            rec = batch.get(key)
            if rec is None:
                data = lookup(key)
                if data is None:
                    raise Refusal("REFERENCE_MISSING")
                rec = codec.decode(data)
            size += len(rec.raw)
            require(size <= MAX_METADATA and len(self.records) < MAX_RECORDS)
            require(key == rec.digest, "INPUT_MISMATCH")
            require(rec.name in kinds, "WRONG_DOMAIN")
            self.records[key] = rec
            edges[key] = set()
            if rec.name == "AtomicCommit":
                self._protected.update((rec.payload["event"], rec.payload["node"]))
            if self._boundary(rec):
                continue
            for link in codec.links(rec):
                if link.targets:
                    edges[key].add(link.key)
                    queue.append((link.key, link.targets))
                elif link.raw_kind != "Token":
                    require(link.raw_kind in ("Content", "SchemaBytes"), "FORBIDDEN")
                    self._file(link.key, link.length)
        try:
            for digest in TopologicalSorter(edges).static_order():
                record = self.records[digest]
                self._check(record)
                self._availability(record)
        except CycleError as exc:
            raise Refusal("CYCLE") from exc

    def _availability(self, record: Record) -> None:
        # Children precede parents. The same record used by two stages must
        # satisfy both deadlines, irrespective of which path visited it first.
        key = record.digest
        if self._boundary(record):
            # SQL resolves the actual selected prefix. A chronological
            # predecessor does not make all earlier events execution inputs.
            self.available[key] = ""
            return
        fields = record.payload
        own = max((fields[name] or "" for name in OCCURRENCES.get(record.name, ())), default="")
        self.available[key] = max(
            own, max((self.available[k] for k in self.edges[key]), default="")
        )

    def _boundary(self, record: Record) -> bool:
        if record.digest in self._protected or record.name not in (
            "Event",
            "DagNode",
            "ExposureRoot",
            "WitnessReceipt",
            "WitnessAppend",
        ):
            return False
        return self._prior(record.digest) == record.raw

    def _file(self, key: str, length: int | None) -> None:
        if key not in self.files:
            try:
                self.files[key] = self.objects.verify(key, length)
            except FileNotFoundError as exc:
                raise Refusal("REFERENCE_MISSING") from exc
        require(length is None or length == self.files[key][2], "INPUT_MISMATCH")

    def recheck(self) -> None:
        for key, identity in self.files.items():
            try:
                require(self.objects.identity(key) == identity, "INPUT_MISMATCH")
            except OSError as exc:
                raise Refusal("OBJECT_NOT_DURABLE") from exc

    def body(self, key: str, name: str) -> Fields:
        obj = self.records.get(key)
        if obj is None:
            raise Refusal("REFERENCE_MISSING")
        require(obj.name == name, "WRONG_DOMAIN")
        return obj.payload

    def _check(self, record: Record) -> None:
        name = record.name
        data = record.payload
        if "id" in data and name not in ("Task", "Attempt"):
            self.identities[record.digest] = (name, data["id"], data.get("revision", 1))
        if self._boundary(record):
            return
        if name == "Exposure":
            self.exposures.append((data["sequence"], data["id"], record.digest))
        if name == "Approval":
            self.approvals.append((data["actor_id"], data["plan"], data["nonce"], record.digest))
        if name in UNSIGNED:
            self.codec.verify_signature(record, self.records[data["public_key_id"]])
        if name == "ObjectReference":
            directory = self.body(data["format_schema"], "FormatSchema")["kind"] == "directory"
            tree = data["tree_manifest"]
            require(directory == (tree is not None), "INPUT_MISMATCH")
            if directory:
                raw = self.records[tree].raw
                require(sha256(raw).hexdigest() == data["content_sha256"], "INPUT_MISMATCH")
        if name == "TreeManifest":
            tree_names([item["relative_name"] for item in data["files"]])
        if name == "Dependency":
            # Use the very same revision convention as the identity projection.
            # In particular, a publication's task_revision belongs to its task.
            parent = self.records[data["parent"]]
            require(data["revision"] == parent.payload.get("revision", 1), "IDENTITY_CONFLICT")
        if name == "DependencyVersions":
            ids = [entry["entity_id"] for entry in data["entries"]]
            require(ids == sorted(set(ids)), "DUPLICATE_ID")
        if "domain_id" in data:
            require(data["domain_id"] == self.codec.context.privacy_domain_id, "WRONG_DOMAIN")
        if name == "Artifact" and self.codec.context.workspace_mode == "public_only":
            require(data["privacy_class"] == "public", "PRIVATE_DENIED")
        if name in ("AssignmentOpening", "ProtectedObjectOpening", "SpendIntent", "Consumption"):
            raise Refusal("FORBIDDEN")


class Publication:
    """One closed snapshot. No authority is inferred from the proposed final task."""

    def __init__(self, g: Graph, key: str, append: str):
        self.graph = g
        self.key = key
        self.append_key = append
        self.append = g.body(append, "WitnessAppend")
        self.commit = c = g.body(key, "AtomicCommit")
        self.task = t = g.body(c["task"], "Task")
        self.pub = p = g.body(c["publication"], "Publication")
        self.attempt = a = g.body(p["attempt"], "Attempt")
        self.inv = i = g.body(p["invocation"], "Invocation")
        self.plan = plan = g.body(i["plan"], "FrozenPlan")
        self.workflow = w = g.body(plan["workflow"], "WorkflowTemplate")
        self.event = g.body(c["event"], "Event")
        self.node = g.body(c["node"], "DagNode")
        self.receipt = g.body(c["receipt"], "Receipt")
        self.command = g.body(self.receipt["command"], "Command")
        self.versions = g.body(i["dependency_versions"], "DependencyVersions")
        require(
            t["state"] == "SUCCEEDED"
            and not t["reasons"]
            and a["outcome"] == "succeeded"
            and t["id"] == p["task_id"] == a["task_id"]
            and t["revision"] == p["task_revision"] == a["task_revision"]
            and t["generation"] == a["task_generation"]
            and t["attempt_id"] == a["id"]
            and t["publication_id"] == p["id"]
            and t["step_id"] == i["workflow_step_id"]
            and t["plan"] == i["plan"]
            and t["workflow"] == plan["workflow"]
            and a["started_at"] <= a["ended_at"] <= p["committed_at"] < a["lease_expires_at"],
            "INVALID_RESULT",
        )
        require(a["backend"] != "tes" and plan["mode"] == "exploratory", "FORBIDDEN")
        require(plan["dependency_versions"] == i["dependency_versions"], "SCOPE_CHANGED")
        steps = [g.body(k, "StepTemplate") for k in w["steps"]]
        by_id = {s["id"]: s for s in steps}
        require(len(by_id) == len(steps), "DUPLICATE_ID")
        require(t["step_id"] in by_id, "INVALID_RESULT")
        self.step = by_id[t["step_id"]]
        aim = g.body(plan["aim"], "Aim")
        require(
            aim["study_id"] == w["study_id"] and aim["estimand"] == plan["estimand"],
            "INPUT_MISMATCH",
        )
        self._history()
        self._delivery()
        self._verification()
        self._checkpoint()
        self._inputs()
        self._outputs()
        self._lineage()
        self._deadlines()

    def _deadlines(self) -> None:
        start = self.attempt["started_at"]
        # Invocation covers the signed plan, requirements, checkpoint, resolved
        # inputs, approvals and eligibility proof. Output-only evidence can arrive later.
        require(self.graph.available[self.pub["invocation"]] <= start, "PREFIX_DIVERGENCE")
        require(
            self.graph.available[self.commit["publication"]] <= self.pub["committed_at"],
            "PREFIX_DIVERGENCE",
        )
        require(
            self.graph.available[self.commit["receipt"]] <= self.receipt["recorded_at"],
            "PREFIX_DIVERGENCE",
        )
        policy = self.graph.body(self.plan["approval_policy"], "ApprovalPolicy")
        for approval in self.approvals:
            # The signature carries expiry, no issuance time. Bound the remaining
            # interval using the signed maximum lifetime without inventing a timestamp.
            remaining = datetime.fromisoformat(approval["expires_at"]) - datetime.fromisoformat(
                start
            )
            micros = (
                remaining.days * 86400 + remaining.seconds
            ) * 1_000_000 + remaining.microseconds
            require(micros > 0, "EXPIRED")
            require(micros <= policy["valid_seconds"] * 1_000_000, "SCOPE_CHANGED")

    def _history(self) -> None:
        c, e, r, m = self.commit, self.event, self.receipt, self.command
        body = self.graph.body(e["payload"], "EventBody")
        result = self.graph.body(c["result"], "TaskResult")
        outcome = self.graph.body(r["result"], "ReceiptBody")
        require(
            body["result"] == c["result"]
            and result["task"] == c["task"]
            and body["entity"] == result["publication"] == c["publication"] == m["payload"]
            and body["node"] == c["node"] == r["execution_root"]
            and body["receipt"] == c["receipt"]
            and body["outbound"] == c["outbound"]
            and not body["reasons"]
            and not outcome["reasons"]
            and self.pub["committed_at"] <= r["recorded_at"] <= e["created_at"]
            and r["outcome"] == "success"
            and e["event_kind"] == "publication_committed"
            and m["verb"] == "publish"
            and r["command"] == e["command_sha256"]
            and e["actor_id"] == r["actor_id"] == m["principal_id"]
            and e["study_id"] == m["study_id"] == self.workflow["study_id"]
            and m["scope_id"] == self.workflow["branch_id"]
            and outcome["task_id"] == outcome["entity_id"] == e["entity_id"] == self.task["id"]
            and outcome["revision"] == e["entity_revision"] == self.task["revision"]
            and outcome["output"] == self.pub["outputs"],
            "INVALID_RESULT",
        )

    def _delivery(self) -> None:
        c, app = self.commit, self.append
        require(len(c["outbound"]) == 1, "PREFIX_DIVERGENCE")
        self.outbound = self.graph.body(c["outbound"][0], "Outbound")
        self.intent = self.graph.body(self.outbound["request"], "AnchorIntent")
        require(
            app["intent_digest"] == self.outbound["request"]
            and self.intent["id"] == app["intent_id"]
            and self.intent["publication"] == c["publication"]
            and app["event_history_digest"] == c["event"]
            and app["execution_root_digest"] == c["node"]
            and self.intent["dependency_versions"] == self.inv["dependency_versions"],
            "PREFIX_DIVERGENCE",
        )

    def check_evidence(self, fields: Fields, deadline: str, code: str) -> None:
        """A trusted port cannot make the worker independent or backdate its source."""
        source = self.graph.body(fields["source"], "SourceRecord")
        worker = self.attempt["worker_id"]
        require(
            fields["fact"] == source["attribution"] == "observed"
            and fields["verified_by"] not in (None, worker)
            and source["actor_id"] not in (None, worker)
            and source["recorded_at"] <= deadline,
            code,
        )

    def _verification(self) -> None:
        p, i = self.pub, self.inv
        v = self.graph.body(p["verification"], "Verification")
        b = self.graph.body(v["binding"], "ExecutionBinding")
        require(
            v["outputs"] == p["outputs"]
            and v["input_objects"] == i["resolved_input_objects"]
            and p["evidence"] == i["eligibility_proof"]
            and b["ordered_inputs"] == i["resolved_input_artifacts"]
            and b["environment"] == i["environment"] == self.step["environment"]
            and self.step["parameters"] == i["parameters"]
            and b["realization"] == p["realization"]
            and b["verifier"] == v["verifier"]
            and v["verifier"] != self.attempt["worker_id"]
            and all(b[k] == v[k] == p[k] for k in ("attempt", "invocation")),
            "INPUT_MISMATCH",
        )
        for key in v["checks"]:
            check = self.graph.body(key, "Evidence")
            require(check["verified_by"] == v["verifier"], "VERIFICATION_REQUIRED")
            self.check_evidence(check, p["committed_at"], "VERIFICATION_REQUIRED")
        if p["realization"] is not None:
            require(
                self.graph.body(p["realization"], "DesignRealization")["template"]
                == self.plan["design"],
                "DESIGN_MISMATCH",
            )
        self.input_manifest: str | None = None
        if len(v["input_objects"]) == 1:
            require(b["consumed"] == v["input_objects"][0], "INPUT_MISMATCH")
        else:
            # The independent verifier pins the ordered manifest at bind time.
            self.input_manifest = b["consumed"]

    def _derivation(self, artifact: Fields, rule_key: str, measurement: str | None) -> None:
        rule = self.graph.body(rule_key, "DerivationRule")
        require(artifact["source_class"] in rule["allowed_sources"], "SOURCE_INELIGIBLE")
        require(
            rule["measurement"] == measurement
            and (artifact["measurement"] is None) == (measurement is None),
            "INPUT_MISMATCH",
        )
        if measurement is not None:
            constraints = self.graph.body(measurement, "MeasurementRequirements")
            values = self.graph.body(artifact["measurement"], "Measurement")
            require(
                values["kind"] in constraints["kinds"]
                and values["evidence"] in constraints["evidence"]
                and (
                    values["transformation"] is None
                    or values["transformation"] in rule["transformations"]
                ),
                "INPUT_MISMATCH",
            )

    def _checkpoint(self) -> None:
        g = self.graph
        self.cut = cut = g.body(self.workflow["checkpoint"], "Checkpoint")
        retained = cut["retained_artifacts"]
        versions = cut["dependency_versions"]
        require(
            cut["study_id"] == self.workflow["study_id"]
            and set(self.workflow["root_inputs"]) <= set(retained),
            "INPUT_MISMATCH",
        )
        evaluation = g.records[cut["eligibility_evaluation"]]
        body = evaluation.payload
        self.cut_sequence: int | None = None
        self.cut_expiry: str | None = None
        self.cut_authority: tuple[str, str, str, str] | None = None
        self.sources: set[str] = set()
        self.producers: dict[str, str] = {}
        if evaluation.name == "RootAdmission":
            require(
                not cut["retained_nodes"]
                and body["artifacts"] == retained == self.workflow["root_inputs"]
                and body["dependency_versions"] == versions
                and all(
                    g.body(key, "Artifact")["producer_publication"] is None for key in retained
                ),
                "INPUT_MISMATCH",
            )
            return
        require(
            evaluation.name == "EligibilityProof" and body["event_prefix"] == cut["event_prefix"],
            "PREFIX_DIVERGENCE",
        )
        requests = [g.body(k, "CanUse") for k in body["requests"]]
        require(
            len(requests) == len(body["decisions"])
            and sorted(r["artifact"] for r in requests) == retained,
            "INPUT_MISMATCH",
        )
        for request, key in zip(requests, body["decisions"], strict=True):
            decision = g.body(key, "EligibilityDecision")
            require(decision["evaluated_at_sequence"] > 0, "PREFIX_DIVERGENCE")
            auth, plan, historical = self._authorization(request, decision, versions)
            self.cut_expiry = min(a["expires_at"] for a in historical)
            authority = (
                plan,
                request["principal"],
                auth["witness"],
                request["authorization_context"],
            )
            require(self.cut_authority in (None, authority), "INPUT_MISMATCH")
            self.cut_authority = authority
            self.sources.add(request["target_branch"])
            branch = g.body(request["target_branch"], "Branch")
            require(
                branch["study_id"] == cut["study_id"] and branch["id"] == cut["source_branch_id"],
                "INPUT_MISMATCH",
            )
            seq = decision["evaluated_at_sequence"]
            require(self.cut_sequence in (None, seq), "PREFIX_DIVERGENCE")
            self.cut_sequence = seq
            artifact = request["artifact"]
            producer = g.body(artifact, "Artifact")["producer_publication"]
            if producer is not None:
                self.producers[artifact] = producer

    def _inputs(self) -> None:
        g, i = self.graph, self.inv
        bindings = [g.body(k, "InputBinding") for k in self.step["inputs"]]
        proof = g.body(i["eligibility_proof"], "EligibilityProof")
        artifacts = i["resolved_input_artifacts"]
        objects = i["resolved_input_objects"]
        parents = i["resolved_parent_publications"]
        ports = [
            (b["predecessor_step"], b["predecessor_port"])
            for b in bindings
            if b["source"] == "predecessor_output"
        ]
        require(
            len(bindings)
            == len(artifacts)
            == len(objects)
            == len(proof["requests"])
            == len(proof["decisions"])
            and len(parents) == len(ports),
            "INPUT_MISMATCH",
        )
        require(
            len(set(ports)) == len(ports)
            and len({b["port"] for b in bindings}) == len(bindings)
            and sorted({p[0] for p in ports}) == self.step["dependencies"],
            "PORT_MISMATCH",
        )
        sources = iter(parents)
        for index, (binding, item, obj) in enumerate(
            zip(bindings, artifacts, objects, strict=True)
        ):
            artifact = g.body(item, "Artifact")
            require(
                artifact["object"] == obj
                and g.body(obj, "ObjectReference")["format_schema"] == binding["required_schema"],
                "INPUT_MISMATCH",
            )
            self._derivation(
                artifact, binding["permitted_derivation"], binding["required_measurement"]
            )
            if binding["source"] == "root_artifact":
                require(
                    item == binding["artifact_digest"] and item in self.workflow["root_inputs"],
                    "INPUT_MISMATCH",
                )
            else:
                self._parent(next(sources), binding, item, obj, artifact)
            self._proof(proof, index, item)

    def _parent(self, key: str, binding: Fields, item: str, obj: str, artifact: Fields) -> None:
        parent = self.graph.body(key, "Publication")
        invocation = self.graph.body(parent["invocation"], "Invocation")
        rows = self.graph.body(parent["outputs"], "OutputManifest")["outputs"]
        require(
            invocation["workflow_step_id"] == binding["predecessor_step"]
            and invocation["plan"] == self.inv["plan"]
            and parent["id"] == artifact["producer_publication"]
            and {"port": binding["predecessor_port"], "artifact": item, "object": obj} in rows,
            "PORT_MISMATCH",
        )

    def _proof(self, proof: Fields, index: int, item: str) -> None:
        g, i = self.graph, self.inv
        request = g.body(proof["requests"][index], "CanUse")
        decision = g.body(proof["decisions"][index], "EligibilityDecision")
        if index:
            first = g.body(proof["requests"][0], "CanUse")
            require(
                first["authorization_context"] == request["authorization_context"]
                and first["target_branch"] == request["target_branch"]
                and decision["evaluated_at_sequence"] == self.evaluation[0],
                "INPUT_MISMATCH",
            )
        auth, plan, self.approvals = self._authorization(
            request, decision, i["dependency_versions"]
        )
        require(plan == i["plan"], "SCOPE_CHANGED")
        self.branch_key = request["target_branch"]
        self.branch = branch = g.body(self.branch_key, "Branch")
        cut = self.cut
        require(
            branch["checkpoint"] == self.workflow["checkpoint"]
            and cut["study_id"] == branch["study_id"]
            and branch["id"] != branch["parent_branch_id"]
            and (
                cut["source_branch_id"] == (branch["parent_branch_id"] or branch["id"])
                or (branch["parent_branch_id"] is not None and self.cut_sequence is None)
            )
            and not set(cut["retained_nodes"]).intersection(branch["excluded_nodes"]),
            "INPUT_MISMATCH",
        )
        require(
            request["artifact"] == item
            and branch["id"] == self.workflow["branch_id"]
            and branch["status"] == "active"
            and branch["study_id"] == self.workflow["study_id"],
            "INPUT_MISMATCH",
        )
        self.evaluation: tuple[int, str] = (
            decision["evaluated_at_sequence"],
            proof["event_prefix"],
        )
        self.authorization = request["authorization_context"]
        self.principal = auth["principal"]
        self.approved_prefix = auth["witness"]

    def _authorization(
        self, request: Fields, decision: Fields, versions: str
    ) -> tuple[Fields, str, list[Fields]]:
        """Check a use against its own signed plan, including pre-fork uses."""
        g = self.graph
        auth = g.body(request["authorization_context"], "Authorization")
        branch = g.body(request["target_branch"], "Branch")
        require(
            request["intended_purpose"] == "exploration"
            and request["principal"] == auth["principal"]
            and request["dependency_revision"]
            == decision["dependency_versions"]
            == auth["dependency_versions"]
            == versions
            and decision["eligible"]
            and not decision["required_actions"]
            and decision["applicable_evidence_ceiling"] in ("none", "L1")
            and branch["status"] == "active",
            "INPUT_MISMATCH",
        )
        approvals = [g.body(k, "Approval") for k in auth["approvals"]]
        require(
            len(approvals) == 2
            and all(
                len({a[k] for a in approvals}) == 2
                for k in ("role", "actor_id", "public_key_id", "nonce")
            ),
            "ROLE_CONFLICT",
        )
        subject = approvals[0]["plan"]
        plan = g.body(subject, "FrozenPlan")
        workflow = g.body(plan["workflow"], "WorkflowTemplate")
        require(
            plan["mode"] == "exploratory"
            and plan["approval_policy"] == auth["policy"]
            and plan["dependency_versions"] == versions
            and workflow["branch_id"] == branch["id"]
            and workflow["study_id"] == branch["study_id"]
            and workflow["checkpoint"] == branch["checkpoint"],
            "INPUT_MISMATCH",
        )
        policy = g.body(auth["policy"], "ApprovalPolicy")
        for approval in approvals:
            role = "author" if approval["role"] == "author" else "reviewer"
            require(approval["actor_id"] == policy[role], "ROLE_CONFLICT")
            require(approval["witnessed_prefix"] == auth["witness"], "PREFIX_DIVERGENCE")
            require(
                approval["plan"] == subject
                and approval["dependency_versions"] == versions
                and approval["scoped_revision"] == plan["revision"]
                and approval["authorized_intent_id"] == plan["authorization_intent_id"],
                "SCOPE_CHANGED",
            )
        return auth, subject, approvals

    def _outputs(self) -> None:
        g = self.graph
        manifest = g.body(self.pub["outputs"], "OutputManifest")
        self.outputs = rows = manifest["outputs"]
        contracts = self.step["output_contracts"]
        require(
            self.node["publication"] == self.commit["publication"]
            and manifest["publication_id"] == self.pub["id"]
            and self.node["objects"] == sorted({r["object"] for r in rows})
            and len(rows) == len(contracts) == len({r["port"] for r in rows}),
            "INVALID_RESULT",
        )
        self.edges: set[str] = set()
        for row, contract_key in zip(rows, contracts, strict=True):
            artifact = g.body(row["artifact"], "Artifact")
            contract = g.body(contract_key, "OutputContract")
            require(
                row["port"] == contract["port"]
                and artifact["producer_publication"] == self.pub["id"]
                and artifact["object"] == row["object"]
                and g.body(row["object"], "ObjectReference")["format_schema"] == contract["schema"],
                "INVALID_RESULT",
            )
            self._derivation(artifact, contract["derivation"], contract["measurement"])
            parents = [g.body(k, "Dependency") for k in artifact["parents"]]
            require(
                {p["parent"] for p in parents if p["role"] == "COMPUTE"}
                == set(self.inv["resolved_input_artifacts"]),
                "INPUT_MISMATCH",
            )
            self.edges.update(artifact["parents"])
        require(set(self.node["dependencies"]) <= self.edges, "INPUT_MISMATCH")

    def _ancestors(
        self, starts: set[str], *, direct: bool = False
    ) -> tuple[set[str], set[str], set[str], set[str]]:
        """Follow typed dependencies through all roles, including inline metadata.

        A publication is an opaque historical boundary. The reducer resolves
        that exact winner against the appropriate branch and event cut.
        """
        pending = list(starts)
        seen: set[str] = set()
        artifacts: set[str] = set()
        publications: set[str] = set()
        exposures: set[str] = set()
        sources: set[str] = set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            record = self.graph.records[key]
            if record.name in ("Exposure", "ExposureRoot"):
                exposures.add(key)
            if record.name == "SourceRecord":
                sources.add(key)
            if record.name == "Publication":
                publications.add(key)
                continue
            if record.name == "Artifact":
                artifacts.add(key)
                if direct:
                    continue
            pending.extend(self.graph.edges[key] - seen)
        return artifacts, publications, exposures, sources

    def _lineage(self) -> None:
        retained = set(self.cut["retained_artifacts"])
        closure, self.cut_publications, self.cut_exposures, self.cut_sources = self._ancestors(
            retained
        )
        require(closure == retained, "INPUT_MISMATCH")
        if self.cut_sequence is None:
            require(not self.cut_publications, "INPUT_MISMATCH")
            admission = self.graph.body(self.cut["eligibility_evaluation"], "RootAdmission")
            for key in admission["evidence"]:
                self.cut_sources.add(self.graph.body(key, "Evidence")["source"])
        for key in retained - self.producers.keys():
            artifact = self.graph.body(key, "Artifact")
            require(
                all(
                    self.graph.body(edge, "Dependency")["role"] != "COMPUTE"
                    for edge in artifact["parents"]
                ),
                "INPUT_MISMATCH",
            )
        outputs = {row["artifact"] for row in self.outputs}
        inputs = set(self.inv["resolved_input_artifacts"])
        # Stop at the first artifact for direct DAG edges, but verify every
        # deeper producer separately. Shared ancestors are visited only once.
        ancestors, self.dependencies, self.use_exposures, _ = self._ancestors(inputs | outputs)
        _, _, _, self.input_sources = self._ancestors(inputs)
        _, _, plan_exposures, _ = self._ancestors({self.pub["invocation"]})
        self.use_exposures.update(plan_exposures)
        immediate = {key for output in outputs for key in self.graph.edges[output]}
        self.direct, self.direct_publications, _, _ = self._ancestors(immediate, direct=True)
        require(not self.direct.intersection(outputs), "INPUT_MISMATCH")
        require(not inputs.intersection(outputs), "INPUT_MISMATCH")
        self.ancestors = ancestors - outputs
        self.derived: dict[str, str] = {}
        for key in self.ancestors:
            producer = self.graph.body(key, "Artifact")["producer_publication"]
            if producer is None:
                require(key in retained, "INPUT_MISMATCH")
            else:
                require(producer != self.pub["id"], "INPUT_MISMATCH")
                self.derived[key] = producer
