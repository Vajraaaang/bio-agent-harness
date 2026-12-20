"""RET-02/04. A new receipt cannot give another attempt's file a new producer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from devharness.custody.canonical import sha256_file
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
