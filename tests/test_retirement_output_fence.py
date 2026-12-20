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
from devharness.custody.dag import ExecutionDAG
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


def test_commit_rechecks_file_alias_after_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = Case(tmp_path.resolve() / "ws")
    t.interrupt("failed")
    before = t.ledger.verify_chain()
    t.aid = "borrowed_table"
    t.path = t.workspace / "swap.csv"
    shutil.copyfile(t.first, t.path)
    append = t.ledger.append_event

    def swap(conn: sqlite3.Connection, **kw: Any) -> tuple[int, str]:
        if kw["kind"] == "run_completed":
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
