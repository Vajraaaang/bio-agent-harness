"""RET-02/05. Match durable SQL operations and published nodes independently."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.canonical import sha256_json
from devharness.custody.dag import PENDING, ExecutionDAG, Publication
from devharness.custody.epistemic import (
    backtrack_branch,
    fork_branch,
    propagate_invalidation,
    retire_branch_with_invalidation,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


@pytest.fixture
def runner(tmp_path: Path) -> RuntimeExecutor:
    root = tmp_path.resolve() / "ws"
    policy = init_workspace_policy(root, "public_only")
    state = root / ".devharness-daemon"
    ledger = CustodyLedger(state / "devharness.sqlite3", workspace_mode="public_only")
    ledger.create_session(session_id="s", title="Example", workspace_mode="public_only")
    return RuntimeExecutor(
        workspace=root,
        ledger=ledger,
        dag=ExecutionDAG(state / "dag"),
        policy=policy,
        tier1_handlers={"matrix_audit": lambda: {"observed": 1}},
    )


def _request() -> ExecutionRequest:
    return ExecutionRequest(
        session_id="s",
        branch_id="s:main",
        execution_lane="tier1_curated",
        kernel_id="matrix_audit",
        purpose="exploratory",
    )


def _publish(ex: RuntimeExecutor, kind: str, run: str) -> None:
    if kind == "plan_frozen":
        ex.freeze_plan(_request())
    elif kind == "run_completed":
        ex.execute_tier1(_request().model_copy(update={"parent_run_id": run}))
    elif kind == "branch_created":
        fork_branch(
            ex.ledger,
            ex.dag,
            session_id="s",
            branch_id="B",
            title="B",
            parent_branch_id="s:main",
            from_run_id=run,
        )
    elif kind == "branch_retired":
        retire_branch_with_invalidation(ex.ledger, ex.dag, session_id="s", branch_id="s:main")
    else:
        backtrack_branch(
            ex.ledger,
            ex.dag,
            session_id="s",
            source_branch_id="s:main",
            new_branch_id="B",
            title="B",
            reason="review",
            from_run_id=run,
        )


def _predecessor(ledger: CustodyLedger, pending: bool) -> Any:
    """Reproduce the old commit order with authentic event hashes in a disposable workspace."""

    @contextmanager
    def publish(
        dag: ExecutionDAG, session_id: str
    ) -> Iterator[tuple[sqlite3.Connection, Publication]]:
        stage = Publication(dag)
        with ledger.transaction() as conn:
            stage.ledger_id = ledger._ledger_id(conn)
            before = ledger._tip(conn)
            yield conn, stage
            assert stage.record is not None
            intent = stage.record.prepare(stage.ledger_id, before, ledger._tip(conn), stage.result)
            ledger.append_event(
                conn, session_id=session_id, kind="dag_publication", payload=intent.model_dump()
            )
        if pending:
            stage.record.abort()  # durable intent, process exited before root installation
        else:
            stage.record.commit()

    return publish


@pytest.mark.parametrize("phase", ["live", "settled", "pending"])
@pytest.mark.parametrize(
    ("kind", "delta"),
    [
        ("plan_frozen", {"plan_id": "another"}),
        ("run_completed", {"run_id": "another"}),
        ("run_completed", {"remove_parents": True}),
        ("branch_created", {"from_artifact_ids": ["unrecorded"]}),
        ("branch_retired", {"retired_runs": []}),
        ("branch_backtrack", {"reason": "unrelated"}),
    ],
)
def test_wrong_operation(
    runner: RuntimeExecutor, kind: str, delta: dict[str, Any], phase: str
) -> None:
    ex = runner
    run = ex.execute_tier1(_request()).run_id
    initial = ex.ledger.verify_workspace(ex.dag)
    stage = Publication.stage

    def substitute(self: Publication, *, payload: dict[str, Any], **kwargs: Any) -> str:
        if delta.get("remove_parents"):
            kwargs["parents"] = ()
        else:
            payload = payload | delta
        return stage(self, payload=payload, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Publication, "stage", substitute)
        if phase == "live":
            with pytest.raises(ValueError, match="publication"):
                _publish(ex, kind, run)
            assert ex.ledger.verify_workspace(ex.dag) == (
                *initial[:3],
                int(kind == "run_completed"),
            )
            return
        patch.setattr(ex.ledger, "publication", _predecessor(ex.ledger, phase == "pending"))
        _publish(ex, kind, run)
    root = ex.dag.root_file.read_bytes()
    marker = ex.dag.root / PENDING
    pending = marker.read_bytes() if marker.exists() else None
    assert (pending is not None) == (phase == "pending")
    for _ in range(2):
        with pytest.raises(ValueError, match="publication"):
            CustodyLedger(ex.ledger.db_path)
        with pytest.raises(ValueError, match="publication"):
            ex.execute_tier1(_request())
        assert ex.dag.root_file.read_bytes() == root
        assert (marker.read_bytes() if marker.exists() else None) == pending
        assert len(list(ex.ledger.db_path.parent.glob(".attempt-*"))) == 1 + int(
            kind == "run_completed"
        )


@pytest.mark.parametrize(
    "kind", ["plan_frozen", "run_completed", "branch_created", "branch_retired", "branch_backtrack"]
)
def test_exact_predecessor_recovers_once(runner: RuntimeExecutor, kind: str) -> None:
    ex = runner
    run = ex.execute_tier1(_request()).run_id
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ex.ledger, "publication", _predecessor(ex.ledger, True))
        _publish(ex, kind, run)
    marker = ex.dag.root / PENDING
    assert marker.exists()
    settled = CustodyLedger(ex.ledger.db_path).verify_workspace(ex.dag)
    assert not marker.exists() and settled[2:] == (2, 0)
    assert CustodyLedger(ex.ledger.db_path).verify_workspace(ex.dag) == settled


def test_recovery_preserves_withdrawal_and_predecessor(runner: RuntimeExecutor) -> None:
    ex = runner
    run = ex.execute_tier1(_request())
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", run.run_id, "compute")], reason="withdraw fixture"
    )
    with ex.ledger.transaction() as conn:
        prefix = [tuple(row) for row in conn.execute("SELECT * FROM events ORDER BY seq")]
        before = ex.ledger._tip(conn)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ex.ledger, "publication", _predecessor(ex.ledger, True))
        frozen = ex.freeze_plan(_request())
    marker = ex.dag._pending()
    assert (marker.before_seq, marker.before_sha256) == before
    assert marker.previous == run.dag_node_sha256
    recovered = CustodyLedger(ex.ledger.db_path)
    with recovered.transaction() as conn:
        events = [tuple(row) for row in conn.execute("SELECT * FROM events ORDER BY seq")]
    assert events[: len(prefix)] == prefix and len(events) == len(prefix) + 2
    assert ex.dag.head() == marker.node
    with pytest.raises(PermissionError, match="compute checkpoint"):
        ex.execute_tier1(_request().model_copy(update={"parent_run_id": run.run_id}))
    assert (
        ex.execute_tier1(_request().model_copy(update={"plan_id": frozen["plan_id"]})).status
        == "completed"
    )
    assert recovered.verify_workspace(ex.dag)[2:] == (3, 0)


def test_direct_publication_cannot_invent_a_freeze(runner: RuntimeExecutor) -> None:
    ex = runner
    before = ex.ledger.verify_workspace(ex.dag)
    body = {"plan_id": "missing", "plan_sha256": "a" * 64}
    with (
        pytest.raises(ValueError, match="publication"),
        ex.ledger.publication(ex.dag, "s") as (conn, stage),
    ):
        ex.ledger.append_event(conn, session_id="s", kind="plan_frozen", payload=body)
        stage.stage(kind="plan_frozen", payload=body)
    assert ex.ledger.verify_workspace(ex.dag) == before


def test_relational_corruption_blocks_evidence_after_withdrawal(runner: RuntimeExecutor) -> None:
    ex = runner
    run = ex.execute_tier1(_request())
    # Rehash a damaged local projection without changing the original event or DAG.
    with closing(sqlite3.connect(ex.ledger.db_path)) as db, db:
        trigger = db.execute(
            "SELECT sql FROM sqlite_master WHERE name='runs_no_update_terminal'"
        ).fetchone()[0]
        db.execute("DROP TRIGGER runs_no_update_terminal")
        db.execute(
            "UPDATE runs SET receipt_json='[]', receipt_sha256=? WHERE run_id=?",
            (sha256_json([]), run.run_id),
        )
        db.execute(trigger)
    propagate_invalidation(
        ex.ledger,
        session_id="s",
        seeds=[("run", run.run_id, "compute")],
        reason="damaged projection",
    )
    reopened = CustodyLedger(ex.ledger.db_path)
    with pytest.raises(ValueError, match="receipt"):
        reopened.verify_chain()
    with pytest.raises(ValueError, match="receipt"):
        reopened.verify_workspace(ex.dag)
    with pytest.raises((PermissionError, ValueError), match="receipt|compute checkpoint"):
        ex.execute_tier1(_request().model_copy(update={"parent_run_id": run.run_id}))
    assert ex.dag.head() == run.dag_node_sha256


def test_an_inline_alias_cannot_replace_the_recorded_parent(runner: RuntimeExecutor) -> None:
    ex = runner
    run = ex.execute_tier1(_request())
    receipt = ex.dag.read_node(run.dag_node_sha256)["payload"]
    alias = ex.dag.record(
        kind="run_completed",
        payload={k: v for k, v in receipt.items() if k not in ("recorded_at", "result_sha256")},
    )
    stage = Publication.stage

    substitutions: list[tuple[str, ...]] = []

    def substitute(self: Publication, *, parents: tuple[str, ...], **kwargs: Any) -> str:
        substitutions.append(parents)
        assert parents == (run.dag_node_sha256,)
        return stage(self, parents=(alias,), **kwargs)

    child = _request().model_copy(update={"parent_run_id": run.run_id})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Publication, "stage", substitute)
        with pytest.raises(ValueError, match="publication"):
            ex.execute_tier1(child)
    assert substitutions == [(run.dag_node_sha256,)]
    assert ex.dag.head() == alias and ex.ledger.verify_chain()[0]
    result = ex.execute_tier1(child)
    assert ex.dag.read_node(result.dag_node_sha256)["parents"] == [run.dag_node_sha256]


def _producer(ex: RuntimeExecutor) -> RuntimeExecutor:
    from devharness.custody.canonical import sha256_file

    def produce(**kwargs: Any) -> dict[str, Any]:
        if kwargs:
            return {"observed": 2}
        path = ex.workspace / "table.csv"
        path.write_text("id,value\nx,1\n")
        digest = sha256_file(path)
        ex.ledger.register_artifact(
            artifact_id="T",
            session_id="s",
            relative_path="table.csv",
            sha256=digest,
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
        )
        return {"table_id": "T", "table_sha256": digest}

    return RuntimeExecutor(
        workspace=ex.workspace,
        ledger=ex.ledger,
        policy=ex.policy,
        dag=ex.dag,
        tier1_handlers={"matrix_audit": produce},
    )


@pytest.mark.parametrize("phase", ["live", "settled", "pending"])
@pytest.mark.parametrize("defect", ["omitted_producer", "different_branch", "different_kernel"])
def test_bound_subject_and_inputs(runner: RuntimeExecutor, phase: str, defect: str) -> None:
    ex = _producer(runner)
    source = ex.execute_tier1(_request())
    assert source.status == "completed"
    fork_branch(
        ex.ledger,
        ex.dag,
        session_id="s",
        branch_id="B",
        parent_branch_id="s:main",
        from_run_id=source.run_id,
        title="B",
    )
    child = _request().model_copy(
        update={"branch_id": "B", "input_artifact_ids": ("T",), "parameters": {"expression": "T"}}
    )
    append = ex.ledger.append_event
    stage = Publication.stage
    delta = {"branch_id": "B"} if defect == "different_branch" else {"kernel_id": "bulk_de"}

    def substitute(self: Publication, *, kind: str, payload: dict[str, Any], **kwargs: Any) -> str:
        if kind == "plan_frozen":
            payload = payload | delta
        else:
            assert kind == "run_completed" and kwargs["parents"] == (source.dag_node_sha256,)
            kwargs["parents"] = ()
        return stage(self, kind=kind, payload=payload, **kwargs)

    def change_both(
        conn: sqlite3.Connection, *, kind: str, payload: dict[str, Any], **kwargs: Any
    ) -> tuple[int, str]:
        return append(
            conn, kind=kind, payload=payload | delta if kind == "plan_frozen" else payload, **kwargs
        )

    def attempt() -> None:
        if defect == "omitted_producer":
            ex.execute_tier1(child)
        else:
            ex.freeze_plan(_request())

    before = ex.dag.head()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Publication, "stage", substitute)
        patch.setattr(ex.ledger, "append_event", change_both)
        if phase == "live":
            with pytest.raises(ValueError, match="publication"):
                attempt()
        else:
            patch.setattr(ex.ledger, "publication", _predecessor(ex.ledger, phase == "pending"))
            attempt()
    if phase == "live":
        assert ex.dag.head() == before
        plan = ex.freeze_plan(child)
        result = ex.execute_tier1(child.model_copy(update={"plan_id": plan["plan_id"]}))
        assert result.status == "completed"
        assert ex.dag.read_node(result.dag_node_sha256)["parents"] == [source.dag_node_sha256]
        assert ex.ledger.verify_workspace(ex.dag)[2] == 4
        return
    old_root = ex.dag.root_file.read_bytes()
    for _ in range(2):
        with pytest.raises(ValueError):
            CustodyLedger(ex.ledger.db_path).verify_workspace(ex.dag)
        assert ex.dag.root_file.read_bytes() == old_root
        assert (ex.dag.root / PENDING).exists() == (phase == "pending")


def test_unmatched_approval_projection_never_supports_a_run(runner: RuntimeExecutor) -> None:
    ex = runner
    frozen = ex.freeze_plan(_request())
    head = ex.dag.record(
        kind="approval_verified",
        payload={
            "approval_id": "orphan",
            "plan_id": frozen["plan_id"],
            "role": "author",
            "event_sha256": "1" * 64,
        },
    )
    with pytest.raises(ValueError, match="publication"):
        ex.ledger.verify_workspace(ex.dag)
    with pytest.raises(ValueError, match="publication"):
        ex.execute_tier1(_request().model_copy(update={"plan_id": frozen["plan_id"]}))
    assert ex.dag.head() == head
    assert not list(ex.dag.root.parent.glob(".attempt-*"))


def test_later_producer_edge_does_not_change_earlier_parents(runner: RuntimeExecutor) -> None:
    ex = _producer(runner)
    first = ex.execute_tier1(_request())
    child = _request().model_copy(
        update={"input_artifact_ids": ("T",), "parameters": {"expression": "T"}}
    )
    prior = ex.execute_tier1(child)
    # Reproduce a historical dependency added after a real bound delivery.
    # Both receipts must name the exact output. A cache hit alone adds no such edge.
    from devharness.custody.epistemic import add_dependency_edge

    later = ex.execute_tier1(_request().model_copy(update={"use_cache": True}))
    assert later.cache_hit and later.cache_source_run_id == first.run_id
    assert later.payload == first.payload
    with ex.ledger.transaction() as conn:
        add_dependency_edge(
            conn,
            session_id="s",
            source_kind="run",
            source_id=later.run_id,
            target_kind="artifact",
            target_id="T",
            edge_use="compute",
        )
    assert ex.dag.read_node(prior.dag_node_sha256)["parents"] == [first.dag_node_sha256]
    assert ex.ledger.verify_workspace(ex.dag)[2] == 3
    stage = Publication.stage

    def omit(self: Publication, *, parents: tuple[str, ...], **kwargs: Any) -> str:
        assert set(parents) == {first.dag_node_sha256, later.dag_node_sha256}
        return stage(self, parents=(first.dag_node_sha256,), **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Publication, "stage", omit)
        with pytest.raises(ValueError, match="publication"):
            ex.execute_tier1(child)
    new = ex.execute_tier1(child)
    assert new.status == "completed"
    assert set(ex.dag.read_node(new.dag_node_sha256)["parents"]) == {
        first.dag_node_sha256,
        later.dag_node_sha256,
    }
    assert ex.ledger.verify_workspace(ex.dag)[2] == 4
