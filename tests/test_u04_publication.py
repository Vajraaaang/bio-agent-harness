"""Synthetic crash cuts for paired V2 ledger and DAG publication (C02-H6/H7)."""

import os
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import (
    backtrack_branch,
    fork_branch,
    retire_branch_with_invalidation,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


def workspace(root: Path) -> RuntimeExecutor:
    policy = init_workspace_policy(root, "public_only")
    state = root / ".devharness-daemon"
    ledger = CustodyLedger(state / "devharness.sqlite3", workspace_mode="public_only")
    ledger.create_session(session_id="s", title="Fixture", workspace_mode="public_only")
    return RuntimeExecutor(
        workspace=root,
        ledger=ledger,
        dag=ExecutionDAG(state / "dag"),
        policy=policy,
        tier1_handlers={"bulk_de": lambda: {"ok": True}},
    )


def request(parent: str | None = None) -> ExecutionRequest:
    return ExecutionRequest(
        session_id="s",
        branch_id="s:main",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        purpose="exploratory",
        parent_run_id=parent,
    )


def publish(ex: RuntimeExecutor, kind: str, checkpoint: str) -> None:
    if kind == "plan_frozen":
        ex.freeze_plan(request())
    elif kind == "run_completed":
        ex.execute_tier1(request(checkpoint))
    elif kind == "branch_created":
        fork_branch(
            ex.ledger,
            ex.dag,
            session_id="s",
            branch_id="C",
            title="C",
            parent_branch_id="s:main",
            from_run_id=checkpoint,
        )
    elif kind == "branch_retired":
        retire_branch_with_invalidation(ex.ledger, ex.dag, session_id="s", branch_id="s:main")
    else:
        backtrack_branch(
            ex.ledger,
            ex.dag,
            session_id="s",
            source_branch_id="s:main",
            new_branch_id="C",
            title="C",
            from_run_id=checkpoint,
            reason="review",
        )


@pytest.mark.parametrize(
    "kind", ["plan_frozen", "run_completed", "branch_created", "branch_retired", "branch_backtrack"]
)
@pytest.mark.parametrize("cut", ["clean", "replace"])
def test_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, cut: str) -> None:
    ex = workspace(tmp_path.resolve())
    checkpoint = ex.execute_tier1(request()).run_id
    old = ex.dag.head()
    if cut == "clean":
        publish(ex, kind, checkpoint)
    else:
        with monkeypatch.context() as patch:
            replace = os.replace

            def fail(src: str, dst: str, **kwargs: Any) -> None:
                if dst == "root.sha256":
                    raise OSError("cut")
                replace(src, dst, **kwargs)

            patch.setattr(os, "replace", fail)
            with pytest.raises(OSError, match="cut"):
                publish(ex, kind, checkpoint)
    ledger = CustodyLedger(ex.ledger.db_path)
    dag = ExecutionDAG(ex.dag.root)
    assert ledger.verify_chain()[0]
    assert dag.verify_root() == (True, 2)
    assert dag.read_node(dag.head())["previous"] == old
    assert dag.read_node(dag.head())["kind"] == kind
    with ledger.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE kind=?", (kind,)).fetchone()[0] == (
            2 if kind == "run_completed" else 1
        )
