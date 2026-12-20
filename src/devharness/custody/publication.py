"""Cross-check V2 paired publications and explicitly bound historical references."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from devharness.custody.canonical import (
    DIGEST_RE,
    canonical_json_str,
    parse_strict_json,
    sha256_json,
)
from devharness.custody.dag import EMPTY_ROOT, ExecutionDAG, PublicationIntent

_RUNS = {"run_completed", "run_failed", "run_cancelled", "run_abstained"}
_BRANCHES = {"branch_created", "branch_retired"}
_PAIRED = _RUNS | _BRANCHES | {"branch_backtrack", "plan_frozen"}
type Visibility = Callable[[str, str], set[str]]
type Payload = dict[str, Any]
type References = dict[str, tuple[str, str, Payload]]
type BranchEvents = dict[tuple[str, str, str], dict[str, Any]]
type Stamp = tuple[int, int, int, int, int]


def _stamp(path: Path) -> Stamp:
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class VerifiedPublication:
    """Process-local optimization. Never trust just the directory mtime or root."""

    tip: tuple[int, str]
    root: str
    ledger_id: str
    files: dict[Path, Stamp]

    def current(self, tip: tuple[int, str], root: str, ledger_id: str) -> bool:
        return (
            self.tip == tip
            and self.root == root
            and self.ledger_id == ledger_id
            and all(_stamp(p) == stamp for p, stamp in self.files.items())
        )


def _bindings(conn: sqlite3.Connection, ledger_id: str) -> list[PublicationIntent]:
    result = []
    for row in conn.execute(
        "SELECT seq,payload_json,prev_sha256 FROM events WHERE kind='dag_publication' ORDER BY seq"
    ):
        intent = PublicationIntent.model_validate(parse_strict_json(row[1]), strict=True)
        if (
            intent.ledger_id != ledger_id
            or intent.last_seq + 1 != row[0]
            or intent.last_sha256 != row[2]
            or intent.before_seq >= intent.last_seq
        ):
            raise ValueError("Divergent publication ledger identity")
        result.append(intent)
    return result


def _legacy_events(
    conn: sqlite3.Connection, bindings: list[PublicationIntent]
) -> tuple[References, set[str], BranchEvents]:
    references: References = {}
    plans: set[str] = set()
    branches: BranchEvents = {}
    it = iter(bindings)
    binding = next(it, None)
    for seq, sid, kind, raw, prev in conn.execute(
        "SELECT seq,session_id,kind,payload_json,prev_sha256 FROM events ORDER BY seq"
    ):
        if binding and seq > binding.last_seq:
            binding = next(it, None)
        if kind not in _PAIRED or (binding and seq > binding.before_seq):
            continue
        try:
            payload = parse_strict_json(raw)
        except ValueError as exc:
            raise ValueError(f"Corrupt run event or branch payload at seq={seq}") from exc
        if kind in _RUNS or kind == "branch_backtrack":
            if "dag_node_sha256" in payload:
                key = str(payload["dag_node_sha256"])
                _require(key not in references)
                references[key] = (kind, sid, payload)
        elif kind == "plan_frozen":
            # V2 runtime freezes serialize the ExecutionRequest. Relational-only
            # legacy records do not contain the execution request fields.
            row = conn.execute(
                "SELECT plan_json FROM plans WHERE plan_id=?", (payload["plan_id"],)
            ).fetchone()
            if row and "branch_id" in payload and "design_regime" in parse_strict_json(row[0]):
                _check_freeze(conn, sid, payload, prev)
                plans.add(sha256_json(payload))
        elif payload.get("ledger_only") is not True:
            branches[kind, sid, payload["branch_id"]] = payload
    return references, plans, branches


def _check_fork(dag: ExecutionDAG, node: dict[str, Any], event: dict[str, Any]) -> None:
    rid = event.get("fork_from_run_id")
    digest = event.get("fork_from_dag_node")
    if node["parents"] != ([digest] if digest else []) or node["payload"].get("from_run_id") != rid:
        raise ValueError("Divergent legacy checkpoint")
    if digest:
        parent = dag._read_node(digest)
        if (
            not rid
            or parent["kind"] not in _RUNS
            or parent["payload"].get("run_id") != rid
            or parent["payload"].get("session_id") != node["payload"]["session_id"]
        ):
            raise ValueError("Mismatched legacy checkpoint identity")


def _cover_branch(dag: ExecutionDAG, branches: BranchEvents, node: dict[str, Any]) -> None:
    kind, payload = node["kind"], node["payload"]
    if kind in _BRANCHES:
        event = branches.pop((kind, payload["session_id"], payload["branch_id"]), None)
        if event is None or event.get("reason", "") != payload["reason"]:
            raise ValueError("Unmatched legacy branch publication")
        if (
            event.get("fork_from_run_id") != payload.get("from_run_id")
            or event.get("parent_branch_id") != payload.get("parent_branch_id")
            or event.get("superseded_by_branch_id") != payload.get("superseded_by_branch_id")
        ):
            raise ValueError("Divergent legacy branch publication")
        if kind == "branch_created":
            _check_fork(dag, node, event)
    if kind == "branch_backtrack":
        created = branches.pop(
            ("branch_created", payload["session_id"], payload["new_branch_id"]), None
        )
        if created is None:
            raise ValueError("Missing legacy backtrack branch")
        _check_fork(dag, node, created)
        if payload["retire_source"]:
            branches.pop(
                ("branch_retired", payload["session_id"], payload["source_branch_id"]), None
            )


def _standalone(node: dict[str, Any]) -> bool:
    """Old single-store writers do not carry a paired ledger identity."""
    if "publication_ledger" in node:
        return False
    kind, body = node["kind"], node["payload"]
    if kind in _RUNS:
        # The low-level V2 receipt writer can stage an inline receipt before
        # registering its row. Runtime receipts carry a recording timestamp.
        return (
            body.get("schema_version") == "devharness.receipt/2"
            and kind == "run_" + str(body.get("status"))
            and "recorded_at" not in body
        )
    return kind in ("branch_comparison", "approval_verified") or (
        kind not in _PAIRED and "receipt_sha256" in body
    )


def _track(files: dict[Path, Stamp], directory: Path, digest: str, suffix: str = "") -> Path:
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise ValueError("Invalid publication digest")
    path = directory / (digest + suffix)
    if suffix and path in files:
        raise ValueError("Cyclic publication history")
    files[path] = _stamp(path)
    return path


def _match_legacy(
    dag: ExecutionDAG,
    node: dict[str, Any],
    key: str,
    required: References,
    plans: set[str],
    branches: BranchEvents,
) -> None:
    kind, body = node["kind"], node["payload"]
    if "publication_ledger" in node:
        raise ValueError("Missing SQL publication")
    if kind == "plan_frozen":
        _require(not node["parents"] and not node["objects"])
        plan = sha256_json(body)
        if plan not in plans:
            raise ValueError("Missing SQL plan publication")
        plans.remove(plan)
    if (
        kind == "branch_backtrack" or (kind in _RUNS and "recorded_at" in body)
    ) and key not in required:
        raise ValueError("Missing SQL run or backtrack publication")
    if key in required:
        expected, sid, event = required.pop(key)
        _require(expected == kind and body.get("session_id") == sid)
        if kind in _RUNS:
            _require(
                event["receipt_sha256"] == sha256_json(body) and event["run_id"] == body["run_id"]
            )
        else:
            _require(sha256_json(event) == sha256_json(body | {"dag_node_sha256": key}))
    _cover_branch(dag, branches, node)


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Divergent SQL and DAG publication")


def _operation(
    conn: sqlite3.Connection,
    intent: PublicationIntent,
) -> tuple[str, list[tuple[str, Payload]], list[Payload]]:
    """Read exactly the operation covered by this intent, excluding its marker."""
    marker = conn.execute(
        "SELECT session_id,payload_json,prev_sha256 FROM events WHERE seq=? "
        "AND kind='dag_publication'",
        (intent.last_seq + 1,),
    ).fetchone()
    if (
        marker is None
        or marker[1] != canonical_json_str(intent.model_dump())
        or marker[2] != intent.last_sha256
    ):
        raise ValueError("Divergent publication marker")
    sid = str(marker[0])
    previous = intent.before_sha256
    expected = intent.before_seq
    paired: list[tuple[str, Payload]] = []
    edges: list[Payload] = []
    for seq, session, kind, raw, prev, digest in conn.execute(
        "SELECT seq,session_id,kind,payload_json,prev_sha256,event_sha256 FROM events "
        "WHERE seq>? AND seq<=? ORDER BY seq",
        (intent.before_seq, intent.last_seq),
    ):
        expected += 1
        _require(
            seq == expected
            and prev == previous
            and session == sid
            and kind not in ("dag_publication", "approval_verified")
        )
        previous = digest
        if kind in _PAIRED:
            paired.append((kind, parse_strict_json(raw)))
        elif kind == "dependency_edge_recorded":
            edges.append(parse_strict_json(raw))
    _require(bool(paired) and expected == intent.last_seq and previous == intent.last_sha256)
    return sid, paired, edges


def _check_freeze(conn: sqlite3.Connection, sid: str, event: Payload, before: str) -> None:
    """A matching event and node can still name a different stored subject."""
    row = conn.execute(
        "SELECT * FROM plans WHERE session_id=? AND plan_id=?", (sid, event.get("plan_id"))
    ).fetchone()
    if row is None:
        raise ValueError("Missing stored plan for publication")
    plan = parse_strict_json(row["plan_json"])
    _require(sha256_json(plan) == row["plan_sha256"])
    for key in (
        "session_id",
        "plan_id",
        "branch_id",
        "aim_id",
        "purpose",
        "execution_lane",
        "kernel_id",
    ):
        _require(key in plan and row[key] == plan[key])
    expected = {
        key: row[key]
        for key in (
            "plan_id",
            "plan_sha256",
            "branch_id",
            "aim_id",
            "purpose",
            "kernel_id",
            "calibration_status",
        )
    }
    if "retirement_policy" in plan:
        expected["retirement_policy"] = plan["retirement_policy"]
        ack = plan.get("operator_acknowledged_l1")
        _require(type(ack) is bool and plan.get("predecessor_sha256") == before)
        _require(
            row["calibration_status"] == ("operator_acknowledged_L1" if ack else "uncalibrated_L1")
        )
    _require(sha256_json(expected) == sha256_json(event))


@dataclass
class _Inputs:
    """Branch visibility is immutable by ancestry. Producer edges are time-dependent."""

    visible: Visibility
    producers: dict[tuple[str, str], list[tuple[int, str]]]

    @classmethod
    def index(cls, conn: sqlite3.Connection, visible: Visibility) -> _Inputs:
        producers: dict[tuple[str, str], list[tuple[int, str]]] = {}
        for seq, sid, raw in conn.execute(
            "SELECT seq,session_id,payload_json FROM events WHERE kind='dependency_edge_recorded'"
        ):
            edge = parse_strict_json(raw)
            if edge["source_kind"] == "run" and edge["target_kind"] == "artifact":
                producers.setdefault((sid, edge["target_id"]), []).append((seq, edge["source_id"]))
        return cls(cache(visible), producers)

    def required_runs(self, sid: str, body: Payload, edges: list[Payload], before: int) -> set[str]:
        inputs = body.get("input_artifact_ids", [])
        incoming = [
            edge
            for edge in edges
            if edge["target_kind"] == "run"
            and edge["target_id"] == body["run_id"]
            and edge["edge_use"] == "compute"
        ]
        _require(
            inputs == [edge["source_id"] for edge in incoming if edge["source_kind"] == "artifact"]
        )
        required = {body[k] for k in ("parent_run_id", "cache_source_run_id") if k in body}
        _require(
            required == {edge["source_id"] for edge in incoming if edge["source_kind"] == "run"}
        )
        producers = {
            rid
            for aid in inputs
            for seq, rid in self.producers.get((sid, aid), ())
            if seq <= before
        }
        if required or producers:
            visible = self.visible(sid, body["branch_id"])
            _require(required <= visible)
            required.update(producers & visible)
        return required


def _check_run(
    conn: sqlite3.Connection,
    dag: ExecutionDAG,
    sid: str,
    event: Payload,
    edges: list[Payload],
    node: Payload,
    intent: PublicationIntent,
    *,
    publishing: bool,
    inputs: _Inputs,
) -> None:
    body = node["payload"]
    row = conn.execute(
        "SELECT r.receipt_json,r.plan_sha256,p.branch_id,p.aim_id,p.kernel_id, "
        "p.plan_id,p.plan_sha256,p.execution_lane,p.plan_json "
        "FROM runs r JOIN plans p ON p.plan_id=r.plan_id AND p.session_id=r.session_id "
        "WHERE r.run_id=? AND r.session_id=?",
        (event["run_id"], sid),
    ).fetchone()
    # Bind replay to the immutable event digest. Relational row verification
    # belongs to verify_chain and current-authorization checks. An independent
    # withdrawal must still be recordable after a corrupt receipt is reported.
    _require(
        row is not None
        and (not publishing or row[0] == canonical_json_str(body))
        and row[1] == event["plan_sha256"]
        and row[2] == body["branch_id"]
        and row[3] == body.get("aim_id")
        and row[4] == body["kernel_id"]
        and row[5] == body["plan_id"]
        and row[6] == row[1]
        and row[7] == body["execution_lane"]
    )
    _require(
        event["dag_node_sha256"] == intent.node
        and event["receipt_sha256"] == sha256_json(body)
        and body["session_id"] == sid
        and node["kind"] == "run_" + body["status"]
        and body.get("plan_sha256", event["plan_sha256"]) == event["plan_sha256"]
        and intent.result is not None
        and body["result_sha256"] == intent.result
        and node["objects"] == [intent.result]
    )
    for field in (
        "run_id",
        "plan_id",
        "branch_id",
        "status",
        "calibration_status",
        "evidence_tier",
        "parent_run_id",
        "cache_hit",
        "cache_source_run_id",
        "loop_blocked",
        "step_name",
        "retirement_policy",
    ):
        _require(sha256_json(body.get(field)) == sha256_json(event.get(field)))
    plan = parse_strict_json(row[8])
    _require(
        sha256_json(plan) == row[1]
        and plan.get("parent_run_id") == body.get("parent_run_id")
        and set(plan.get("input_artifact_ids", [])) <= set(body.get("input_artifact_ids", []))
    )
    required = inputs.required_runs(sid, body, edges, intent.before_seq)
    parents: set[str] = set()
    for digest in node["parents"]:
        parent = dag._read_node(digest)
        pid = parent["payload"]["run_id"]
        _require(
            parent["kind"] in _RUNS
            and parent["payload"]["session_id"] == sid
            and pid not in parents
        )
        parents.add(pid)
    _require(required == parents)


def _check_branch(
    conn: sqlite3.Connection,
    dag: ExecutionDAG,
    sid: str,
    node: Payload,
    paired: list[tuple[str, Payload]],
    edges: list[Payload],
    intent: PublicationIntent,
) -> None:
    body = node["payload"]
    kind = node["kind"]
    created = paired[0][1]
    _require(body["session_id"] == sid and body["clinical_release_allowed"] is False)
    _require(all(not data.get("ledger_only") for _, data in paired))
    if kind == "branch_retired":
        retired = [
            row[0]
            for row in conn.execute(
                "SELECT r.run_id FROM runs r JOIN plans p ON r.plan_id=p.plan_id "
                "WHERE r.session_id=? AND p.branch_id=? ORDER BY r.created_at,r.run_id",
                (sid, created["branch_id"]),
            )
        ]
        _require(
            not node["parents"]
            and body
            == dict(
                session_id=sid,
                branch_id=created["branch_id"],
                reason=created.get("reason", ""),
                superseded_by_branch_id=created.get("superseded_by_branch_id"),
                clinical_release_allowed=False,
                retired_runs=retired,
            )
        )
        return
    _check_fork(dag, node, created)
    bid = created["branch_id"]
    refs = [
        e["source_id"]
        for e in edges
        if e["source_kind"] == "artifact"
        and e["target_kind"] == "branch"
        and e["target_id"] == bid
        and e["edge_use"] == "compute"
    ]
    _require(body["from_artifact_ids"] == refs and body["reason"] == created.get("reason", ""))
    if kind == "branch_created":
        _require(
            body
            == dict(
                session_id=sid,
                branch_id=bid,
                reason=created.get("reason", ""),
                parent_branch_id=created["parent_branch_id"],
                from_run_id=created.get("fork_from_run_id"),
                from_artifact_ids=refs,
                clinical_release_allowed=False,
            )
        )
    else:
        _require(
            sha256_json(paired[-1][1]) == sha256_json(body | {"dag_node_sha256": intent.node})
            and body["new_branch_id"] == bid
            and body["title"] == created["title"]
            and body["source_branch_id"] == created["parent_branch_id"]
        )
        if body["retire_source"]:
            retired_event = paired[1][1]
            _require(
                retired_event["branch_id"] == body["source_branch_id"]
                and retired_event["superseded_by_branch_id"] == bid
                and retired_event["reason"] == body["reason"]
            )


def _check_pair(
    conn: sqlite3.Connection,
    dag: ExecutionDAG,
    intent: PublicationIntent,
    node: Payload,
    *,
    publishing: bool,
    inputs: _Inputs,
) -> None:
    """Compare the SQL operation to the node, independent of their separate hashes."""
    sid, paired, edges = _operation(conn, intent)
    kind = node["kind"]
    body = node["payload"]
    _require(
        kind in _PAIRED
        and node["previous"] == intent.previous
        and node.get("publication_ledger", intent.ledger_id) == intent.ledger_id
    )
    expected = [kind]
    if kind == "branch_backtrack":
        _require(type(body["retire_source"]) is bool)
        expected = ["branch_created", *(["branch_retired"] if body["retire_source"] else []), kind]
    _require([k for k, _ in paired] == expected)
    if kind in _RUNS:
        _check_run(
            conn, dag, sid, paired[0][1], edges, node, intent, publishing=publishing, inputs=inputs
        )
        return
    _require(intent.result is None and not node["objects"])
    if kind == "plan_frozen":
        _require(not node["parents"] and sha256_json(body) == sha256_json(paired[0][1]))
        _check_freeze(conn, sid, body, intent.before_sha256)
    else:
        _check_branch(conn, dag, sid, node, paired, edges, intent)


def check_pending(
    conn: sqlite3.Connection, dag: ExecutionDAG, intent: PublicationIntent, visible: Visibility
) -> None:
    """Called with both writer locks held. The public DAG reader is fenced here."""
    # Verify the predecessor as well as this operation. A valid later node cannot
    # heal an earlier mismatched SQL prefix on restart.
    _walk_history(conn, dag, intent.ledger_id, intent.node, visible, pending=intent)


def _daemon_approvals(conn: sqlite3.Connection) -> dict[str, Payload]:
    """The daemon emits a node per approval. In-transaction signatures are SQL-only."""
    expected: dict[str, Payload] = {}
    for row in conn.execute(
        "SELECT e.event_sha256,e.payload_json,e.session_id,a.approval_id,a.plan_id,a.role,"
        "a.plan_sha256,p.session_id,p.plan_sha256 FROM events e "
        "JOIN approvals a ON a.event_seq=e.seq JOIN plans p ON a.plan_id=p.plan_id "
        "WHERE e.kind='approval_verified'"
    ):
        event = parse_strict_json(row[1])
        if "signature" in event:
            continue
        _require(
            row[2] == row[7]
            and row[6] == row[8] == event["plan_sha256"]
            and event["approval_id"] == row[3]
            and event["plan_id"] == row[4]
            and event["role"] == row[5]
        )
        expected[row[0]] = dict(
            approval_id=row[3], plan_id=row[4], role=row[5], event_sha256=row[0]
        )
    return expected


def _walk_history(
    conn: sqlite3.Connection,
    dag: ExecutionDAG,
    ledger_id: str,
    root: str,
    visible: Visibility,
    *,
    pending: PublicationIntent | None = None,
) -> dict[Path, Stamp]:
    bindings = _bindings(conn, ledger_id)
    if pending is not None:
        _require(bool(bindings) and pending == bindings[-1])
    required, plans, branches = _legacy_events(conn, bindings)
    inputs = _Inputs.index(conn, visible)
    approvals = _daemon_approvals(conn)
    files: dict[Path, Stamp] = {}
    # Walk backwards. A parent must be an earlier, SQL-bound run, even if
    # another reachable standalone DAG node repeats its session and run ID.
    ancestors: set[str] = set()
    cur = root
    while cur != EMPTY_ROOT:
        _track(files, dag.nodes_dir, cur, ".json")
        node = dag._read_node(cur) if pending else dag.read_node(cur)
        if node["kind"] == "approval_verified":
            body = node["payload"]
            # A standalone unbound annotation is not a signed approval. It
            # cannot satisfy a missing daemon node or enter a paired write.
            if pending or "event_sha256" in body or "plan_id" in body:
                _require(
                    not node["parents"]
                    and not node["objects"]
                    and approvals.pop(body.get("event_sha256"), None) == body
                )
        if bindings and cur == bindings[-1].node:
            if node["kind"] in _RUNS:
                ancestors.discard(cur)
            ancestors.update(node["parents"])
            _check_pair(
                conn,
                dag,
                bindings.pop(),
                node,
                publishing=pending is not None,
                inputs=inputs,
            )
        elif bindings and not _standalone(node):
            raise ValueError("Unmatched DAG publication")
        else:
            if cur in required and node["kind"] in _RUNS:
                ancestors.discard(cur)
            _match_legacy(dag, node, cur, required, plans, branches)
        for obj in node["objects"]:
            if pending is None or cur != pending.node:
                _track(files, dag.objects_dir, obj)
        cur = node["previous"]
    _require(not ancestors and not approvals)
    if bindings or required or plans or branches:
        raise ValueError("Unreachable legacy DAG publication requires reconciliation")
    return files


def check_history(
    conn: sqlite3.Connection,
    dag: ExecutionDAG,
    ledger_id: str,
    tip: tuple[int, str],
    root: str,
    visible: Visibility,
) -> VerifiedPublication:
    files = _walk_history(conn, dag, ledger_id, root, visible)
    if files:
        dag.verify_root()
    proof = VerifiedPublication(tip, root, ledger_id, files)
    if not proof.current(tip, dag.head(), ledger_id):
        raise ValueError("Publication changed during verification")
    return proof
