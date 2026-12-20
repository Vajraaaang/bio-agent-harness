"""Repeated declarations must not publish an earlier attempt's abandoned output."""

import json
import os
import shutil
import sqlite3
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest

from devharness.custody.canonical import sha256_file
from devharness.custody.dag import PENDING, ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.studio_report import build_session_package_zip, build_session_report
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


class Case:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.policy = init_workspace_policy(workspace, "public_only")
        state = workspace / ".devharness-daemon"
        self.ledger = CustodyLedger(state / "devharness.sqlite3", workspace_mode="public_only")
        self.ledger.create_session(session_id="s", title="fixture", workspace_mode="public_only")
        self.dag = ExecutionDAG(state / "dag")
        self.ops = WorkspaceKernelService(
            workspace=workspace, ledger=self.ledger, dag=self.dag, outputs_dir=state / "outputs"
        )
        self.request = ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            kernel_id="matrix_audit",
            purpose="exploratory",
            execution_lane="tier1_curated",
        )
        self.runner = RuntimeExecutor(
            workspace=workspace,
            ledger=self.ledger,
            dag=self.dag,
            policy=self.policy,
            tier1_handlers={"matrix_audit": self.handler},
        )
        self.first = workspace / "previous.csv"
        self.first.write_text("item,value\nexample,42\n")
        self.aid = "first"
        self.path = self.first
        self.fail = False

    def handler(self) -> dict[str, Any]:
        digest = sha256_file(self.path)
        self.ledger.register_artifact(
            artifact_id=self.aid,
            session_id="s",
            relative_path=str(self.path.relative_to(self.workspace)),
            sha256=digest,
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
        )
        if self.fail:
            raise ValueError("failed after output declaration")
        return {"table_id": self.aid, "table_sha256": digest}

    def interrupt(self, cut: str) -> None:
        if cut == "failed":
            self.fail = True
            result = self.runner.execute_tier1(self.request)
            assert result.status == "failed" and "failed after" in str(result.error)
            self.fail = False
        else:
            append = self.ledger.append_event

            def reject(conn: sqlite3.Connection, **kw: Any) -> tuple[int, str]:
                if kw["kind"] == "dag_publication":
                    raise OSError("rejected before commit")
                return append(conn, **kw)

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(self.ledger, "append_event", reject)
                with pytest.raises(OSError, match="rejected before commit"):
                    self.runner.execute_tier1(self.request)
        assert len(self.ledger.unresolved_attempts()) == int(cut != "failed")

    def check_export(self) -> None:
        report = build_session_report(
            policy=self.policy,
            ledger=self.ledger,
            dag=self.dag,
            ops=self.ops,
            session_id="s",
            read_only=True,
            scrub_fn=lambda v: v,
        )
        assert "independent_table" in json.dumps(report)
        assert "borrowed_table" not in json.dumps(report)
        data, _ = build_session_package_zip(
            report=report, ledger=self.ledger, ops=self.ops, session_id="s", scrub_fn=lambda v: v
        )
        with ZipFile(BytesIO(data)) as z:
            assert any(b"independent_table" in z.read(n) for n in z.namelist())
            assert all(b"borrowed_table" not in z.read(n) for n in z.namelist())


@pytest.mark.parametrize("cut", ["failed", "rejected"])
@pytest.mark.parametrize("alias", ["same", "other_id", "hardlink", "renamed", "same_id_new_path"])
def test_new_run_cannot_republish_abandoned_file(tmp_path: Path, cut: str, alias: str) -> None:
    t = Case(tmp_path.resolve() / "ws")
    t.interrupt(cut)
    history = {p: p.read_bytes() for p in t.dag.root.parent.glob(".output-*")}
    assert len(history) == 1
    if alias not in ("same", "same_id_new_path"):
        t.aid = "borrowed_table"
    if alias in ("hardlink", "renamed", "same_id_new_path"):
        t.path = t.workspace / "alias.csv"
        if alias == "hardlink":
            os.link(t.first, t.path)
        elif alias == "renamed":
            t.first.rename(t.path)
        else:
            shutil.copyfile(t.first, t.path)
    denied = t.runner.execute_tier1(t.request)
    assert denied.status == "failed" and "Unpublished" in str(denied.error)
    assert all(p.read_bytes() == raw for p, raw in history.items())
    with t.ledger.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 0
    prior = t.path
    t.aid = "independent_table"
    t.path = t.workspace / "independent.csv"
    shutil.copyfile(prior, t.path)
    assert not prior.samefile(t.path) and sha256_file(prior) == sha256_file(t.path)
    # Two durable failures activate the ordinary retry guard. Disclose the
    # changed destination and preserve both failures in the ledger.
    retry = t.request.model_copy(update={"force_retry_reason": "new independent output path"})
    good = t.runner.execute_tier1(retry)
    assert good.status == "completed" and good.evidence_tier == "L1"
    assert t.ledger.verify_workspace(t.dag)[3] == int(cut != "failed")
    t.check_export()


@pytest.mark.parametrize("stage", ["run_completed", "dag_publication"])
def test_commit_rechecks_file_alias_after_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    t = Case(tmp_path.resolve() / "ws")
    t.interrupt("failed")
    before = t.ledger.verify_chain()
    t.aid = "borrowed_table"
    t.path = t.workspace / "swap.csv"
    shutil.copyfile(t.first, t.path)
    append = t.ledger.append_event

    def swap(conn: sqlite3.Connection, **kw: Any) -> tuple[int, str]:
        if kw["kind"] == stage:
            t.path.unlink()
            os.link(t.first, t.path)
        return append(conn, **kw)

    monkeypatch.setattr(t.ledger, "append_event", swap)
    with pytest.raises(PermissionError, match="Unpublished"):
        t.runner.execute_tier1(t.request)
    assert t.ledger.verify_chain() == before and len(t.ledger.unresolved_attempts()) == 1


def test_receipt_alone_cannot_reclaim_abandoned_id(tmp_path: Path) -> None:
    t = Case(tmp_path.resolve() / "ws")
    t.interrupt("failed")
    ex = RuntimeExecutor(
        workspace=t.workspace,
        ledger=t.ledger,
        dag=t.dag,
        policy=t.policy,
        tier1_handlers={
            "matrix_audit": lambda: {"table_id": t.aid, "table_sha256": sha256_file(t.first)}
        },
    )
    denied = ex.execute_tier1(t.request)
    assert denied.status == "failed" and "Unpublished" in str(denied.error)
    with t.ledger.transaction() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM dependency_edges WHERE target_kind='artifact'"
            ).fetchone()[0]
            == 0
        )


@pytest.mark.parametrize("swap", [False, True])
def test_post_commit_restart_preserves_pending_identity(tmp_path: Path, swap: bool) -> None:
    t = Case(tmp_path.resolve() / "ws")
    t.interrupt("failed")
    before = t.dag.head()
    t.aid = "independent_table"
    t.path = t.workspace / "independent.csv"
    shutil.copyfile(t.first, t.path)
    with pytest.MonkeyPatch.context() as patch:

        def interrupt(*args: object) -> None:
            raise OSError("after SQL commit")

        patch.setattr(t.dag, "_complete", interrupt)
        with pytest.raises(OSError, match="after SQL commit"):
            t.runner.execute_tier1(t.request)
    marker = t.dag.root / PENDING
    raw = marker.read_bytes()
    assert t.dag.root_file.read_text().strip() == before
    if swap:
        t.first.replace(t.path)
        for _ in range(2):
            with pytest.raises(PermissionError, match="Unpublished"):
                CustodyLedger(t.ledger.db_path)
            assert marker.read_bytes() == raw and t.dag.root_file.read_text().strip() == before
        return
    recovered = CustodyLedger(t.ledger.db_path)
    assert recovered.verify_workspace(t.dag)[2:] == (2, 0)
    assert not marker.exists()
    assert CustodyLedger(t.ledger.db_path).verify_chain() == recovered.verify_chain()
    t.check_export()


def test_direct_input_and_current_output_recheck_equal_bytes(tmp_path: Path) -> None:
    t = Case(tmp_path.resolve() / "ws")
    t.interrupt("failed")
    for ref in (t.first.name, t.aid, str(t.first), "  ./previous.csv  "):
        with pytest.raises(PermissionError, match="Unpublished"):
            t.ledger.require_no_unpublished_input(ref)
    t.aid = "independent_table"
    t.path = t.workspace / "fresh.csv"
    shutil.copyfile(t.first, t.path)
    t.ledger.require_no_unpublished_input(str(t.path))
    fresh = t.runner.execute_tier1(t.request)
    assert fresh.status == "completed"
    before = t.ledger.verify_workspace(t.dag)
    with t.ledger.transaction() as conn:
        t.ledger.require_current_run_outputs(conn, fresh.run_id)
        t.ledger.require_no_unpublished_input(t.aid, conn=conn)
        t.first.replace(t.path)
        with pytest.raises(PermissionError, match="Unpublished"):
            t.ledger.require_current_run_outputs(conn, fresh.run_id)
        for ref in (t.aid, t.path.name, str(t.path)):
            with pytest.raises(PermissionError, match="Unpublished"):
                t.ledger.require_no_unpublished_input(ref, conn=conn)
    with pytest.raises(PermissionError, match="Unpublished run output cannot be reused"):
        t.runner.execute_tier1(t.request.model_copy(update={"input_artifact_ids": (t.aid,)}))
    assert t.ledger.verify_workspace(t.dag) == before


def test_settled_exact_restoration_cannot_use_another_declaration(tmp_path: Path) -> None:
    t = Case(tmp_path.resolve() / "ws")
    good = t.runner.execute_tier1(t.request)
    original = t.first.read_bytes()
    t.first.unlink()
    with pytest.raises(FileNotFoundError, match="missing"):
        t.ledger.require_no_unpublished_input(t.aid)
    t.first.write_bytes(original)
    t.ledger.require_no_unpublished_input(t.aid)
    with t.ledger.transaction() as conn:
        t.ledger.require_current_run_outputs(conn, good.run_id)
    t.aid = "independent_table"
    t.path = t.workspace / "fresh.csv"
    t.path.write_bytes(original)
    other = t.runner.execute_tier1(t.request)
    assert other.status == "completed"
    t.path.replace(t.first)
    with pytest.raises(PermissionError, match="Unpublished"):
        t.ledger.require_no_unpublished_input("first")


@pytest.mark.parametrize("mode", ["rename", "hardlink"])
def test_registered_output_cannot_return_as_raw_input(tmp_path: Path, mode: str) -> None:
    from devharness.custody.epistemic import propagate_invalidation

    case = Case(tmp_path)
    run = case.runner.execute_tier1(case.request)
    assert run.status == "completed"
    propagate_invalidation(
        case.ledger,
        session_id="s",
        seeds=[("run", run.run_id, "compute")],
        reason="withdraw synthetic source",
    )
    alias = tmp_path / "alias.csv"
    independent = tmp_path / "independent.csv"
    independent.write_bytes(case.first.read_bytes())
    if mode == "rename":
        case.first.rename(alias)
    else:
        alias.hardlink_to(case.first)

    called: list[str] = []

    def audit(expression: str) -> dict[str, Any]:
        called.append(expression)
        return {"audit": True}

    executor = RuntimeExecutor(
        workspace=tmp_path,
        ledger=case.ledger,
        dag=case.dag,
        policy=case.policy,
        tier1_handlers={"matrix_audit": audit},
    )
    with pytest.raises(PermissionError, match="alias"):
        case.ledger.require_no_unpublished_input(alias.name)
    with pytest.raises(PermissionError, match="alias"):
        executor.execute_tier1(
            case.request.model_copy(update={"parameters": {"expression": alias.name}})
        )
    assert called == []
    case.ledger.require_no_unpublished_input(independent.name)
    assert (
        executor.execute_tier1(
            case.request.model_copy(update={"parameters": {"expression": independent.name}})
        ).status
        == "completed"
    )
    assert called == [independent.name]


@pytest.mark.parametrize("published", [True, False])
@pytest.mark.parametrize(
    "before,after", [(None, 17123), (17123, None), (None, None), (17123, 17123)]
)
def test_missing_generation_never_proves_a_new_raw_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    published: bool,
    before: int | None,
    after: int | None,
) -> None:
    case = Case(tmp_path)
    source = case.first.stat()
    alias = case.first.with_name("renamed.csv")
    generation = before

    def observe(path: Path, info: os.stat_result) -> int | None:
        return generation if (info.st_dev, info.st_ino) == (source.st_dev, source.st_ino) else None

    monkeypatch.setattr("devharness.custody.dag.output_birth_ns", observe)
    if published:
        assert case.runner.execute_tier1(case.request).status == "completed"
    else:
        case.interrupt("failed")
    case.first.rename(alias)
    generation = after
    with pytest.raises(PermissionError, match="Unpublished"):
        case.ledger.require_no_unpublished_input(alias.name)
    independent = alias.with_name("fresh.csv")
    independent.write_bytes(alias.read_bytes())
    case.ledger.require_no_unpublished_input(independent.name)


def test_only_distinct_known_birth_times_prove_inode_recycling() -> None:
    from devharness.custody import dag

    for previous, new, ambiguous in (
        (0, 0, True),
        (0, 9, True),
        (9, 0, True),
        (9, 9, True),
        (9, 10, False),
    ):
        assert dag.possible_output_alias((7, 8, previous), {(7, 8, new)}) is ambiguous
    assert not dag.possible_output_alias((7, 8, 0), {(7, 9, 0), (6, 8, 0)})
