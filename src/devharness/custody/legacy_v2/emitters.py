"""Bindings for the separate branch, daemon and public MCP emitters in V2."""

import sqlite3
from dataclasses import dataclass

from devharness.custody.canonical import sha256_json
from devharness.custody.v3.codec import Fields, require

WRAPPERS = {
    "branch_manage_create": "branch_created",
    "branch_manage_retire": "branch_retired",
    "branch_manage_backtrack": "branch_backtrack",
    "branch_manage_compare": "branch_comparison",
}


@dataclass(frozen=True)
class Event:
    seq: int
    sid: str
    kind: str
    body: Fields
    digest: str


def daemon_approval(event: Event) -> bool:
    """Workspace operations chain the full signature in lieu of a daemon node."""
    common = {
        "approval_id",
        "plan_id",
        "plan_sha256",
        "role",
        "signer_id",
        "key_id",
        "public_key_sha256",
    }
    signed = common | {"nonce", "signature", "approval_sha256"}
    require(set(event.body) in (common, common | {"approval_sha256"}, signed), "INPUT_MISMATCH")
    return set(event.body) != signed


def receipt(event: Event) -> None:
    body = {k: v for k, v in event.body.items() if k != "receipt_sha256"}
    require(
        event.body["receipt_sha256"]
        == sha256_json(dict(kind=event.kind, payload=body, clinical_release_allowed=False)),
        "INPUT_MISMATCH",
    )


class Branches:
    def __init__(self, db: sqlite3.Connection, chain: dict[str, Fields]) -> None:
        self.chain = chain
        self.position = {key: i for i, key in enumerate(reversed(chain))}
        self.events: dict[tuple[str, str, str], Event] = {}
        self.bound: dict[str, Event] = {}
        self.wrapped: set[str] = set()
        self.covered: set[int] = set()
        self.details = {
            bid: (parent, title, created)
            for bid, parent, title, created in db.execute(
                "SELECT branch_id,parent_branch_id,title,created_at FROM branches"
            )
        }
        self.edges: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for (
            sid,
            bid,
            kind,
            source,
        ) in db.execute("""SELECT session_id,target_id,source_kind,source_id
            FROM dependency_edges WHERE target_kind='branch' AND edge_use='compute'
            AND source_kind IN ('branch','artifact','run') ORDER BY rowid"""):
            self.edges.setdefault((sid, bid), []).append((kind, source))

    def record(self, event: Event) -> None:
        data = event.body
        key = event.kind, event.sid, data["branch_id"]
        require(key not in self.events)
        self.events[key] = event
        if event.kind == "branch_created":
            parent = data.get("fork_from_dag_node")
            run = data.get("fork_from_run_id")
            require(not run or parent, "UNKNOWN_HISTORY")
            if parent is not None:
                fork = self.chain[parent]["payload"]
                require(
                    fork["session_id"] == event.sid and (run is None or fork["run_id"] == run),
                    "INPUT_MISMATCH",
                )

    def creation(self, sid: str, bid: str, artifact_ids: list[str], node: Fields) -> Event:
        event = self.events["branch_created", sid, bid]
        data = event.body
        parent = data.get("fork_from_dag_node")
        require(node["parents"] == ([parent] if parent else []) and not node["objects"])
        expected = [
            (kind, key)
            for kind, key in (
                ("branch", data["parent_branch_id"]),
                ("run", data.get("fork_from_run_id")),
            )
            if key is not None
        ]
        expected.extend(("artifact", key) for key in artifact_ids)
        require(self.edges.get((sid, bid), []) == expected, "INPUT_MISMATCH")
        require(event.seq not in self.covered, "INPUT_MISMATCH")
        self.covered.add(event.seq)
        return event

    def direct(self, key: str) -> None:
        node = self.chain[key]
        kind = node["kind"]
        body = node["payload"]
        sid, bid = body["session_id"], body["branch_id"]
        event = self.events[kind, sid, bid]
        data = event.body
        expected: Fields = dict(
            session_id=sid,
            branch_id=bid,
            reason=data.get("reason", ""),
            clinical_release_allowed=False,
        )
        if kind == "branch_created":
            self.creation(sid, bid, body["from_artifact_ids"], node)
            expected.update(
                parent_branch_id=data["parent_branch_id"],
                from_run_id=data.get("fork_from_run_id"),
                from_artifact_ids=body["from_artifact_ids"],
            )
        else:
            require(not node["parents"] and not node["objects"] and event.seq not in self.covered)
            expected.update(
                superseded_by_branch_id=data.get("superseded_by_branch_id"),
                retired_runs=body["retired_runs"],
            )
            self.covered.add(event.seq)
        require(body == expected, "INPUT_MISMATCH")
        self.bound[key] = event

    def referenced(self, event: Event, key: str) -> None:
        require(key not in self.bound)
        self.bound[key] = event
        if event.kind == "branch_backtrack":
            body = self.chain[key]["payload"]
            created = self.creation(
                event.sid, body["new_branch_id"], body["from_artifact_ids"], self.chain[key]
            )
            require(
                created.seq < event.seq
                and created.body["parent_branch_id"] == body["source_branch_id"]
                and created.body["title"] == body["title"]
                and created.body.get("reason") == body["reason"]
                and created.body.get("fork_from_run_id") == body["from_run_id"]
            )
            if body["retire_source"]:
                retired = self.events["branch_retired", event.sid, body["source_branch_id"]]
                require(
                    created.seq < retired.seq < event.seq
                    and retired.seq not in self.covered
                    and retired.body["superseded_by_branch_id"] == body["new_branch_id"]
                    and retired.body["reason"] == body["reason"]
                )
                self.covered.add(retired.seq)

    def fields(self, event: Event) -> Fields:
        data = event.body
        bid = data["branch_id"]
        parent, title, created = self.details[bid]
        common: Fields = dict(
            session_id=event.sid,
            branch_id=bid,
            parent_branch_id=parent,
            title=title,
            reason=data.get("reason", ""),
            event_seq=event.seq,
            head_sha256=event.digest,
        )
        if event.kind == "branch_created":
            return dict(
                common,
                status="active",
                created_at=created,
                fork_from_run_id=data.get("fork_from_run_id"),
                fork_from_dag_node=data.get("fork_from_dag_node"),
            )
        return dict(
            common, status="retired", superseded_by_branch_id=data.get("superseded_by_branch_id")
        )

    def wrapper(self, event: Event, outer: str) -> None:
        data = event.body
        key = data["dag_node_sha256"]
        node = self.chain[key]
        inner = self.bound[key]
        require(
            key not in self.wrapped
            and self.position[key] < self.position[outer]
            and inner.sid == event.sid
            and inner.seq < event.seq
            and node["kind"] == WRAPPERS[event.kind],
            "INPUT_MISMATCH",
        )
        self.wrapped.add(key)
        body = node["payload"]
        if event.kind == "branch_manage_compare":
            require(
                all(
                    data[k] == v
                    for k, v in body.items()
                    if k not in ("session_id", "clinical_release_allowed")
                ),
                "INPUT_MISMATCH",
            )
            return
        expected: Fields = dict(
            clinical_release_allowed=False,
            dag_node_sha256=key,
            receipt_sha256=data["receipt_sha256"],
        )
        if event.kind == "branch_manage_backtrack":
            created = self.events["branch_created", event.sid, body["new_branch_id"]]
            retired = (
                self.fields(self.events["branch_retired", event.sid, body["source_branch_id"]])
                if body["retire_source"]
                else None
            )
            expected.update(
                branch=self.fields(created),
                retired_source=retired,
                event_seq=inner.seq,
                from_dag_node=created.body.get("fork_from_dag_node"),
                invalidation_impact=data["invalidation_impact"],
            )
            for field in (
                "from_run_id",
                "from_artifact_ids",
                "backtrack_trigger",
                "failed_run_id",
                "defect_code",
            ):
                expected[field] = body[field]
        else:
            expected.update(self.fields(inner))
            if event.kind == "branch_manage_create":
                expected.update(from_artifact_ids=body["from_artifact_ids"])
            else:
                expected.update(
                    retired_runs=body["retired_runs"],
                    invalidation_impact=data["invalidation_impact"],
                )
        require(sha256_json(data) == sha256_json(expected), "INPUT_MISMATCH")

    def unresolved(self) -> tuple[str, ...]:
        ambiguous = set()
        for (kind, sid, bid), event in self.events.items():
            if event.seq not in self.covered:
                require(
                    kind != "branch_created" or not self.edges.get((sid, bid)), "UNKNOWN_HISTORY"
                )
                ambiguous.add(bid)
        return tuple(sorted(ambiguous))


class AimReceipts:
    """Match public summaries to prior underlying events, never to the final aim row."""

    def __init__(self) -> None:
        self.pending: dict[tuple[str, str, str], Fields] = {}
        self.approval: tuple[str, str] | None = None

    def observe(self, event: Event) -> None:
        sid, kind, d = event.sid, event.kind, event.body
        if self.approval is not None:
            require(
                kind in ("epistemic_transition", "approval_verified")
                and (sid, d["plan_id"]) == self.approval,
                "INPUT_MISMATCH",
            )
        if kind == "approval_verified" and not daemon_approval(event):
            self.approval = (sid, d["plan_id"])
        elif kind == "epistemic_transition":
            self.approval = None
            self.pending[sid, "aim_transition", d["aim_id"]] = dict(
                aim_id=d["aim_id"],
                claim_tier=d["claim_tier"],
                epistemic_state=d["to_state"],
                disposition=d["disposition"],
            )
        elif kind == "aim_proposed":
            self.pending[sid, "aim_propose", d["aim_id"]] = dict(
                aim_id=d["aim_id"],
                branch_id=d["branch_id"],
                claim_tier="none",
                epistemic_state="E0",
            )
        elif kind == "plan_frozen":
            self.pending[sid, "plan_freeze", d["plan_id"]] = dict(
                plan_id=d["plan_id"],
                plan_sha256=d["plan_sha256"],
                kernel_id=d["kernel_id"],
                calibration_status=d["calibration_status"],
                clinical_release_allowed=False,
            )
        elif kind in ("aim_propose", "aim_transition", "plan_freeze"):
            field, rev = (
                ("plan_id", "session_revision") if kind == "plan_freeze" else ("aim_id", "revision")
            )
            expected = self.pending.pop((sid, kind, d[field]))
            require(
                type(d[rev]) is int
                and d[rev] > 0
                and d == expected | {rev: d[rev], "receipt_sha256": d["receipt_sha256"]},
                "INPUT_MISMATCH",
            )
