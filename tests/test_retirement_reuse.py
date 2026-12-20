"""RET-02/04. A new receipt cannot give another attempt's file a new producer."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from devharness.custody import dag, fs
from devharness.custody import ledger as ledger_module
from devharness.custody.canonical import sha256_file, sha256_json
from devharness.runtime.executor import RuntimeExecutor

if TYPE_CHECKING:
    import test_retirement_quarantine as quarantine
else:
    from tests import test_retirement_quarantine as quarantine

owner = quarantine.owner
client = quarantine.client


@pytest.mark.parametrize("outcome", ["failed", "rejected"])
@pytest.mark.parametrize("alias", ["original_id", "same_path", "hardlink", "rename", "swap"])
def test_attempt_cannot_relabel_an_unpublished_file(
    owner: quarantine.Owner, client: TestClient, outcome: str, alias: str
) -> None:
    # Exercise the real estimator and its full family receipt for both attempts.
    expression = owner.workspace / "expression.csv"
    expression.write_text(
        "gene_id,S0,S1,S2,S3,S4,S5,S6,S7\nSYNTHETIC_GENE,1.1,1.2,1.3,1.4,3.1,3.2,3.3,3.4\n"
    )
    units = owner.workspace / "units.csv"
    units.write_text(
        "sample_id,donor_id,arm\n" + "".join(f"S{i},D{i},{i // 4}\n" for i in range(8))
    )
    for path in (expression, units):
        owner.ops.register_derived_artifact(
            artifact_id=path.stem,
            session_id="s",
            path=path,
            fmt="csv",
            source_lane="intake",
            metadata={},
            measurement_class="continuous_normalized" if path == expression else "metadata_only",
        )
    inputs = ("expression", "units")
    parents = tuple((aid, "bulk_de_input") for aid in inputs)
    generated: list[dict[str, Any]] = []
    steps = iter(("original", "alias", "fresh"))

    def handler(**kwargs: Any) -> dict[str, Any]:
        stage = next(steps)
        if stage == "alias":
            result = dict(generated[0])
            path = owner.workspace / result["table_path"]
            if alias != "original_id":
                candidate = path.with_name("candidate.parquet")
                if alias == "same_path":
                    candidate = path
                elif alias == "hardlink":
                    candidate.hardlink_to(path)
                elif alias == "rename":
                    path.rename(candidate)
                else:
                    candidate.write_bytes(path.read_bytes())
                aid = "candidate"
                digest = owner.ops.register_derived_artifact(
                    artifact_id=aid,
                    session_id="s",
                    path=candidate,
                    fmt="parquet",
                    source_lane="tier1_curated",
                    metadata={"prefix": "bulk_de"},
                    parents=parents,
                )
                result.update(
                    table_id=aid,
                    table_sha256=digest,
                    table_path=candidate.relative_to(owner.workspace).as_posix(),
                )
                if alias == "swap":
                    candidate.unlink()
                    candidate.hardlink_to(path)
        else:
            result = owner.ops.handle_bulk_de(**kwargs)
            generated.append(result)
        if stage == "original" and outcome == "failed":
            raise ValueError("synthetic failure after writing")
        return result | {"evidence_tier": "L2" if stage == "original" else "L1"}

    def executor() -> RuntimeExecutor:
        return RuntimeExecutor(
            workspace=owner.workspace,
            ledger=owner.ledger,
            dag=owner.dag,
            policy=owner.policy,
            tier1_handlers={"bulk_de": handler, "matrix_audit": lambda: {"audit": True}},
        )

    request = quarantine._request(
        "bulk_de",
        input_artifact_ids=inputs,
        parameters=dict(
            expression="expression",
            metadata="units",
            measurement_class="continuous_normalized",
            formula="~ arm",
            target_term="arm",
            unit_column="donor_id",
        ),
    )
    if outcome == "failed":
        first = executor().execute_tier1(request)
        assert first.status == "failed" and "synthetic failure" in str(first.error)
    else:
        with pytest.raises((PermissionError, ValueError), match="retired"):
            executor().execute_tier1(request)
    quarantine._seal_audit(owner, executor())
    old_id, old_digest = generated[0]["table_id"], generated[0]["table_sha256"]
    old_path = owner.workspace / generated[0]["table_path"]
    assert client.get(f"/api/sessions/s/table/{old_id}").status_code in (404, 409)
    forbidden = [old_id, "candidate.parquet", "SYNTHETIC_GENE"]
    assert not quarantine._package(client, forbidden)["key_findings"]
    retry = executor().execute_tier1(request)
    assert retry.status == "failed" and "output" in str(retry.error)
    for aid in (old_id, "candidate"):
        assert client.get(f"/api/sessions/s/table/{aid}").status_code in (404, 409)
        assert not owner.ledger.is_artifact_visible_on_branch("s", "s:main", aid)
    assert not quarantine._package(client, forbidden)["key_findings"]
    retained = old_path.with_name("candidate.parquet") if alias == "rename" else old_path
    assert sha256_file(retained) == old_digest
    # The same computation independently serialized to another file is legitimate.
    corrected = request.model_copy(
        update={"force_retry_reason": "Recompute on a fresh independent file"}
    )
    fresh = executor().execute_tier1(corrected)
    assert fresh.status == "completed" and fresh.evidence_tier == "L1", fresh.error
    aid, digest = generated[1]["table_id"], generated[1]["table_sha256"]
    path = owner.workspace / generated[1]["table_path"]
    assert digest == old_digest and not path.samefile(retained)
    assert client.get(f"/api/sessions/s/table/{aid}").is_success
    (finding,) = quarantine._package(client, [old_id, "candidate.parquet"])["key_findings"]
    assert finding["source_artifact_id"] == aid and finding["source_run_id"] == fresh.run_id
    assert finding["label"] == "SYNTHETIC_GENE"
    cached = executor().execute_tier1(corrected.model_copy(update={"use_cache": True}))
    assert cached.cache_hit and cached.cache_source_run_id == fresh.run_id
    assert cached.payload["table_id"] == aid
    assert owner.ledger.verify_chain()[0] and owner.dag.verify_root()[0]


def _file_executor(owner: quarantine.Owner, paths: list[Path], *, succeed: bool) -> RuntimeExecutor:
    def produce(**_kwargs: Any) -> dict[str, Any]:
        aid, path, digest = owner.ops.save_result_table("audit", [{"metric": "test", "value": 4}])
        paths.append(path)
        if not succeed:
            raise ValueError("failure after registration")
        return {"table_id": aid, "table_sha256": digest}

    return RuntimeExecutor(
        workspace=owner.workspace,
        ledger=owner.ledger,
        dag=owner.dag,
        policy=owner.policy,
        tier1_handlers={"matrix_audit": produce},
    )


@pytest.mark.parametrize("variant", ["rename", "hardlink"])
def test_raw_alias_refused_before_handler(owner: quarantine.Owner, variant: str) -> None:
    paths: list[Path] = []
    failed = _file_executor(owner, paths, succeed=False).execute_tier1(
        quarantine._request("matrix_audit")
    )
    assert failed.status == "failed" and len(paths) == 1
    alias = owner.workspace / "alias.parquet"
    if variant == "hardlink":
        alias.hardlink_to(paths[0])
    else:
        paths[0].rename(alias)
    executor = _file_executor(owner, paths, succeed=True)
    request = quarantine._request("matrix_audit", parameters={"expression": alias.name})
    with pytest.raises(PermissionError, match="Unpublished run output cannot be reused"):
        owner.ledger.require_no_unpublished_input(str(alias))
    with pytest.raises(PermissionError, match="Unpublished run output cannot be reused"):
        executor.execute_tier1(request)
    assert len(paths) == 1
    fresh = owner.workspace / "independent.csv"
    fresh.write_text("gene_id,A,B\ng,4,5\n")
    good = executor.execute_tier1(
        quarantine._request("matrix_audit", parameters={"expression": fresh.name})
    )
    assert good.status == "completed" and len(paths) == 2
    owner.ledger.require_no_unpublished_input(good.payload["table_id"])
    owner.ledger.require_no_unpublished_input(str(paths[1]))
    assert owner.ledger.verify_chain()[0] and owner.dag.verify_root()[0]


def test_alias_swap_after_run_event_aborts_publication(
    owner: quarantine.Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths: list[Path] = []
    request = quarantine._request("matrix_audit")
    failed = _file_executor(owner, paths, succeed=False).execute_tier1(request)
    assert failed.status == "failed"
    append = owner.ledger.append_event
    swapped: list[str] = []

    def swap(*args: Any, **kwargs: Any) -> tuple[int, str]:
        result = append(*args, **kwargs)
        if kwargs["kind"] == "run_completed":
            assert sha256_file(paths[0]) == sha256_file(paths[1])
            assert not paths[0].samefile(paths[1])
            paths[0].replace(paths[1])
            swapped.append(kwargs["payload"]["run_id"])
        return result

    monkeypatch.setattr(owner.ledger, "append_event", swap)
    with pytest.raises(PermissionError, match="output"):
        _file_executor(owner, paths, succeed=True).execute_tier1(request)
    assert len(swapped) == 1
    with owner.ledger.transaction() as conn:
        assert not conn.execute("SELECT 1 FROM runs WHERE run_id=?", swapped).fetchone()
        assert (
            conn.execute("SELECT status FROM runs WHERE run_id=?", (failed.run_id,)).fetchone()[0]
            == "failed"
        )
    assert owner.ledger.verify_chain()[0] and owner.dag.verify_root()[0]


def _mock_birth(monkeypatch: pytest.MonkeyPatch, birth: int | None) -> None:
    # Eager and deferred publication import the same birth-time helper in different layers.
    for module in (fs, ledger_module, dag):
        if hasattr(module, "output_birth_ns"):
            monkeypatch.setattr(module, "output_birth_ns", lambda path, info: birth)


def test_swapped_committed_file_cannot_reenter_by_id_or_path(owner: quarantine.Owner) -> None:
    _assert_swap_refused(owner)


@pytest.mark.parametrize(("before", "after"), [(7, 7), (None, 7), (7, None), (None, None)])
def test_delivery_with_variable_birth_time(
    owner: quarantine.Owner,
    monkeypatch: pytest.MonkeyPatch,
    before: int | None,
    after: int | None,
) -> None:
    _mock_birth(monkeypatch, before)
    _assert_swap_refused(owner, lambda: _mock_birth(monkeypatch, after))


def _assert_swap_refused(
    owner: quarantine.Owner, after_swap: Callable[[], None] | None = None
) -> None:
    paths: list[Path] = []
    request = quarantine._request("matrix_audit")
    assert _file_executor(owner, paths, succeed=False).execute_tier1(request).status == "failed"
    executor = _file_executor(owner, paths, succeed=True)
    good = executor.execute_tier1(request)
    assert good.status == "completed"
    aid = good.payload["table_id"]
    assert sha256_file(paths[0]) == sha256_file(paths[1])
    owner.ledger.require_no_unpublished_input(aid)
    owner.ledger.require_no_unpublished_input(str(paths[1]))
    with owner.ledger.transaction() as conn:
        owner.ledger.require_current_run(conn, session_id="s", run_id=good.run_id)
    paths[0].replace(paths[1])
    if after_swap is not None:
        after_swap()
    with owner.ledger.transaction() as conn:
        with pytest.raises(PermissionError, match="output"):
            owner.ledger.require_current_run(conn, session_id="s", run_id=good.run_id)
        for ref in (aid, str(paths[1])):
            with pytest.raises(PermissionError, match="Unpublished run output cannot be reused"):
                owner.ledger.require_no_unpublished_input(ref, conn=conn)
    with pytest.raises(PermissionError, match="Unpublished run output cannot be reused"):
        executor.execute_tier1(quarantine._request("matrix_audit", input_artifact_ids=(aid,)))
    assert len(paths) == 2
    assert owner.ledger.verify_chain()[0] and owner.dag.verify_root()[0]


@pytest.mark.parametrize(("before", "after"), [(None, 7), (7, None), (7, 7), (None, None)])
def test_renamed_file_never_acquires_a_new_birth(
    owner: quarantine.Owner,
    monkeypatch: pytest.MonkeyPatch,
    before: int | None,
    after: int | None,
) -> None:
    _mock_birth(monkeypatch, before)
    paths: list[Path] = []
    request = quarantine._request("matrix_audit")
    executor = _file_executor(owner, paths, succeed=False)
    assert executor.execute_tier1(request).status == "failed"
    moved = paths[0].rename(owner.workspace / "moved.parquet")
    _mock_birth(monkeypatch, after)
    with pytest.raises(PermissionError, match="Unpublished run output"):
        owner.ledger.require_no_unpublished_input(str(moved))

    def retry() -> dict[str, Any]:
        digest = owner.ops.register_derived_artifact(
            artifact_id="renamed",
            session_id="s",
            path=moved,
            fmt="parquet",
            source_lane="tier1_curated",
            metadata={},
        )
        return {"table_id": "renamed", "table_sha256": digest}

    executor._tier1_handlers["matrix_audit"] = retry
    result = executor.execute_tier1(request)
    assert result.status == "failed" and "output" in str(result.error)
    assert owner.ledger.verify_chain()[0] and owner.dag.verify_root()[0]


def test_known_new_birth_can_reuse_an_inode(
    owner: quarantine.Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_birth(monkeypatch, 7)
    paths: list[Path] = []
    request = quarantine._request("matrix_audit")
    assert _file_executor(owner, paths, succeed=False).execute_tier1(request).status == "failed"
    previous = paths[0].stat()
    previous_digest = sha256_file(paths[0])
    # Inode recycling is possible only once the previous file is gone.
    paths[0].unlink()
    actual_stat = Path.stat

    def recycled(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        info = actual_stat(path, follow_symlinks=follow_symlinks)
        if path.parent == paths[0].parent and path.suffix == ".parquet" and path != paths[0]:
            fields = list(info)
            fields[1] = previous.st_ino
            return os.stat_result(fields)
        return info

    _mock_birth(monkeypatch, 8)
    monkeypatch.setattr(Path, "stat", recycled)
    run = _file_executor(owner, paths, succeed=True).execute_tier1(request)
    assert run.status == "completed", run.error
    assert not paths[0].exists() and paths[1].stat().st_ino == previous.st_ino
    assert sha256_file(paths[1]) == previous_digest
    owner.ledger.require_no_unpublished_input(run.payload["table_id"])
    with owner.ledger.transaction() as conn:
        owner.ledger.require_current_run(conn, session_id="s", run_id=run.run_id)


def test_legacy_missing_birth_digest_blocks_renamed_input(
    owner: quarantine.Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = owner.workspace / "legacy.csv"
    old.write_text("metric,value\nold,12\n")
    info = old.stat()
    owner.ops.register_derived_artifact(
        artifact_id="legacy",
        session_id="s",
        path=old,
        fmt="csv",
        source_lane="tier1_curated",
        metadata={
            "_output_attempt": "abandoned",
            "_output_file": sha256_json([info.st_dev, info.st_ino, None]),
        },
    )
    moved = old.rename(owner.workspace / "new.csv")
    _mock_birth(monkeypatch, 7)
    with pytest.raises(PermissionError, match="Unpublished run output"):
        owner.ledger.require_no_unpublished_input(str(moved))
