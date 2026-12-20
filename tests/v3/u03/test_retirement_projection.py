"""Synthetic matched design and access projections across R01 and R04."""

from contextlib import closing
from pathlib import Path
from typing import Any

import anndata as ad
import numpy as np
import pandas as pd
import pytest
from scipy.stats import t

from devharness.bio.design import bulk_design_digest
from devharness.custody.canonical import sha256_file
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import propose_aim
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.interfaces.workspace_ops import WorkspaceKernelService, _review_donor_basis
from devharness.runtime.executor import ExecutionRequest


def _service(path: Path) -> WorkspaceKernelService:
    return WorkspaceKernelService(
        workspace=path,
        ledger=CustodyLedger(path / "db.sqlite3", workspace_mode="public_only"),
        dag=ExecutionDAG(path / "dag"),
        outputs_dir=path / "outputs",
    )


@pytest.mark.parametrize("batch", ["batch", "Plate", "sequencing_run"])
def test_registered_bulk_basis(tmp_path: Path, batch: str) -> None:
    service = _service(tmp_path)
    keys = [f"s{i:02}" for i in range(12)]
    arm = np.arange(12) % 2
    labels = np.repeat([2, 0, 1], 4)
    path = tmp_path / "x.csv"
    frame = pd.DataFrame(dict(sample_id=keys, donor_id=keys, arm=arm))
    frame[batch] = labels
    frame.iloc[::-1].to_csv(path, index=False)
    params: dict[str, Any] = dict(metadata="x.csv", target_term="arm", batch_columns=[batch])
    census: dict[str, Any] = {}

    def review(formula: str, **columns: Any) -> list[str]:
        design = pd.DataFrame(columns, index=keys, dtype=float)
        digest = bulk_design_digest(design, keys, "donor_id", "arm")
        meta = dict(
            bulk_sources_sha256={"expression": "unused", "metadata": sha256_file(path)},
            bulk_design_sha256=digest,
        )
        return service._bulk_review_direction("s", dict(params, formula=formula), meta, census)

    intercept = np.ones(12)
    for term in (batch, f"C({batch})"):
        dummy = {f"{term}[T.{j}]": labels == j for j in (1, 2)}
        assert review(f"~ arm + {term}", Intercept=intercept, arm=arm, **dummy) == ["arm", "0", "1"]
        assert census["df_resid"] == 8
    with pytest.raises(ValueError, match="Changed bulk design"):
        review(f"~ arm + {batch}", Intercept=intercept, arm=arm, **{batch: labels})
    blocks = {f"C({batch})[{j}]": labels == j for j in (0, 1, 2)}
    assert review(f"~ 0 + C({batch}) + arm", **blocks, arm=arm) == ["arm", "0", "1"]
    assert census["df_resid"] == 8

    frame.drop(columns=batch, inplace=True)
    params["batch_columns"] = []
    frame["age"] = np.arange(12)
    frame.to_csv(path, index=False)
    with pytest.raises(ValueError, match="arm contrast"):
        review("~ 0 + arm + age", arm=arm, age=frame.age.to_numpy())
    with pytest.raises(ValueError, match="arm contrast"):
        review(
            "~ arm * age",
            Intercept=intercept,
            arm=arm,
            age=frame.age.to_numpy(),
            **{"arm:age": arm * frame.age.to_numpy()},
        )
    frame["arm"] = 2 * arm
    frame.to_csv(path, index=False)
    with pytest.raises(ValueError, match="target scale"):
        review("~ arm", Intercept=intercept, arm=2 * arm)
    assert review("~ C(arm)", Intercept=intercept, **{"C(arm)[T.2]": arm}) == [
        "C(arm)[T.2]",
        "0",
        "2",
    ]
    reversed_arm = "~ C(arm, Treatment(reference='2'))"
    assert review(reversed_arm, Intercept=intercept, **{"C(arm)[T.0]": 1 - arm}) == [
        "C(arm)[T.0]",
        "2",
        "0",
    ]
    params.update(numerator="2", denominator="0")
    with pytest.raises(ValueError, match="Conflicting target direction"):
        review(reversed_arm, Intercept=intercept, **{"C(arm)[T.0]": 1 - arm})


def _donors(path: Path, numeric: bool) -> dict[str, Any]:
    donor = np.repeat(np.arange(12), 6)
    batch = donor // 4
    obs = pd.DataFrame(
        dict(
            donor_id=[f"d{i:02}" for i in donor],
            arm=np.where(donor % 2, "B", "A"),
            batch=batch if numeric else [f"b{i}" for i in batch],
            age=np.repeat([3, 1, 4, 2, 1, 4, 3, 5, 3, 4, 1, 2], 6),
            site=1,
        ),
        index=[f"cell{i}" for i in range(len(donor))],
    )
    matrix = np.random.default_rng(103).poisson(12, (len(obs), 10))
    ad.AnnData(X=matrix, obs=obs).write_h5ad(path / "cells.h5ad")
    return dict(
        expression="cells.h5ad",
        condition_column="arm",
        numerator="B",
        denominator="A",
        unit_column="donor_id",
        covariates=["age", "batch", "site"],
    )


@pytest.mark.parametrize("numeric", [True, False])
def test_registered_donor_basis(tmp_path: Path, numeric: bool) -> None:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "public_only")
    params = _donors(ws, numeric)
    kernel = "scrna_pseudobulk_dreamlet"
    ctl = DevHarnessMcpController(ws)
    try:
        ctl.ledger.create_session(session_id="s", title="projection", workspace_mode="public_only")
        propose_aim(
            ctl.ledger,
            session_id="s",
            aim_id="a",
            kind=kernel,
            question="test",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        res = ctl.executor.execute_tier1(
            ExecutionRequest(
                session_id="s",
                branch_id="s:main",
                aim_id="a",
                kernel_id=kernel,
                execution_lane="tier1_curated",
                purpose="exploratory",
                parameters=params,
            )
        )
        assert res.status == "completed", res.error
        report = ctl.ops.run_critic_review(
            session_id="s",
            aim_id="a",
            run_id=res.run_id,
            claim_type="differential_expression",
            requested_tier="L1",
        )
        census = report["table_census"]["primary"]
        # #46 alone still fits a numeric slope. Only the composed kernel fixes it.
        table = pd.read_parquet(ctl.ops.resolve_table(res.payload["table_id"]))
        widths = (table.upper - table.lower) / (2 * table.se)
        assert len(widths) == 10 and np.isfinite(widths).all()
        if numeric and np.allclose(widths, t.ppf(0.975, 8), atol=1e-10, rtol=0):
            assert res.payload["pseudobulk_formula"] == "~ _arm + age + batch"
            assert report["verdict"] == "VETO" and census["integrity_hold"]
        else:
            np.testing.assert_allclose(widths, t.ppf(0.975, 7), atol=1e-10, rtol=0)
            assert res.payload["pseudobulk_formula"] == "~ _arm + age + C(batch)"
            assert report["verdict"] == "PASS" and census["adjustment_verified"]
            assert census["df_resid"] == 7 and census["family_size"] == 10
        assert report["clinical_release_allowed"] is False
        (run,) = ctl.ops._load_forking_paths_input("s").runs
        with ctl.ledger.transaction() as conn:
            registered = [
                row[0]
                for row in conn.execute(
                    "SELECT seq FROM events WHERE session_id='s' AND kind='artifact_registered' "
                    "ORDER BY seq"
                )
            ]
        assert len(registered) == 2
        assert run.first_access_seq == registered[0] < registered[1] < run.event_seq
        assert ctl.ledger.verify_chain()[0]
    finally:
        ctl.close()


def test_donor_basis_proof() -> None:
    donors = pd.DataFrame(
        dict(
            _arm=np.arange(12) % 2,
            batch=np.repeat([2, 0, 1], 4),
            age=[3, 1, 4, 2, 1, 4, 3, 5, 3, 4, 1, 2],
            site=1,
        )
    )
    fields = ["age", "batch"]
    formula = "~ _arm + age + C(batch)"
    assert _review_donor_basis(donors, fields, formula) == 7
    for wrong in (None, "~ _arm + age + batch", "~ _arm + C(age) + batch"):
        with pytest.raises(ValueError, match="Unresolved pseudobulk design"):
            _review_donor_basis(donors, fields, wrong)
    with pytest.raises(ValueError, match="Unresolved batch identity"):
        _review_donor_basis(donors, ["age"], "~ _arm + age")
    with pytest.raises(ValueError, match="rank_deficient_design"):
        _review_donor_basis(donors.assign(batch=donors["_arm"]), fields, formula)
    for missing in ("unknown", "", None):
        with pytest.raises(ValueError, match="Missing"):
            _review_donor_basis(donors.assign(site=missing), fields, formula)


def test_registration_chronology(tmp_path: Path) -> None:
    service = _service(tmp_path)
    row = dict(
        run_id="r",
        plan_id="p",
        branch_id="s:main",
        aim_id="a",
        kernel_id="bulk_de",
        execution_lane="tier1_curated",
        purpose="exploratory",
        evidence_tier="L1",
        created_at="",
        plan_json="{}",
        receipt_json='{"table_id":"t","table_sha256":"sha"}',
    )

    def first(status: str, registered: dict[str, tuple[int, str]]) -> int | None:
        return service._build_audit_run_record(
            dict(row, status=status),
            session_id="s",
            run_seqs={"r": 8},
            edge_inputs={},
            edge_outputs={"r": ["t"]},
            registrations=registered,
        ).first_access_seq

    assert first("completed", {"t": (3, "sha")}) == 3
    for status in ("failed", "cancelled", "abstained"):
        assert first(status, {"t": (3, "sha")}) is None
    for wrong in ({}, {"t": (3, "other")}, {"t": (9, "sha")}):
        with pytest.raises(ValueError, match="registration"):
            first("completed", wrong)
    row["kernel_id"] = "scrna_nb_countsplit"
    assert first("completed", {"t": (3, "sha")}) is None


@pytest.mark.parametrize("term", ["batch", "C(batch)"])
def test_consumed_bulk_review(tmp_path: Path, term: str) -> None:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "public_only")
    keys = [f"x{i:02}" for i in range(12)]
    arm = np.array([0, 0, 0, 1, 0, 1, 1, 1, 0, 0, 1, 1])
    batch = np.repeat([0, 1, 2], 4)
    # Within-batch residuals sum to zero and are orthogonal to arm.
    values = 10 + 5 * arm + np.repeat([0, 30, 2], 4)
    values[:3] += [3, -1, -2]
    pd.DataFrame(dict(sample_id=keys, donor_id=keys, arm=arm, batch=batch)).iloc[::-1].to_csv(
        ws / "meta.csv", index=False
    )
    pd.DataFrame([values, np.arange(12)], columns=keys, index=["g", "h"]).to_csv(
        ws / "y.csv", index_label="gene_id"
    )
    params = dict(
        metadata="meta.csv",
        expression="y.csv",
        formula=f"~ arm + {term}",
        target_term="arm",
        batch_columns=["batch"],
        measurement_class="continuous_normalized",
    )
    # Resolve through a committed L1 producer, preserving quarantine of orphan outputs.
    with closing(DevHarnessMcpController(ws)) as ctl:
        ctl.ledger.create_session(session_id="s", title="bulk", workspace_mode="public_only")
        run = ctl.executor.execute_tier1(
            ExecutionRequest(
                session_id="s",
                branch_id="s:main",
                kernel_id="bulk_de",
                execution_lane="tier1_curated",
                purpose="exploratory",
                parameters=params,
            )
        )
        assert run.status == "completed" and run.evidence_tier == "L1", run.error
        result = run.payload
        service = ctl.ops
        census: dict[str, Any] = {}
        path = service.resolve_table(result["table_id"], session_id="s")
        assert sha256_file(path) == result["table_sha256"]
        table = pd.read_parquet(path)
        assert table.feature_id.tolist() == ["g", "h"]
        assert ctl.ledger.verify_chain()[0]
        # A standalone legacy bare slope consumes three columns. Independent
        # nominal indicator bytes and four-column df are required for acceptance.
        legacy = pd.DataFrame(dict(Intercept=1.0, arm=arm, batch=batch), index=keys)
        if result["bulk_design_sha256"] == bulk_design_digest(legacy, keys, "donor_id", "arm"):
            assert term == "batch"
            with pytest.raises(ValueError, match="Changed bulk design"):
                service._bulk_review_direction("s", params, result, census)
        else:
            assert table.iloc[0].effect == pytest.approx(5, abs=1e-10, rel=0)
            assert service._bulk_review_direction("s", params, result, census) == [
                "arm",
                "0",
                "1",
            ]
            assert census["df_resid"] == 8
