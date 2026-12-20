"""Synthetic crash cuts for paired V2 ledger and DAG publication (C02-H6/H7)."""

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.canonical import canonical_json_bytes, sha256_json
from devharness.custody.dag import PENDING, ExecutionDAG, Publication, StagedDagRecord
from devharness.custody.epistemic import (
    backtrack_branch,
    fork_branch,
    propagate_invalidation,
    propose_aim,
    retire_branch_with_invalidation,
    transition_aim,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.legacy_v2.reader import inspect_archive
from devharness.custody.policy import init_workspace_policy, load_workspace_policy
from devharness.custody.v3.codec import Refusal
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
def test_publication(tmp_path: Path, kind: str, cut: str) -> None:
    ex = workspace(tmp_path.resolve())
    checkpoint = ex.execute_tier1(request()).run_id
    old = ex.dag.head()
    if cut == "clean":
        publish(ex, kind, checkpoint)
    else:
        interrupt_install(ex, kind, checkpoint)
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


def crash_link(ex: RuntimeExecutor, cut: str) -> None:
    link = os.link

    def interrupted_link(src: Path, dst: Path, **kwargs: Any) -> None:
        role = {ex.dag.nodes_dir: "node", ex.dag.objects_dir: "result"}.get(Path(dst).parent)
        if Path(dst).name == PENDING:
            role = "marker"
        if cut == f"link-before-{role}":
            os._exit(73)
        link(src, dst, **kwargs)
        if cut == f"link-after-{role}":
            os._exit(73)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "link", interrupted_link)
        ex.execute_tier1(request())


def crash_worker(root: Path, kind: str, checkpoint: str, cut: str) -> None:
    """Run in a disposable interpreter. Hard exits deliberately skip all finally blocks."""
    state = root / ".devharness-daemon"
    ledger = CustodyLedger(state / "devharness.sqlite3")
    ex = RuntimeExecutor(
        workspace=root,
        ledger=ledger,
        dag=ExecutionDAG(state / "dag"),
        policy=load_workspace_policy(root),
        tier1_handlers={"bulk_de": lambda: {"ok": True}},
    )
    if cut.startswith("link-"):
        crash_link(ex, cut)
        return
    if cut == "draft":

        def exit_before_prepare(*args: Any, **kw: Any) -> None:
            os._exit(73)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(StagedDagRecord, "prepare", exit_before_prepare)
            publish(ex, kind, checkpoint)
    transaction = ledger.transaction
    replace = os.replace
    sync = os.fsync
    installed = False

    @contextmanager
    def interrupted() -> Iterator[sqlite3.Connection]:
        with transaction() as conn:
            yield conn
            prepared = (ex.dag.root / PENDING).is_file()
            if prepared and cut == "before_sql":
                os._exit(73)
        if prepared and cut == "after_sql":
            os._exit(73)

    def install(src: str, dst: str, **kwargs: Any) -> None:
        nonlocal installed
        if dst == "root.sha256" and cut == "before_rename":
            os._exit(73)
        replace(src, dst, **kwargs)
        if dst == "root.sha256":
            installed = True
            if cut == "after_rename":
                os._exit(73)

    def flush(fd: int) -> None:
        sync(fd)
        if installed and cut == "after_sync":
            os._exit(73)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ledger, "transaction", interrupted)
        patch.setattr(os, "replace", install)
        patch.setattr(os, "fsync", flush)
        publish(ex, kind, checkpoint)
        if cut == "reply":
            os._exit(73)


def crash(ex: RuntimeExecutor, kind: str, checkpoint: str, cut: str) -> None:
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy,sys; from pathlib import Path; "
            "runpy.run_path(sys.argv[1])['crash_worker'](Path(sys.argv[2]),*sys.argv[3:])",
            str(Path(__file__).resolve()),
            str(ex.workspace),
            kind,
            checkpoint,
            cut,
        ],
        timeout=90,
        check=False,
    )
    assert child.returncode == 73


@pytest.mark.parametrize(
    "kind", ["plan_frozen", "run_completed", "branch_created", "branch_retired", "branch_backtrack"]
)
@pytest.mark.parametrize(
    "cut", ["before_sql", "after_sql", "before_rename", "after_rename", "after_sync", "reply"]
)
def test_process_death(tmp_path: Path, kind: str, cut: str) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    saved = ex.ledger.verify_chain()
    crash(ex, kind, p.run_id, cut)
    if cut != "reply":
        with pytest.raises(RuntimeError, match="Pending"):
            CustodyLedger(ex.ledger.db_path, read_only=True).list_branches("s")
        with pytest.raises(RuntimeError, match="Pending"):
            ex.dag.record(kind="unrelated", payload={})
    with closing(sqlite3.connect(ex.ledger.db_path)) as db:
        expected = db.execute(
            "SELECT event_sha256 FROM events ORDER BY seq DESC LIMIT 1"
        ).fetchone()[0]
        intent = json.loads(
            db.execute(
                "SELECT payload_json FROM events WHERE kind='dag_publication' "
                "ORDER BY seq DESC LIMIT 1"
            ).fetchone()[0]
        )
    for _ in range(2):
        ledger = CustodyLedger(ex.ledger.db_path)
        assert ledger.verify_chain()[2] == expected
        assert ex.dag.head() == intent["node"]
        if cut == "before_sql":
            assert ledger.verify_chain() == saved
            assert ex.dag.head() == p.dag_node_sha256
            assert ex.dag.verify_root() == (True, 1)
            assert len(list(ex.dag.nodes_dir.iterdir())) == 1
            assert list(ex.ledger.db_path.parent.glob(".uncommitted-*.node"))
            assert [b["status"] for b in ledger.list_branches("s")] == ["active"]
            continue
        assert ex.dag.verify_root() == (True, 2)
        node = ex.dag.read_node(intent["node"])
        assert node["previous"] == p.dag_node_sha256
        assert node["kind"] == kind
        if kind == "run_completed":
            assert len(list(ex.ledger.db_path.parent.glob(".attempt-*"))) == 2
            assert ledger.branch_visible_run_ids("s", "s:main") == {
                p.run_id,
                node["payload"]["run_id"],
            }
        if kind.startswith("branch"):
            status = {b["branch_id"]: b["status"] for b in ledger.list_branches("s")}
            assert status["s:main"] == ("active" if kind == "branch_created" else "retired")
            assert status.get("C") == (None if kind == "branch_retired" else "active")


def interrupt_install(ex: RuntimeExecutor, kind: str, checkpoint: str) -> None:
    replace = os.replace

    def fail(src: str, dst: str, **kwargs: Any) -> None:
        if dst == "root.sha256":
            raise OSError("cut")
        replace(src, dst, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="cut"):
            publish(ex, kind, checkpoint)


@pytest.mark.parametrize(
    "fault", ["object", "node", "root", "temporary", "marker", "missing", "sql"]
)
def test_divergence_fences(tmp_path: Path, fault: str) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    q = ex.execute_tier1(request(p.run_id))
    interrupt_install(ex, "run_completed", q.run_id)
    marker = ex.dag.root / PENDING
    intent = json.loads(marker.read_bytes())
    with pytest.raises(RuntimeError, match="Pending"):
        ex.dag.read_node(intent["node"])
    node = json.loads((ex.dag.nodes_dir / (intent["node"] + ".json")).read_bytes())
    if fault == "missing":
        marker.rename(tmp_path / "withheld")
    elif fault == "sql":
        with closing(sqlite3.connect(ex.ledger.db_path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            ex.ledger.append_event(db, session_id="s", kind="unexpected_suffix", payload={})
            db.commit()
    else:
        target = {
            "root": ex.dag.root_file,
            "object": ex.dag.objects_dir / node["objects"][0],
            "node": ex.dag.nodes_dir / (intent["node"] + ".json"),
            "temporary": ex.dag.root / intent["temporary"],
            "marker": marker,
        }[fault]
        target.chmod(0o600)
        intent["node"] = p.dag_node_sha256
        target.write_bytes(
            canonical_json_bytes(intent)
            if fault == "marker"
            else (p.dag_node_sha256 + "\n").encode()
        )
    root = ex.dag.root_file.read_bytes()
    with pytest.raises(ValueError):
        CustodyLedger(ex.ledger.db_path)
    with pytest.raises(ValueError):
        ex.execute_tier1(request())
    assert ex.dag.root_file.read_bytes() == root
    assert len(list(ex.ledger.db_path.parent.glob(".attempt-*"))) == 3


def test_backtrack_preserves_sibling_and_exposure(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    q = ex.execute_tier1(request(p.run_id))
    t = ex.execute_tier1(request(q.run_id))
    with ex.ledger.transaction() as conn:
        _, view = ex.ledger.append_event(
            conn, session_id="s", kind="view", payload={"run_id": t.run_id}
        )
    fork_branch(
        ex.ledger,
        ex.dag,
        session_id="s",
        branch_id="B",
        parent_branch_id="s:main",
        from_run_id=p.run_id,
        title="B",
    )
    interrupt_install(ex, "branch_backtrack", p.run_id)

    def reopen(_: int) -> str:
        return CustodyLedger(ex.ledger.db_path).verify_chain()[2]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(set(pool.map(reopen, range(4)))) == 1
    assert ex.dag.verify_root() == (True, 5)
    for bid in ("B", "C"):
        assert ex.ledger.branch_visible_run_ids("s", bid) == {p.run_id}
    assert ex.ledger.branch_visible_run_ids("s", "s:main") == {p.run_id, q.run_id, t.run_id}
    with ex.ledger.transaction() as conn:
        assert (
            conn.execute("SELECT event_sha256 FROM events WHERE kind='view'").fetchone()[0] == view
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM events WHERE kind='branch_backtrack'").fetchone()[0]
            == 1
        )
    assert ex.dag.read_node(ex.dag.head())["payload"]["reason"] == "review"


@pytest.mark.parametrize("cut", ["append", "before_commit", "after_commit", "sync", "response"])
def test_raised_faults(tmp_path: Path, cut: str) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    before = ex.ledger.verify_chain()
    transaction = ex.ledger.transaction
    append = ex.ledger.append_event
    sync = os.fsync
    commit = StagedDagRecord.commit

    def fail_append(conn: sqlite3.Connection, **kwargs: Any) -> tuple[int, str]:
        if kwargs["kind"] == "run_completed" and cut == "append":
            raise OSError("cut")
        return append(conn, **kwargs)

    @contextmanager
    def fail_transaction() -> Iterator[sqlite3.Connection]:
        with transaction() as conn:
            yield conn
            prepared = (ex.dag.root / PENDING).exists()
            if prepared and cut == "before_commit":
                raise OSError("cut")
        if prepared and cut == "after_commit":
            raise OSError("cut")

    def fail_sync(fd: int) -> None:
        if cut == "sync" and ex.dag.root_file.read_text().strip() != p.dag_node_sha256:
            raise OSError("cut")
        sync(fd)

    def fail_return(record: StagedDagRecord) -> str:
        result = commit(record)
        if cut == "response":
            raise OSError("cut")
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ex.ledger, "append_event", fail_append)
        patch.setattr(ex.ledger, "transaction", fail_transaction)
        patch.setattr(os, "fsync", fail_sync)
        patch.setattr(StagedDagRecord, "commit", fail_return)
        with pytest.raises(OSError, match="cut"):
            ex.execute_tier1(request(p.run_id))
    ledger = CustodyLedger(ex.ledger.db_path)
    assert len(list(ex.ledger.db_path.parent.glob(".attempt-*"))) == 2
    if cut in ("append", "before_commit"):
        assert ledger.verify_chain() == before
        assert ex.dag.head() == p.dag_node_sha256
    else:
        assert ledger.verify_chain()[0]
        assert ex.dag.verify_root() == (True, 2)
        assert len(ledger.branch_visible_run_ids("s", "s:main")) == 2


def test_retirement_during_computation_fences_publication(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())

    def retire() -> dict[str, bool]:
        retire_branch_with_invalidation(ex.ledger, ex.dag, session_id="s", branch_id="s:main")
        return {"ok": True}

    concurrent = RuntimeExecutor(
        workspace=ex.workspace,
        policy=ex.policy,
        ledger=ex.ledger,
        dag=ex.dag,
        tier1_handlers={"bulk_de": retire},
    )
    with pytest.raises(ValueError, match="not active"):
        concurrent.execute_tier1(request())
    assert ex.dag.verify_root() == (True, 1)
    assert ex.ledger.branch_visible_run_ids("s", "s:main") == set()


def test_two_writers_and_replayed_marker(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    interrupt_install(ex, "branch_created", p.run_id)
    marker = ex.dag.root / PENDING
    saved = marker.read_bytes()

    def writer(title: str) -> str:
        return str(
            fork_branch(
                ex.ledger,
                ex.dag,
                session_id="s",
                branch_id=title,
                title=title,
                parent_branch_id="C",
            )["dag_node_sha256"]
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        siblings = set(pool.map(writer, ("D", "E")))
    assert ex.dag.verify_root() == (True, 4)
    chain = ex.dag.list_chain()
    assert {node["node_sha256"] for node in chain[-2:]} == siblings
    assert chain[1]["node_sha256"] == json.loads(saved)["node"]
    assert {b["branch_id"] for b in ex.ledger.list_branches("s")} == {"s:main", "C", "D", "E"}
    current = ex.dag.root_file.read_bytes()
    marker.write_bytes(saved)
    with pytest.raises(ValueError, match="Divergent"):
        ex.ledger.list_branches("s")
    assert ex.dag.root_file.read_bytes() == current and marker.read_bytes() == saved


def test_unpaired_legacy_reference_cannot_authorize_a_branch(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    with ex.ledger.transaction() as conn:
        ex.ledger.append_event(
            conn, session_id="s", kind="branch_backtrack", payload={"dag_node_sha256": "a" * 64}
        )
    with pytest.raises(ValueError, match="legacy DAG publication"):
        ex.ledger.list_branches("s")
    assert not ex.dag.root_file.exists()


def test_sql_rollback_cannot_hide_newer_dag(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    saved = tmp_path / "prefix"
    with closing(sqlite3.connect(ex.ledger.db_path)) as db, closing(sqlite3.connect(saved)) as copy:
        db.backup(copy)
    publish(ex, "branch_created", p.run_id)
    with closing(sqlite3.connect(ex.ledger.db_path)) as db, closing(sqlite3.connect(saved)) as copy:
        copy.backup(db)
    with pytest.raises(ValueError, match="Unmatched"):
        CustodyLedger(ex.ledger.db_path, read_only=True).verify_chain()
    with pytest.raises(ValueError, match="Unmatched"):
        ex.freeze_plan(request())
    assert ex.dag.verify_root() == (True, 2)


@pytest.mark.parametrize("cut", ["missing", "mixed", "report"])
def test_studio_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    from starlette.testclient import TestClient

    from devharness.interfaces.studio_api import COOKIE_NAME, StudioRuntime, create_studio_app

    rt = StudioRuntime(workspace=ex.workspace, read_only=True)
    origin = "http://127.0.0.1:8765"
    client = TestClient(create_studio_app(rt), base_url=origin)
    client.cookies.set(COOKIE_NAME, rt.create_session_cookie(origin))
    url = "/api/sessions/s/report" if cut == "report" else "/api/workspace"
    assert client.get(url).status_code == 200
    with monkeypatch.context() as patch:
        if cut == "missing":
            ex.dag.root.rename(tmp_path / "withheld")
            with pytest.raises(ValueError):
                rt.dag.verify_root()
        elif cut == "mixed":
            verify = rt.ledger.verify_chain

            def fork_between_reads() -> tuple[bool, int, str]:
                result = verify()
                publish(ex, "branch_created", p.run_id)
                return result

            patch.setattr(rt.ledger, "verify_chain", fork_between_reads)
        else:
            audit = rt.ops.audit_forking_paths

            def retire_between_reads(sid: str) -> Any:
                publish(ex, "branch_retired", p.run_id)
                return audit(sid)

            patch.setattr(rt.ops, "audit_forking_paths", retire_between_reads)
        response = client.get(url)
        assert (
            response.status_code == 409 and response.json()["error_code"] == "CUSTODY_INCONCLUSIVE"
        )
    if cut == "missing":
        (tmp_path / "withheld").rename(ex.dag.root)
    stable = client.get(url)
    assert stable.status_code == 200
    if cut == "report":
        assert stable.json()["branches"][0]["status"] == "retired"


def test_checkpoint_binding_and_later_compute_invalidation(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    q = ex.execute_tier1(request(p.run_id))
    with pytest.raises(ValueError, match="does not match"):
        fork_branch(
            ex.ledger,
            ex.dag,
            session_id="s",
            parent_branch_id="s:main",
            branch_id="B",
            title="B",
            from_run_id=p.run_id,
            from_dag_node=q.dag_node_sha256,
        )
    fork_branch(
        ex.ledger,
        ex.dag,
        session_id="s",
        parent_branch_id="s:main",
        branch_id="B",
        title="B",
        from_run_id=p.run_id,
        from_dag_node=p.dag_node_sha256,
    )
    publish(ex, "branch_backtrack", p.run_id)
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", p.run_id, "claim")], reason="claim"
    )
    for bid in ("B", "C"):
        ex.execute_tier1(request(p.run_id).model_copy(update={"branch_id": bid}))
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", p.run_id, "compute")], reason="defect"
    )
    saved = ex.ledger.verify_chain()
    for bid in ("B", "C"):
        assert p.run_id in ex.ledger.branch_visible_run_ids("s", bid)
        for parent in (p.run_id, None):
            with pytest.raises(PermissionError, match="compute checkpoint"):
                ex.execute_tier1(request(parent).model_copy(update={"branch_id": bid}))
    assert ex.ledger.verify_chain() == saved


def test_settled_object_required(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    publish(ex, "branch_created", p.run_id)
    assert ex.ledger.verify_chain()[0]
    obj = next(ex.dag.objects_dir.iterdir())
    obj.rename(tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        CustodyLedger(ex.ledger.db_path)
    with pytest.raises(FileNotFoundError):
        ex.ledger.list_branches("s")


@pytest.mark.parametrize("event", ["run_failed", "dag_publication"])
def test_failed_attempt_held_outside_migration_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    ex = workspace((tmp_path / "ws").resolve())
    failed = RuntimeExecutor(workspace=ex.workspace, ledger=ex.ledger, dag=ex.dag, policy=ex.policy)
    append = ex.ledger.append_event

    def interrupt(conn: sqlite3.Connection, **kwargs: Any) -> tuple[int, str]:
        if kwargs["kind"] == event:
            raise OSError("append cut")
        return append(conn, **kwargs)

    monkeypatch.setattr(ex.ledger, "append_event", interrupt)
    before = ex.ledger.verify_chain()
    with pytest.raises(OSError, match="append cut"):
        failed.execute_tier1(request())
    ledger = CustodyLedger(ex.ledger.db_path)
    assert ledger.verify_chain() == before
    (rid,) = ledger.unresolved_attempts()
    outcome = json.loads(next(ex.dag.root.parent.glob(".outcome-*")).read_bytes())
    assert outcome["run_id"] == rid and outcome["status"] == "failed" and outcome["error"]
    assert not list(ex.dag.objects_dir.iterdir())
    assert inspect_archive(ex.workspace, tmp_path).count == 0


@pytest.mark.parametrize("kind", ["plan_frozen", "branch_created", "branch_retired"])
@pytest.mark.parametrize("installed", [True, False])
def test_pre_protocol_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, installed: bool
) -> None:
    """Exercise the original SQL-first order with genuine V2 payloads and no marker."""
    ex = workspace(tmp_path.resolve())

    @contextmanager
    def original(
        dag: ExecutionDAG, session_id: str
    ) -> Iterator[tuple[sqlite3.Connection, Publication]]:
        stage = Publication(dag)
        with ex.ledger.transaction() as conn:
            yield conn, stage
        assert stage.record is not None
        if installed:
            stage.record.commit()
        else:
            stage.record.abort()

    monkeypatch.setattr(ex.ledger, "publication", original)
    if kind == "plan_frozen":
        ex.freeze_plan(request().model_copy(update={"purpose": "benchmark"}))
    elif kind == "branch_created":
        fork_branch(
            ex.ledger, ex.dag, session_id="s", branch_id="B", title="B", parent_branch_id="s:main"
        )
    else:
        publish(ex, kind, "")
    if installed:
        assert CustodyLedger(ex.ledger.db_path).verify_chain()[0]
    else:
        with pytest.raises(ValueError, match="Unreachable"):
            CustodyLedger(ex.ledger.db_path)
        with pytest.raises(ValueError, match="Unreachable"):
            ex.ledger.list_branches("s")
        assert not ex.dag.root_file.exists()


def test_explicit_ledger_only_transitions(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    ex.ledger.create_branch(session_id="s", branch_id="D", title="D")
    ex.ledger.retire_branch(session_id="s", branch_id="D")
    assert CustodyLedger(ex.ledger.db_path).verify_chain()[0]
    assert ex.dag.verify_root() == (True, 0)


def test_draft_crash_and_later_child(tmp_path: Path) -> None:
    ex = workspace((tmp_path / "ws").resolve())
    p = ex.execute_tier1(request())
    head = ex.ledger.verify_chain()
    crash(ex, "run_completed", p.run_id, "draft")
    reopened = CustodyLedger(ex.ledger.db_path)
    assert reopened.verify_chain() == head
    assert len(reopened.unresolved_attempts()) == 1
    assert inspect_archive(ex.workspace, tmp_path).count == 1
    ex.execute_tier1(request(p.run_id))
    assert inspect_archive(ex.workspace, tmp_path).count == 2
    assert len(reopened.unresolved_attempts()) == 1


def test_nested_ledger_only_branch(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    with ex.ledger.transaction() as conn:
        ex.ledger.create_branch(session_id="s", branch_id="D", title="D", conn=conn)
    ledger = CustodyLedger(ex.ledger.db_path)
    with ledger.transaction() as conn:
        ledger.retire_branch(session_id="s", branch_id="D", conn=conn)
    assert CustodyLedger(ex.ledger.db_path).verify_chain()[0]


def test_explicit_node_cutoff_and_discarded_invalid_suffix(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    p = ex.execute_tier1(request())
    q = ex.execute_tier1(request(p.run_id))
    for bid, parent in (("B", q), ("S", p)):
        fork_branch(
            ex.ledger,
            ex.dag,
            session_id="s",
            branch_id=bid,
            title=bid,
            parent_branch_id="s:main",
            from_dag_node=parent.dag_node_sha256,
        )
    assert ex.ledger.branch_visible_run_ids("s", "S") == {p.run_id}
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", q.run_id, "compute")], reason="bad q"
    )
    backtrack_branch(
        ex.ledger,
        ex.dag,
        session_id="s",
        source_branch_id="B",
        new_branch_id="C",
        title="C",
        reason="retain p",
        from_run_id=p.run_id,
    )
    for bid in ("C", "S"):
        assert ex.ledger.branch_visible_run_ids("s", bid) == {p.run_id}
        assert (
            ex.execute_tier1(request(p.run_id).model_copy(update={"branch_id": bid})).status
            == "completed"
        )
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", p.run_id, "compute")], reason="bad p"
    )
    with pytest.raises(PermissionError, match="compute checkpoint"):
        ex.execute_tier1(request().model_copy(update={"branch_id": "S"}))


def test_withdrawal_prevents_new_evidence(tmp_path: Path) -> None:
    ex = workspace(tmp_path.resolve())
    propose_aim(
        ex.ledger,
        session_id="s",
        aim_id="a",
        kind="bulk_de",
        question="synthetic",
        estimand="fixture",
        claim_type="differential_expression",
        definition={},
    )
    for state in ("E1", "E2"):
        transition_aim(ex.ledger, session_id="s", aim_id="a", target_state=state)
    p = ex.execute_tier1(request().model_copy(update={"aim_id": "a"}))
    transition_aim(ex.ledger, session_id="s", aim_id="a", target_state="E3", run_id=p.run_id)
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", p.run_id, "compute")], reason="bad"
    )
    transition_aim(ex.ledger, session_id="s", aim_id="a", target_state="E2")
    with pytest.raises(ValueError, match="Invalidated compute"):
        transition_aim(ex.ledger, session_id="s", aim_id="a", target_state="E3", run_id=p.run_id)
    with pytest.raises(ValueError, match="Invalidated compute"), ex.ledger.transaction() as conn:
        ex.ledger.append_event(
            conn,
            session_id="s",
            kind="critic_reviewed",
            payload={"run_id": p.run_id, "verdict": "PASS"},
        )


def test_migration_requires_exact_publication(tmp_path: Path) -> None:
    ex = workspace((tmp_path / "ws").resolve())
    ex.freeze_plan(request())
    assert inspect_archive(ex.workspace, tmp_path).count == 1
    old = ex.dag.nodes_dir / (ex.dag.head() + ".json")
    data = json.loads(old.read_bytes())
    data["recorded_at"] = "2020-01-01T00:00:00Z"
    new = sha256_json(data)
    old.rename(tmp_path / "saved")
    (ex.dag.nodes_dir / (new + ".json")).write_bytes(canonical_json_bytes(data))
    ex.dag.root_file.write_text(new + "\n")
    assert ex.dag.verify_root() == (True, 1)
    with pytest.raises(Refusal):
        inspect_archive(ex.workspace, tmp_path)


@pytest.mark.parametrize("cut", ["clean", "run_completed", "dag_publication"])
def test_studio_and_export_only_receive_committed_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    from io import BytesIO
    from zipfile import ZipFile

    from devharness.interfaces.studio_api import StudioRuntime
    from devharness.interfaces.studio_report import build_session_package_zip, build_session_report
    from devharness.interfaces.workspace_ops import WorkspaceKernelService

    ex = workspace(tmp_path.resolve())
    ops = WorkspaceKernelService(
        workspace=ex.workspace,
        ledger=ex.ledger,
        dag=ex.dag,
        outputs_dir=ex.dag.root.parent / "outputs",
    )

    def independent_table() -> dict[str, str]:
        table, _, digest = ops.save_result_table("separate", [{"item": 1}], session_id="s")
        return {"table_id": table, "table_sha256": digest}

    # This independent positive must already be committed before fault injection.
    producer = RuntimeExecutor(
        workspace=ex.workspace,
        policy=ex.policy,
        dag=ex.dag,
        ledger=ex.ledger,
        tier1_handlers={"matrix_audit": independent_table},
    )
    prior = producer.execute_tier1(request().model_copy(update={"kernel_id": "matrix_audit"}))
    assert prior.status == "completed" and prior.evidence_tier == "L1"
    independent = prior.payload["table_id"]
    receipt = ex.dag.read_node(prior.dag_node_sha256)["payload"]
    assert receipt["table_id"] == independent and receipt["run_id"] == prior.run_id
    with ex.ledger.transaction() as conn:
        bindings = conn.execute(
            "SELECT e.source_id,a.sha256 FROM dependency_edges e JOIN artifacts a "
            "ON a.session_id=e.session_id AND a.artifact_id=e.target_id "
            "WHERE e.session_id='s' AND e.source_kind='run' AND e.target_kind='artifact' "
            "AND e.edge_use='compute' AND e.target_id=?",
            (independent,),
        ).fetchall()
    assert [tuple(row) for row in bindings] == [(prior.run_id, receipt["table_sha256"])]
    assert ex.ledger.verify_workspace(ex.dag)[2:] == (1, 0)

    emitted = []

    def handler() -> dict[str, str]:
        aid, path, digest = ops.save_result_table(
            "research_findings", [{"finding": "Synthetic result", "value": 42}]
        )
        emitted.append((aid, path))
        return {"table_id": aid, "table_sha256": digest}

    runner = RuntimeExecutor(
        workspace=ex.workspace,
        policy=ex.policy,
        dag=ex.dag,
        ledger=ex.ledger,
        tier1_handlers={"bulk_de": handler},
    )
    append = ex.ledger.append_event

    def fail(conn: sqlite3.Connection, **kwargs: Any) -> tuple[int, str]:
        if kwargs["kind"] == cut:
            raise OSError("cut")
        return append(conn, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ex.ledger, "append_event", fail)
        if cut == "clean":
            assert runner.execute_tier1(request()).status == "completed"
        else:
            with pytest.raises(OSError, match="cut"):
                runner.execute_tier1(request())
    aid, path = emitted[0]
    assert path.is_file()
    runtime = StudioRuntime(workspace=ex.workspace, read_only=True)
    report = build_session_report(
        policy=ex.policy,
        ledger=runtime.ledger,
        dag=runtime.dag,
        ops=runtime.ops,
        session_id="s",
        read_only=True,
        scrub_fn=lambda v: v,
    )
    assert independent in json.dumps(report)
    clean = cut == "clean"
    assert (aid in json.dumps(report)) == clean
    data, _ = build_session_package_zip(
        report=report, ledger=runtime.ledger, ops=runtime.ops, session_id="s", scrub_fn=lambda v: v
    )
    with ZipFile(BytesIO(data)) as bundle:
        assert any(independent.encode() in bundle.read(name) for name in bundle.namelist())
        assert any(aid.encode() in bundle.read(name) for name in bundle.namelist()) == clean
    if not clean:
        for ref in (aid, str(path), f"  {aid}  ", f"  {path}  "):
            with pytest.raises(PermissionError, match="Unpublished"):
                runner.execute_tier1(
                    request().model_copy(update={"parameters": {"expression": ref}})
                )
        assert len(emitted) == 1
        assert runtime.ledger.unresolved_attempts()


def test_invalidated_parameter_stops_before_handler(tmp_path: Path) -> None:
    from devharness.custody.canonical import sha256_file

    ex = workspace(tmp_path.resolve())
    aid = "A"
    path = ex.workspace / "stub.csv"
    path.write_text("id,value\nx,42\n")
    ex.ledger.register_artifact(
        artifact_id=aid,
        session_id="s",
        relative_path=path.name,
        sha256=sha256_file(path),
        fmt="csv",
        measurement_class="metadata_only",
        count_1_verified=False,
        tainted_noncount=False,
        privacy_class="public",
        source_lane="intake",
        metadata={},
    )
    assert ex.ledger.is_artifact_visible_on_branch("s", "s:main", aid)
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("artifact", aid, "compute")], reason="bad"
    )
    for ref in (
        aid,
        str(path.relative_to(ex.workspace)),
        str(path),
        f" {aid} ",
        f" {path} ",
        f" ./{path.relative_to(ex.workspace)} ",
    ):
        with pytest.raises(PermissionError, match="Invalidated"):
            ex.execute_tier1(request().model_copy(update={"parameters": {"expression": ref}}))
    assert not ex.ledger.unresolved_attempts()


@pytest.mark.parametrize("role", ["node", "marker", "result"])
@pytest.mark.parametrize("side", ["before", "after"])
def test_crash_during_link(tmp_path: Path, role: str, side: str) -> None:
    ex = workspace((tmp_path / "ws").resolve())
    crash(ex, "run_completed", "", f"link-{side}-{role}")
    ledger = CustodyLedger(ex.ledger.db_path)
    count = 1 if role == "result" else 0
    assert inspect_archive(ex.workspace, tmp_path).count == count
    assert len(ledger.unresolved_attempts()) == 1 - count
    ex.execute_tier1(request())
    assert inspect_archive(ex.workspace, tmp_path).count == count + 1


@pytest.mark.parametrize("rollback", [False, True])
def test_offline_harvest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rollback: bool) -> None:
    from devharness.runtime.oci import OciEngine, OciExecutionResult, OciExecutionSpec

    ex = workspace((tmp_path / "ws").resolve())
    engine = OciEngine(engine="docker", binary="unused")

    def fake(spec: OciExecutionSpec, **kwargs: Any) -> OciExecutionResult:
        assert spec.output_dir
        (Path(spec.output_dir) / "fixture.csv").write_text("id,value\nx,42\n")
        return OciExecutionResult(
            engine="docker",
            container_id="local-stub",
            returncode=0,
            stdout="",
            stderr="",
            timed_out=False,
        )

    monkeypatch.setattr(engine, "run", fake)
    runner = RuntimeExecutor(
        workspace=ex.workspace,
        ledger=ex.ledger,
        policy=ex.policy,
        dag=ex.dag,
        oci_engine_factory=lambda: engine,
    )
    req = ExecutionRequest(
        session_id="s",
        branch_id="s:main",
        kernel_id="exploratory_python",
        execution_lane="tier2_exploratory",
        purpose="exploratory",
        inline_code="pass",
    )
    if rollback:
        append = ex.ledger.append_event

        def cut(conn: sqlite3.Connection, **kwargs: Any) -> tuple[int, str]:
            if kwargs["kind"] == "dag_publication":
                raise OSError("cut")
            return append(conn, **kwargs)

        monkeypatch.setattr(ex.ledger, "append_event", cut)
        with pytest.raises(OSError, match="cut"):
            runner.execute_tier2_oci(req)
    else:
        result = runner.execute_tier2_oci(req)
        assert result.status == "completed"
        assert len(result.payload["harvested_outputs"]) == 1
    assert inspect_archive(ex.workspace, tmp_path).count == int(not rollback)
    assert len(list(ex.dag.objects_dir.iterdir())) == int(not rollback)
    with ex.ledger.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM artifacts").fetchone()[0] == int(not rollback)


def test_explicit_registration_during_failed_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devharness.custody.canonical import sha256_file

    ex = workspace((tmp_path / "ws").resolve())
    path = ex.workspace / "outputs" / "stub.csv"
    path.parent.mkdir()

    def handler(**kw: Any) -> dict[str, str]:
        path.write_text("id,value\nx,42\n")
        with ex.ledger.transaction() as c:
            ex.ledger.register_artifact(
                conn=c,
                artifact_id="T",
                session_id="s",
                relative_path="outputs/stub.csv",
                sha256=sha256_file(path),
                fmt="csv",
                measurement_class="derived_result",
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class="public",
                source_lane="tier1_curated",
                metadata={},
            )
        return {"table_id": "T", "table_sha256": sha256_file(path)}

    runner = RuntimeExecutor(
        workspace=ex.workspace,
        ledger=ex.ledger,
        dag=ex.dag,
        policy=ex.policy,
        tier1_handlers={"bulk_de": handler},
    )
    append = ex.ledger.append_event

    def cut(conn: sqlite3.Connection, **kwargs: Any) -> tuple[int, str]:
        if kwargs["kind"] == "run_completed":
            raise OSError("cut")
        return append(conn, **kwargs)

    monkeypatch.setattr(ex.ledger, "append_event", cut)
    with pytest.raises(OSError, match="cut"):
        runner.execute_tier1(request())
    assert inspect_archive(ex.workspace, tmp_path).paths == ()
    with ex.ledger.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 0
    for ref in (" T ", " ./outputs/stub.csv  ", "outputs/../outputs/stub.csv"):
        with pytest.raises(PermissionError, match="Unpublished"):
            runner.execute_tier1(request().model_copy(update={"parameters": {"expression": ref}}))


def test_retained_artifact_and_ledger_dag_cutoff(tmp_path: Path) -> None:
    from devharness.interfaces.workspace_ops import WorkspaceKernelService

    ex = workspace(tmp_path.resolve())
    ops = WorkspaceKernelService(
        workspace=ex.workspace,
        dag=ex.dag,
        ledger=ex.ledger,
        outputs_dir=ex.dag.root.parent / "outputs",
    )

    def handler() -> dict[str, str]:
        aid, _, digest = ops.save_result_table("result", [{"value": 42}])
        return {"table_id": aid, "table_sha256": digest}

    runner = RuntimeExecutor(
        workspace=ex.workspace,
        ledger=ex.ledger,
        dag=ex.dag,
        policy=ex.policy,
        tier1_handlers={"bulk_de": handler},
    )
    p = runner.execute_tier1(request())
    q = runner.execute_tier1(request(p.run_id))
    fork_branch(
        ex.ledger,
        ex.dag,
        session_id="s",
        parent_branch_id="s:main",
        branch_id="B",
        title="B",
        from_artifact_ids=[q.payload["table_id"]],
    )
    ex.ledger.create_branch(
        session_id="s",
        parent_branch_id="s:main",
        branch_id="S",
        title="S",
        fork_from_dag_node=p.dag_node_sha256,
    )
    assert ex.ledger.branch_visible_run_ids("s", "S") == {p.run_id}
    propagate_invalidation(
        ex.ledger, session_id="s", seeds=[("run", q.run_id, "compute")], reason="bad"
    )
    with pytest.raises(PermissionError, match="artifact checkpoint"):
        runner.execute_tier1(request().model_copy(update={"branch_id": "B"}))
    backtrack_branch(
        ex.ledger,
        ex.dag,
        session_id="s",
        source_branch_id="B",
        new_branch_id="C",
        title="C",
        reason="retain p",
        from_run_id=p.run_id,
    )
    for bid in ("S", "C"):
        assert (
            runner.execute_tier1(request(p.run_id).model_copy(update={"branch_id": bid})).status
            == "completed"
        )


@pytest.mark.parametrize("rollback", ["transaction", "savepoint", "none"])
def test_nested_output_commit_boundary(tmp_path: Path, rollback: str) -> None:
    from devharness.custody.canonical import sha256_file

    ex = workspace((tmp_path / "ws").resolve())

    def register(c: sqlite3.Connection, aid: str) -> None:
        path = ex.workspace / f"{aid}.csv"
        path.write_text(f"id,value\n{aid},42\n")
        ex.ledger.register_artifact(
            conn=c,
            artifact_id=aid,
            session_id="s",
            relative_path=path.name,
            sha256=sha256_file(path),
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
        )

    def handler() -> dict[str, bool]:
        try:
            with ex.ledger.transaction() as conn:
                conn.execute("SAVEPOINT first_output")
                register(conn, "first")
                if rollback == "transaction":
                    raise OSError("abort first")
                if rollback == "savepoint":
                    conn.execute("ROLLBACK TO first_output")
                conn.execute("RELEASE first_output")
        except OSError as exc:
            assert str(exc) == "abort first"
        with ex.ledger.transaction() as conn:
            register(conn, "second")
        return {"ok": True}

    runner = RuntimeExecutor(
        workspace=ex.workspace,
        ledger=ex.ledger,
        dag=ex.dag,
        policy=ex.policy,
        tier1_handlers={"bulk_de": handler},
    )
    result = runner.execute_tier1(request())
    assert result.status == "completed"
    expected = {"first", "second"} if rollback == "none" else {"second"}
    ledger = CustodyLedger(ex.ledger.db_path)
    with ledger.transaction() as conn:
        assert {row[0] for row in conn.execute("SELECT artifact_id FROM artifacts")} == expected
        assert {
            row[0]
            for row in conn.execute(
                "SELECT target_id FROM dependency_edges WHERE source_id=? "
                "AND target_kind='artifact'",
                (result.run_id,),
            )
        } == expected
    assert set(inspect_archive(ex.workspace, tmp_path).paths) == {f"{aid}.csv" for aid in expected}
    if rollback != "none":
        assert (ex.workspace / "first.csv").is_file()
        with pytest.raises(PermissionError, match="Unpublished"):
            runner.execute_tier1(
                request().model_copy(update={"parameters": {"expression": " first.csv "}})
            )
