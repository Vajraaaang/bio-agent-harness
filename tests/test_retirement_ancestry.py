"""RET-02/03/05. Published ancestry, including rollback to a valid prefix."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.dag import EMPTY_ROOT, ExecutionDAG
from devharness.custody.epistemic import propose_aim, transition_aim
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime import (
    DaemonStartupConfig,
    ExecutionRequest,
    RuntimeExecutor,
    WorkspaceDaemon,
)


class Exploration:
    def __init__(self, d: WorkspaceDaemon) -> None:
        self.dag = d.dag
        self.ledger = d.ledger
        self.calls = 0
        self.executor = RuntimeExecutor(
            workspace=d.workspace,
            ledger=d.ledger,
            dag=d.dag,
            policy=d.policy,
            tier1_handlers={"matrix_audit": self.audit},
        )
        self.service = WorkspaceKernelService(
            workspace=d.workspace,
            ledger=d.ledger,
            dag=d.dag,
            outputs_dir=d.workspace / ".devharness-daemon" / "outputs",
        )
        self.request = ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            aim_id="a",
            kernel_id="matrix_audit",
            execution_lane="tier1_curated",
            purpose="exploratory",
            use_cache=True,
        )
        self.ledger.create_session(session_id="s", title="test", workspace_mode="public_only")
        propose_aim(
            self.ledger,
            session_id="s",
            aim_id="a",
            kind="exploratory",
            question="test",
            estimand="test",
            claim_type="correlative_program",
            definition={},
        )
        for state in ("E1", "E2"):
            transition_aim(self.ledger, session_id="s", aim_id="a", target_state=state)

    def audit(self) -> dict[str, Any]:
        self.calls += 1
        return {"kernel_id": "matrix_audit", "audit": self.calls}

    def review(self, run: str) -> str:
        result = self.service.run_critic_review(
            session_id="s",
            aim_id="a",
            run_id=run,
            claim_type="correlative_program",
            requested_tier="L1",
        )
        assert result["verdict"] == "PASS"
        return str(result["review_id"])

    def rewind(self, head: str) -> None:
        self.dag.root_file.write_text(head + "\n", encoding="ascii")
        assert self.dag.verify_root()[0]


@pytest.fixture
def trial(tmp_path: Path) -> Iterator[Exploration]:
    ws = tmp_path / "trial"
    init_workspace_policy(ws, "public_only")
    daemon = WorkspaceDaemon(
        workspace=ws,
        mode="mcp_public",
        startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="t" * 32),
    )
    try:
        yield Exploration(daemon)
    finally:
        daemon.close()


@pytest.mark.parametrize("operation", ["execute", "reuse", "E3", "review", "E6", "direct"])
def test_valid_prefix_cannot_authorize_reliance(trial: Exploration, operation: str) -> None:
    t = trial
    prefix = t.dag.head()
    run = t.executor.execute_tier1(t.request)
    rid = run.run_id
    args: dict[str, Any] = dict(session_id="s", aim_id="a", run_id=rid)
    if operation in ("review", "E6"):
        transition_aim(t.ledger, target_state="E3", **args)
    review = t.review(rid) if operation == "E6" else None
    before = t.ledger.verify_chain()
    t.rewind(prefix)
    assert t.dag.read_node(run.dag_node_sha256)["payload"]["run_id"] == rid
    with pytest.raises((PermissionError, ValueError), match="DAG|publication"):
        if operation in ("execute", "reuse"):
            t.executor.execute_tier1(
                t.request.model_copy(update={"use_cache": operation == "reuse"})
            )
        elif operation == "E3":
            transition_aim(t.ledger, target_state="E3", **args)
        elif operation == "review":
            t.review(rid)
        elif operation == "E6":
            transition_aim(
                t.ledger, target_state="E6", review_id=review, requested_tier="L1", **args
            )
        else:
            with t.ledger.transaction() as conn:
                t.ledger.require_current_run(conn, session_id="s", run_id=rid)
    assert t.calls == 1 and t.dag.head() == prefix
    t.rewind(run.dag_node_sha256)
    assert t.ledger.verify_chain() == before


def test_intact_exploration_and_reuse(trial: Exploration) -> None:
    t = trial
    first = t.executor.execute_tier1(t.request)
    args: dict[str, Any] = dict(session_id="s", aim_id="a", run_id=first.run_id)
    transition_aim(t.ledger, target_state="E3", **args)
    review = t.review(first.run_id)
    sealed = transition_aim(
        t.ledger, target_state="E6", review_id=review, requested_tier="L1", **args
    )
    assert sealed["claim_tier"] == "L1"
    hit = t.executor.execute_tier1(t.request)
    assert hit.cache_hit and hit.cache_source_run_id == first.run_id and t.calls == 1
    assert t.ledger.verify_chain()[0] and t.dag.verify_root() == (True, 2)


def test_staging_requires_reachable_parent(tmp_path: Path) -> None:
    dag = ExecutionDAG(tmp_path / "dag")
    first = dag.record(kind="first", payload={})
    dag.root_file.write_text(EMPTY_ROOT + "\n", encoding="ascii")
    other = dag.record(kind="other", payload={})
    assert dag.verify_root() == (True, 1)
    with pytest.raises(ValueError, match="outside verified chain"):
        dag.record(kind="child", payload={}, parents=(first,))
    assert dag.head() == other
    dag.record(kind="child", payload={}, parents=(other,))
    assert dag.verify_root() == (True, 2)


def test_lost_freeze_refuses_execution_before_handler(trial: Exploration) -> None:
    t = trial
    prefix = t.dag.head()
    plan = t.executor.freeze_plan(t.request)
    head = t.dag.head()
    frozen = t.request.model_copy(update={"plan_id": plan["plan_id"]})
    t.rewind(prefix)
    with pytest.raises(ValueError, match="DAG|publication"):
        t.executor.execute_tier1(frozen)
    assert t.calls == 0
    t.rewind(head)
    assert t.executor.execute_tier1(frozen).status == "completed" and t.calls == 1


def test_unrelated_tail_loss_blocks_old_origin_even_in_open_transaction(trial: Exploration) -> None:
    t = trial
    first = t.executor.execute_tier1(t.request)
    second = t.executor.execute_tier1(t.request.model_copy(update={"use_cache": False}))
    with t.ledger.transaction() as conn:
        t.ledger.require_current_run(conn, session_id="s", run_id=first.run_id)
        t.rewind(first.dag_node_sha256)
        with pytest.raises(ValueError, match="DAG"):
            t.ledger.require_current_run(conn, session_id="s", run_id=first.run_id)
        t.rewind(second.dag_node_sha256)
        t.ledger.require_current_ancestry(conn)


@pytest.mark.parametrize("target", ["node", "object"])
def test_verified_head_cannot_hide_changed_files(trial: Exploration, target: str) -> None:
    t = trial
    first = t.executor.execute_tier1(t.request)
    node = t.dag.read_node(first.dag_node_sha256)
    path = (
        t.dag.nodes_dir / f"{first.dag_node_sha256}.json"
        if target == "node"
        else t.dag.objects_dir / node["objects"][0]
    )
    with t.ledger.transaction() as conn:
        t.ledger.require_current_ancestry(conn)
        data = path.read_bytes()
        path.chmod(0o600)
        path.write_bytes(data[:-1] + b"!")
        with pytest.raises(ValueError, match="Hash mismatch"):
            t.ledger.require_current_ancestry(conn)
        path.write_bytes(data)
        t.ledger.require_current_ancestry(conn)


def test_uncertified_output_cannot_borrow_a_real_run(trial: Exploration) -> None:
    from devharness.custody.epistemic import add_dependency_edge

    t = trial
    run = t.executor.execute_tier1(t.request)
    t.ledger.register_artifact(
        artifact_id="other",
        session_id="s",
        relative_path="other.csv",
        sha256="a" * 64,
        fmt="csv",
        measurement_class="derived_result",
        count_1_verified=False,
        tainted_noncount=True,
        privacy_class="public",
        source_lane="tier1_curated",
        metadata={"run_id": run.run_id},
    )
    assert not t.ledger.is_artifact_visible_on_branch("s", "s:main", "other")
    with t.ledger.transaction() as conn:
        add_dependency_edge(
            conn,
            session_id="s",
            source_kind="run",
            source_id=run.run_id,
            target_kind="artifact",
            target_id="other",
            edge_use="compute",
        )
    assert not t.ledger.is_artifact_visible_on_branch("s", "s:main", "other")
    with pytest.raises(PermissionError, match="not visible"):
        t.executor.execute_tier1(t.request.model_copy(update={"input_artifact_ids": ("other",)}))
    assert t.calls == 1


def test_current_ancestry_checks_ledger_identity_and_allows_standalone(tmp_path: Path) -> None:
    from devharness.custody.ledger import CustodyLedger

    original = CustodyLedger(tmp_path / "one" / "ledger.sqlite3", workspace_mode="public_only")
    other = CustodyLedger(tmp_path / "two" / "ledger.sqlite3", workspace_mode="public_only")
    original.create_session(session_id="s", title="test", workspace_mode="public_only")
    with original.transaction() as conn:
        original.require_current_ancestry(conn)
        with pytest.raises(ValueError, match="Wrong ledger"):
            other.require_current_ancestry(conn)
    assert not (original.db_path.parent / "dag").exists()


def test_repeated_verification_rehashes_only_changed_objects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dag = ExecutionDAG(tmp_path / "dag")
    digest = dag.store_bytes(b"abc")
    node = dag.record(kind="one", payload={}, object_digests=(digest,))
    calls = []
    original = dag._hash_regular_streaming

    def count(directory: Path, name: str) -> str:
        calls.append(name)
        return original(directory, name)

    monkeypatch.setattr(dag, "_hash_regular_streaming", count)
    assert node in dag.verified_ancestry()
    dag.record(kind="two", payload={}, parents=(node,), object_digests=(digest,))
    assert len(dag.verified_ancestry()) == 2
    assert calls == [digest]
    path = dag.objects_dir / digest
    path.chmod(0o600)
    path.write_bytes(b"xyz")
    with pytest.raises(ValueError, match="Hash mismatch"):
        dag.verified_ancestry()
    assert calls == [digest, digest]


def test_rewind_during_verification_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dag = ExecutionDAG(tmp_path / "dag")
    digest = dag.store_bytes(b"result")
    dag.record(kind="one", payload={}, object_digests=(digest,))
    original = dag._hash_regular_streaming

    def rewind(directory: Path, name: str) -> str:
        dag.root_file.write_text(EMPTY_ROOT + "\n", encoding="ascii")
        return original(directory, name)

    monkeypatch.setattr(dag, "_hash_regular_streaming", rewind)
    with pytest.raises(ValueError, match="DAG changed"):
        dag.verified_ancestry()


def test_rewind_during_handler_prevents_publication(
    trial: Exploration, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = trial
    prefix = t.dag.head()
    first = t.executor.execute_tier1(t.request)
    before = t.ledger.verify_chain()

    def rewind() -> dict[str, Any]:
        t.rewind(prefix)
        return t.audit()

    monkeypatch.setitem(t.executor._tier1_handlers, "matrix_audit", rewind)
    with pytest.raises(ValueError, match="DAG|publication"):
        t.executor.execute_tier1(t.request.model_copy(update={"use_cache": False}))
    assert t.dag.head() == prefix and t.calls == 2
    t.rewind(first.dag_node_sha256)
    assert t.ledger.verify_chain() == before


def test_uncommitted_copy_of_real_receipt_cannot_enter_history(trial: Exploration) -> None:
    t = trial
    run = t.executor.execute_tier1(t.request)
    node = t.dag.read_node(run.dag_node_sha256)
    t.dag.record(kind=node["kind"], payload=node["payload"], object_digests=tuple(node["objects"]))
    assert t.dag.verify_root() == (True, 2)
    with pytest.raises(ValueError, match="DAG|publication"):
        t.executor.execute_tier1(t.request)
    assert t.calls == 1
    t.rewind(run.dag_node_sha256)
    assert t.executor.execute_tier1(t.request).cache_hit


def test_retained_result_without_timestamp_is_still_a_runtime_orphan(trial: Exploration) -> None:
    t = trial
    run = t.executor.execute_tier1(t.request)
    receipt = t.dag.read_node(run.dag_node_sha256)["payload"]
    alias = t.dag.record(
        kind="run_completed", payload={k: v for k, v in receipt.items() if k != "recorded_at"}
    )
    assert "result_sha256" in receipt
    assert t.dag.verify_root() == (True, 2)
    child = t.request.model_copy(update={"use_cache": False, "parent_run_id": run.run_id})
    with pytest.raises(ValueError, match="Missing ledger event for DAG run publication"):
        t.executor.execute_tier1(child)
    assert t.calls == 1 and t.dag.head() == alias
    t.rewind(run.dag_node_sha256)
    assert t.executor.execute_tier1(child).status == "completed"
    assert t.calls == 2
