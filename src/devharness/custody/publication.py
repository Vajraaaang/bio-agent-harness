"""Cross-check V2 paired publications and explicitly bound historical references."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devharness.custody.canonical import DIGEST_RE, parse_strict_json, sha256_json
from devharness.custody.dag import EMPTY_ROOT, ExecutionDAG, PublicationIntent

_RUNS = {"run_completed", "run_failed", "run_cancelled", "run_abstained"}
_BRANCHES = {"branch_created", "branch_retired"}
_PAIRED = _RUNS | _BRANCHES | {"branch_backtrack", "plan_frozen"}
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
) -> tuple[set[str], set[str], BranchEvents]:
    references: set[str] = set()
    plans: set[str] = set()
    branches: BranchEvents = {}
    it = iter(bindings)
    binding = next(it, None)
    for seq, sid, kind, raw in conn.execute(
        "SELECT seq,session_id,kind,payload_json FROM events ORDER BY seq"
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
                references.add(str(payload["dag_node_sha256"]))
        elif kind == "plan_frozen":
            # V2 runtime freezes serialize the ExecutionRequest. Relational-only
            # legacy records do not contain the execution request fields.
            row = conn.execute(
                "SELECT plan_json FROM plans WHERE plan_id=?", (payload["plan_id"],)
            ).fetchone()
            if row and "branch_id" in payload and "design_regime" in parse_strict_json(row[0]):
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
        parent = dag.read_node(digest)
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
    required: set[str],
    plans: set[str],
    branches: BranchEvents,
) -> None:
    kind, body = node["kind"], node["payload"]
    if "publication_ledger" in node:
        raise ValueError("Missing SQL publication")
    if kind == "plan_frozen":
        plan = sha256_json(body)
        if plan not in plans:
            raise ValueError("Missing SQL plan publication")
        plans.remove(plan)
    if (
        kind == "branch_backtrack" or (kind in _RUNS and "recorded_at" in body)
    ) and key not in required:
        raise ValueError("Missing SQL run or backtrack publication")
    required.discard(key)
    _cover_branch(dag, branches, node)


def check_history(
    conn: sqlite3.Connection, dag: ExecutionDAG, ledger_id: str, tip: tuple[int, str], root: str
) -> VerifiedPublication:
    bindings = _bindings(conn, ledger_id)
    required, plans, branches = _legacy_events(conn, bindings)
    files: dict[Path, Stamp] = {}
    cur = root
    while cur != EMPTY_ROOT:
        _track(files, dag.nodes_dir, cur, ".json")
        node = dag.read_node(cur)
        kind = node["kind"]
        if bindings and cur == bindings[-1].node:
            if (
                kind not in _PAIRED
                or node.get("publication_ledger", ledger_id) != ledger_id
                or node["previous"] != bindings.pop().previous
            ):
                raise ValueError("Divergent paired DAG publication")
        elif bindings and not _standalone(node):
            raise ValueError("Unmatched DAG publication")
        else:
            _match_legacy(dag, node, cur, required, plans, branches)
        for obj in node["objects"]:
            _track(files, dag.objects_dir, obj)
        cur = node["previous"]
    if bindings or required or plans or branches:
        raise ValueError("Unreachable legacy DAG publication requires reconciliation")
    if files:
        dag.verify_root()
    proof = VerifiedPublication(tip, root, ledger_id, files)
    if not proof.current(tip, dag.head(), ledger_id):
        raise ValueError("Publication changed during verification")
    return proof
