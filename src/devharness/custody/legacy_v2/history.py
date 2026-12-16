"""Reconcile original V2 objects independently of the relational replay."""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from devharness.custody.canonical import canonical_json_bytes, parse_strict_json, sha256_json
from devharness.custody.dag import EMPTY_ROOT, ExecutionDAG
from devharness.custody.trust import TrustedSigner, public_key_fingerprint, verify_approval
from devharness.custody.v3.codec import Fields, digest_key, require

from .emitters import WRAPPERS, AimReceipts, Branches, Event, daemon_approval, receipt
from .snapshot import DAG, Member


@dataclass(frozen=True)
class KeyHistory:
    keys: tuple[TrustedSigner, ...] = ()
    revoked: tuple[str, ...] = ()


def approvals(db: sqlite3.Connection, keys: KeyHistory) -> tuple[tuple[str, str], ...]:
    results = []
    for row in db.execute("SELECT * FROM approvals ORDER BY event_seq"):
        fp = row["public_key_sha256"]
        matches = [
            k
            for k in keys.keys
            if k.key_id == row["key_id"] and public_key_fingerprint(k.public_key_pem) == fp
        ]
        status = "unverified"
        if matches:
            require(len(matches) == 1, "IDENTITY_CONFLICT")
            payload = parse_strict_json(row["payload_json"])
            result = verify_approval(
                plan_sha256=row["plan_sha256"],
                plan_id=row["plan_id"],
                session_id=payload["session_id"],
                approval=dict(payload=payload, signature=row["signature"]),
                signers=matches,
                now=datetime.fromisoformat(row["verified_at"]),
            )
            require(result["approval_sha256"] == row["approval_sha256"])
            status = "verified"
        results.append((row["approval_id"], status + ("_revoked" if fp in keys.revoked else "")))
    return tuple(results)


def artifacts(db: sqlite3.Connection, members: tuple[Member, ...]) -> dict[str, str]:
    by_name = {m.name: m for m in members}
    hashes = {}
    for aid, name, expected in db.execute("SELECT artifact_id,relative_path,sha256 FROM artifacts"):
        require(name in by_name, "MISSING_OBJECT")
        actual = by_name[name].digest
        if actual is None:
            tree = sha256(b"devharness.dirtree.v1\0")
            for path in sorted(Path(n) for n in by_name if n.startswith(name + "/")):
                digest = by_name[str(path)].digest
                if digest:
                    tree.update(
                        str(path.relative_to(name)).encode() + b"\0" + digest.encode() + b"\0"
                    )
            actual = tree.hexdigest()
        require(expected == actual, "INPUT_MISMATCH")
        hashes[aid] = expected
    return hashes


def nodes(root: Path, members: tuple[Member, ...]) -> tuple[str, dict[str, Fields]]:
    dag = ExecutionDAG(root / DAG, read_only=True)
    paths = {m.name for m in members if m.digest and m.name.startswith(DAG + "/")}
    if DAG + "/root.sha256" not in paths:
        require(paths <= {DAG + "/dag.lock"}, "UNKNOWN_HISTORY")
        return EMPTY_ROOT, {}
    ok, count = dag.verify_root()
    require(ok and count > 0, "UNKNOWN_HISTORY")
    chain: dict[str, Fields] = {}
    cur = head = dag.head()
    used = {DAG + "/root.sha256", DAG + "/dag.lock"}
    while cur != EMPTY_ROOT:
        item = dag.read_node(cur)
        require(
            item.pop("node_sha256") == cur
            and sha256_json(item) == cur
            and item["schema_version"] == "devharness.dag-node/2"
            and type(item["payload"]) is dict
            and type(item["kind"]) is str
        )
        require(not set(item["parents"]).intersection(chain) and cur not in item["parents"])
        require(len(set(item["parents"])) == len(item["parents"]))
        require(item["payload"].get("clinical_release_allowed", False) is False)
        used.add(f"{DAG}/nodes/{cur}.json")
        used.update(f"{DAG}/objects/{obj}" for obj in item["objects"])
        chain[cur] = item
        cur = item["previous"]
    require(paths <= used, "UNKNOWN_HISTORY")
    return head, chain


def link_run(
    db: sqlite3.Connection, node: Fields, event: Fields, sid: str, hashes: dict[str, str]
) -> None:
    row = db.execute(
        """SELECT receipt_json,r.plan_sha256,tasks_json,p.branch_id,p.aim_id
        FROM runs r JOIN plans p ON p.plan_id=r.plan_id WHERE run_id=?""",
        (event["run_id"],),
    ).fetchone()
    require(row is not None)
    body = parse_strict_json(row[0])
    require(
        canonical_json_bytes(body) == canonical_json_bytes(node["payload"])
        and sha256_json(body) == event["receipt_sha256"]
        and node["objects"] == [digest_key(body["result_sha256"])]
        and body["session_id"] == sid
        and body["schema_version"] == "devharness.receipt/2"
        and body["workspace_mode"] == "public_only"
        and body["branch_id"] == row[3]
        and body.get("aim_id") == row[4]
        and body["status"] == event["status"]
        and body.get("plan_sha256", row[1]) == row[1],
        "INPUT_MISMATCH",
    )
    for key in ("branch_id", "parent_run_id", "cache_source_run_id", "step_name"):
        if key in body and key in event:
            require(body[key] == event[key], "INPUT_MISMATCH")
    for aid in body.get("input_artifact_ids", []):
        require(aid in hashes, "MISSING_OBJECT")
    for field, value in body.items():
        if field.endswith("_id") and field[:-3] + "_sha256" in body and field != "plan_id":
            require(hashes.get(value) == body[field[:-3] + "_sha256"], "INPUT_MISMATCH")
    for task in parse_strict_json(row[2]):
        require(task["status"] == body["status"])


RUN_KINDS = {"run_failed", "run_abstained", "run_cancelled", "run_completed"}


def link_node(
    db: sqlite3.Connection, event: Event, branches: Branches, hashes: dict[str, str]
) -> str:
    data = event.body.copy()
    key = data.pop("dag_node_sha256", None)
    require(key in branches.chain, "UNKNOWN_HISTORY")
    node = branches.chain[key]
    kind = event.kind
    require(node["kind"] == ("branch_comparison" if kind == "branch_compared" else kind))
    if kind in RUN_KINDS:
        link_run(db, node, data, event.sid, hashes)
    else:
        require(
            sha256_json(node["payload"]) == sha256_json(data) and data["session_id"] == event.sid
        )
        if kind == "branch_compared":
            require(node["objects"] == [data["table_sha256"]] == [hashes[data["table_id"]]])
        branches.referenced(event, key)
    return digest_key(key)


def _check_paired_nodes(db: sqlite3.Connection, chain: dict[str, Fields]) -> None:
    """Require the exact V2 publication bytes when the writer supplied a binding."""
    ledger_id = db.execute("SELECT ledger_id FROM ledger_meta WHERE singleton=1").fetchone()[0]
    expected = []
    for (raw,) in db.execute(
        "SELECT payload_json FROM events WHERE kind='dag_publication' ORDER BY seq DESC"
    ):
        intent = parse_strict_json(raw)
        key = intent["node"]
        require(intent["ledger_id"] == ledger_id and key in chain, "UNKNOWN_HISTORY")
        require(chain[key]["previous"] == intent["previous"], "INPUT_MISMATCH")
        expected.append(key)
    bound = set(expected)
    actual = [key for key, node in chain.items() if "publication_ledger" in node or key in bound]
    require(
        actual == expected
        and all(chain[key].get("publication_ledger", ledger_id) == ledger_id for key in actual),
        "UNKNOWN_HISTORY",
    )


def reconcile(
    db: sqlite3.Connection, chain: dict[str, Fields], hashes: dict[str, str]
) -> tuple[str, ...]:
    branches = Branches(db, chain)
    loose: dict[tuple[str, str], list[str]] = defaultdict(list)
    remaining = set(chain)
    for key, node in chain.items():
        if not node["parents"] and not node["objects"]:
            loose[node["kind"], sha256_json(node["payload"])].append(key)

    def take(kind: str, payload: Fields) -> str:
        matches = loose[kind, sha256_json(payload)]
        require(matches, "UNKNOWN_HISTORY")
        key = matches.pop()
        remaining.remove(key)
        return digest_key(key)

    aims = AimReceipts()
    wrappers = []
    for seq, sid, kind, raw, event_hash in db.execute(
        "SELECT seq,session_id,kind,payload_json,event_sha256 FROM events ORDER BY seq"
    ):
        data = parse_strict_json(raw)
        require(type(data) is dict and canonical_json_bytes(data) == raw.encode())
        event = Event(seq, sid, kind, data, event_hash)
        aims.observe(event)
        if kind in ("branch_created", "branch_retired"):
            branches.record(event)
        elif kind in RUN_KINDS or kind in ("branch_compared", "branch_backtrack"):
            remaining.remove(link_node(db, event, branches, hashes))
        elif kind == "approval_verified":
            if daemon_approval(event):
                take(
                    kind,
                    dict(
                        approval_id=data["approval_id"],
                        plan_id=data["plan_id"],
                        role=data["role"],
                        event_sha256=event_hash,
                    ),
                )
        elif kind == "plan_frozen":
            take(kind, data)
        elif kind in WRAPPERS or "receipt_sha256" in data:
            receipt(event)
            outer = take(kind, data)
            if kind in WRAPPERS:
                wrappers.append((event, outer))
            else:
                require("dag_node_sha256" not in data)
        else:
            require("dag_node_sha256" not in data)
    require(aims.approval is None, "UNKNOWN_HISTORY")
    for key in remaining:
        require(chain[key]["kind"] in ("branch_created", "branch_retired"), "UNKNOWN_HISTORY")
        branches.direct(key)
    for event, outer in wrappers:
        branches.wrapper(event, outer)
    unresolved = branches.unresolved()
    # Preserve the original unresolved (non-migratable) disposition for
    # parentless branches in an empty archive. No node is inferred.
    if chain or not unresolved:
        _check_paired_nodes(db, chain)
    return unresolved
