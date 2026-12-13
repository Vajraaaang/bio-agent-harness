import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal

from ..contracts.make_vectors import uid
from ..contracts.pipeline import Pipeline
from .fixtures import ACTOR, TOKEN, Double, build, ids, proposal, ready, rewrite


@pytest.fixture(scope="module")
def signed() -> Pipeline:
    return build()


def test_commit_and_replay(tmp_path: Path, signed: Pipeline) -> None:
    policy = Double()
    store = ready(tmp_path / "domain", signed, policy)
    request = proposal(signed)
    assert store.publish(ACTOR, TOKEN, request) == request.commit
    original = store.prefix()
    assert original.event == ids(signed)["Event"]
    assert original.execution == ids(signed)["DagNode"]
    assert store.publish(ACTOR, TOKEN, request) == request.commit
    assert store.prefix() == original
    with sqlite3.connect(store.database) as db:
        assert db.execute("pragma journal_mode").fetchone() == ("wal",)
        for table in ("winners", "outbox", "receipts", "outputs", "events", "results"):
            assert db.execute(f"select count(*) from {table}").fetchone() == (1,)
        assert db.execute("select status from winners").fetchone() == ("COMMITTED_RESTRICTED",)
    policy.denied = "replay"
    with pytest.raises(Refusal, match="FORBIDDEN"):
        store.publish(ACTOR, TOKEN, request)


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("Task", "state", "CANCELLED"),
        ("Task", "state", "FAILED"),
        ("Task", "id", uid(912)),
        ("Task", "revision", 2),
        ("Task", "step_id", uid(11)),
        ("Task", "attempt_id", uid(902)),
        ("Task", "generation", 2),
        ("Attempt", "task_generation", 2),
        ("Attempt", "task_revision", 2),
        ("ReceiptBody", "task_id", uid(921)),
        ("ReceiptBody", "revision", 3),
        ("Event", "previous_event_sha256", "budget"),
        ("Event", "domain_sequence", 2),
        ("WitnessAppend", "domain_sequence", 2),
        ("DagNode", "previous", "budget"),
        ("Event", "entity_id", uid(913)),
        ("Event", "entity_revision", 2),
        ("Receipt", "actor_id", uid(94)),
        ("Command", "scope_id", uid(943)),
        ("DagNode", "objects", "input"),
        ("Task", "plan", "other_plan"),
        ("Task", "workflow", "other_workflow"),
        ("WitnessAppend", "expected_previous_digest", "budget"),
        ("WitnessAppend", "exposure_registry_digest", "budget"),
    ],
)
def test_rehashed_controls(
    tmp_path: Path, signed: Pipeline, kind: str, field: str, value: object
) -> None:
    p = deepcopy(signed)
    store = ready(tmp_path / "domain", p, Double())
    changes = {
        "budget": p.add("Genesis", kind="budget"),
        "input": p.body(ids(p)["Invocation"])["resolved_input_objects"],
        "other_plan": p.add("FrozenPlan", **(p.body(p.plan) | {"revision": 2})),
        "other_workflow": p.add(
            "WorkflowTemplate", **(p.body(p.body(p.plan)["workflow"]) | {"revision": 2})
        ),
    }
    rewrite(p, kind, field, changes.get(str(value), value))
    prefix = kind == "WitnessAppend" or field in (
        "previous_event_sha256",
        "previous",
        "domain_sequence",
    )
    code = "PREFIX_DIVERGENCE" if prefix else "INVALID_RESULT"
    with pytest.raises(Refusal, match=f"^{code}$"):
        store.publish(ACTOR, TOKEN, proposal(p))
    with sqlite3.connect(store.database) as db:
        for table in ("winners", "events", "outbox", "outputs", "receipts", "results"):
            assert db.execute(f"select count(*) from {table}").fetchone() == (0,)
        assert db.execute("select code from refusals").fetchone() == (code,)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("cancel", "SCOPE_FENCED"),
        ("fail", "SCOPE_FENCED"),
        ("epoch", "STALE_LEASE"),
        ("expired", "STALE_LEASE"),
        ("token", "STALE_LEASE"),
        ("correct", "SNAPSHOT_MISMATCH"),
        ("revoked", "AUTHORIZATION_REQUIRED"),
        ("verified", "VERIFICATION_REQUIRED"),
        ("revision", "STALE_REVISION"),
        ("worker", "STALE_LEASE"),
    ],
)
def test_live_guards(tmp_path: Path, signed: Pipeline, change: str, code: str) -> None:
    p = deepcopy(signed)
    policy = Double()
    store = ready(tmp_path / "domain", p, policy)
    token = TOKEN
    if change in ("cancel", "fail"):
        store.fence(
            ACTOR,
            uid(70),
            1,
            uid(60),
            "CANCEL_REQUESTED" if change == "cancel" else "FAILED",
            "CANCEL_DENIED" if change == "cancel" else "INVALID_RESULT",
        )
    elif change == "epoch":
        store.takeover(ACTOR, 1)
    elif change == "expired":
        policy.now = "2030-01-01T00:01:30.000000Z"
    elif change == "correct":
        store.advance(ACTOR, uid(8), 1)
    elif change == "token":
        token = b"!" * 32
    elif change == "revision":
        rewrite(p, "Command", "expected_revision", 2)
    elif change == "worker":
        rewrite(p, "Attempt", "worker_id", uid(111))
    else:
        policy.denied = "authorized" if change == "revoked" else change
    with pytest.raises(Refusal, match=f"^{code}$"):
        store.publish(ACTOR, token, proposal(p))
    with sqlite3.connect(store.database) as db:
        assert db.execute("select count(*) from winners").fetchone() == (0,)
        assert db.execute("select count(*) from attempts").fetchone() == (1,)


def test_raced_writers_and_changed_payload(tmp_path: Path, signed: Pipeline) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    from ..contracts.schema import STAMP

    policy = Double(now="2030-01-01T00:00:30.000000Z")
    both = Barrier(2)
    writing, release = Event(), Event()

    def hook(point: str) -> None:
        if point == "verified":
            both.wait(timeout=10)
        if point == "before_publish_commit":
            writing.set()
            assert release.wait(10)

    store = ready(tmp_path / "domain", signed, policy, hook)
    p = deepcopy(signed)
    for name, field in (
        ("Publication", "committed_at"),
        ("Receipt", "recorded_at"),
        ("Event", "created_at"),
    ):
        rewrite(p, name, field, STAMP.replace(".000000", ".100000"))

    def send(candidate: Pipeline) -> str:
        try:
            return store.publish(ACTOR, TOKEN, proposal(candidate))
        except Refusal as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = [pool.submit(send, candidate) for candidate in (signed, p)]
        assert writing.wait(10)
        try:
            with sqlite3.connect(store.database) as db:
                assert db.execute("SELECT count(*) FROM winners").fetchone() == (0,)
                assert db.execute("SELECT count(*) FROM receipts").fetchone() == (0,)
        finally:
            release.set()
        results = {f.result() for f in replies}
    assert len(results) == 2 and "KEY_CONFLICT" in results
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT count(*) FROM winners").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM outbox").fetchone() == (1,)


@pytest.mark.parametrize("change", ["correction", "cancel", "swap"])
def test_race_after_verification(tmp_path: Path, signed: Pipeline, change: str) -> None:
    from hashlib import sha256

    def hook(point: str) -> None:
        if point != "verified":
            return
        if change == "correction":
            store.advance(ACTOR, uid(8), 1)
        elif change == "cancel":
            store.fence(ACTOR, uid(70), 1, uid(60), "CANCEL_REQUESTED", "SCOPE_FENCED")
        else:
            obj = tmp_path / "domain/objects" / sha256(b"\x01").hexdigest()
            obj.chmod(0o600)
            obj.write_bytes(b"x")
            obj.chmod(0o400)

    store = ready(tmp_path / "domain", signed, Double(), hook)
    code = {"swap": "INPUT_MISMATCH", "correction": "SNAPSHOT_MISMATCH", "cancel": "SCOPE_FENCED"}
    with pytest.raises(Refusal, match=code[change]):
        store.publish(ACTOR, TOKEN, proposal(signed))
    assert store.prefix().sequence == 0


def test_replay_checks_current_authority(tmp_path: Path, signed: Pipeline) -> None:
    policy = Double()
    store = ready(tmp_path / "domain", signed, policy)
    store.publish(ACTOR, TOKEN, proposal(signed))
    policy.denied = "authorized"
    with pytest.raises(Refusal, match="AUTHORIZATION_REQUIRED"):
        store.publish(ACTOR, TOKEN, proposal(signed))
    policy.denied = ""
    store.advance(ACTOR, uid(8), 1)
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        store.publish(ACTOR, TOKEN, proposal(signed))
    assert store.prefix().sequence == 1


def test_distinct_commands_cannot_win_twice(tmp_path: Path, signed: Pipeline) -> None:
    store = ready(tmp_path / "domain", signed, Double())
    store.publish(ACTOR, TOKEN, proposal(signed))
    other = deepcopy(signed)
    rewrite(other, "Command", "idempotency_key", uid(999))
    with pytest.raises(Refusal, match="STALE_REVISION"):
        store.publish(ACTOR, TOKEN, proposal(other))
    rewrite(other, "Command", "expected_revision", 2)
    with pytest.raises(Refusal, match="ALREADY_PUBLISHED"):
        store.publish(ACTOR, TOKEN, proposal(other))
    assert store.prefix().sequence == 1


def test_expiry_right_before_commit(tmp_path: Path, signed: Pipeline) -> None:
    policy = Double()

    def pause(point: str) -> None:
        if point == "before_publish_commit":
            policy.now = "2030-01-01T00:01:30.000000Z"

    store = ready(tmp_path / "domain", signed, policy, pause)
    with pytest.raises(Refusal, match="STALE_LEASE"):
        store.publish(ACTOR, TOKEN, proposal(signed))
    assert store.prefix().sequence == 0


def test_authority_cannot_move(tmp_path: Path, signed: Pipeline) -> None:
    from devharness.custody.v3.store import Store

    from .fixtures import CODEC

    policy = Double()
    ready(tmp_path / "primary", signed, policy)
    with pytest.raises(Refusal, match="WRONG_DOMAIN"):
        Store.create(tmp_path / "clone", CODEC, policy)
    assert not (tmp_path / "clone").exists()
