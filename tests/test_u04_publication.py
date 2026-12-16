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

from devharness.custody.canonical import canonical_json_bytes
from devharness.custody.dag import PENDING, ExecutionDAG, Publication, StagedDagRecord
from devharness.custody.epistemic import (
    backtrack_branch,
    fork_branch,
    propagate_invalidation,
    retire_branch_with_invalidation,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.legacy_v2.reader import inspect_archive
from devharness.custody.policy import init_workspace_policy, load_workspace_policy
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
