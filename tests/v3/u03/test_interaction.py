"""Validate the retained ledger review against the inputs, not the output count."""

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from evals.cohorts import build_calibrated_bulk_cohort, write_calibrated_scrna_cohort_h5ad

from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.registry import BulkDEParams
from devharness.custody.epistemic import evaluate_stopping, propose_aim, transition_aim
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces import workspace_ops
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.runtime.executor import ExecutionRequest


@pytest.mark.parametrize(
    "mutation",
    ["none", "omit", "wrong_q", "substitute", "pb", "metadata", "lengths", "causal", "null"],
)
def test_registered_family(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str) -> None:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "public_only")
    kernel = "bulk_de"
    params: dict[str, Any] = dict(
        expression="y.csv",
        metadata="x.csv",
        formula="~ arm + batch",
        target_term="arm",
        batch_columns=["batch"],
    )
    cohort = build_calibrated_bulk_cohort()
    meta = cohort["metadata"]
    meta["sample_id"] = meta.donor_id
    df = pd.DataFrame(cohort["counts"], columns=meta.sample_id, index=cohort["genes"])
    df.loc["zero"] = 0
    df.iloc[::-1].to_csv(ws / "y.csv", index_label="feature_id")
    meta.to_csv(ws / "x.csv", index=False)
    if mutation == "lengths":
        params["effective_lengths"] = "lengths.csv"
        (df + 100).to_csv(ws / "lengths.csv", index_label="feature_id")
    if mutation == "pb":
        kernel = "scrna_pseudobulk_dreamlet"
        write_calibrated_scrna_cohort_h5ad(ws / "a.h5ad")
        params = dict(
            expression="a.h5ad",
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            cell_type_column="cell_type",
            target_cell_type="T_cell",
        )
    actual = run_bulk_de

    def candidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = actual(*args, **kwargs)
        rows = result["rows"]
        if mutation == "omit":
            rows.pop()
        elif mutation == "wrong_q":
            rows[0]["q_value"] = 1.0
        elif mutation == "substitute":
            rows[-1]["feature_id"] = "different"
        return result

    monkeypatch.setattr(workspace_ops, "run_bulk_de", candidate)
    ctl = DevHarnessMcpController(ws)
    try:
        ctl.ledger.create_session(session_id="s", title="census", workspace_mode="public_only")
        propose_aim(
            ctl.ledger,
            session_id="s",
            aim_id="a",
            kind=kernel,
            question="test",
            estimand="log2FC",
            claim_type={"causal": "perturbation_causal", "null": "null_finding"}.get(
                mutation, "differential_expression"
            ),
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
        if mutation in {"metadata", "lengths"}:
            path = ws / ("x.csv" if mutation == "metadata" else "lengths.csv")
            path.write_text(path.read_text().splitlines()[0] + "\n")
        report = ctl.ops.run_critic_review(
            session_id="s",
            aim_id="a",
            run_id=res.run_id,
            claim_type="null_finding" if mutation == "null" else "differential_expression",
            requested_tier="L2" if mutation == "null" else "L1",
        )
        census = report["table_census"]["primary"]
        if mutation in {"metadata", "lengths"}:
            assert census["integrity_hold"]
        else:
            assert census["expected"] == (100 if mutation == "pb" else 121)
            assert census["family_size"] == (100 if mutation == "pb" else 120)
        assert census["adjustment_verified"] == (mutation in {"none", "pb", "causal", "null"})
        if mutation == "causal":
            assert "critic_claim_or_design_disagrees_with_original_aim" in report["holds"]
            altered = ctl.ops.run_critic_review(
                session_id="s",
                aim_id="a",
                run_id=res.run_id,
                claim_type="perturbation_causal",
                design_kind="perturbation",
                requested_tier="L1",
            )
            assert altered["verdict"] == "VETO"
        if mutation == "null":
            assert census["null_supported"] is False
        assert report["verdict"] == ("PASS" if mutation in {"none", "pb"} else "VETO")
        assert report["clinical_release_allowed"] is False
        if mutation == "none":
            exercise_seal(ctl, res.run_id, report["review_id"])
        assert ctl.ledger.verify_chain()[0]
    finally:
        ctl.close()


def test_independent_scopes_and_source_freeze(tmp_path: Path) -> None:
    from devharness.custody.canonical import sha256_file

    ws = tmp_path / "cohorts"
    init_workspace_policy(ws, "public_only")
    ctl = DevHarnessMcpController(ws)
    try:
        ctl.ledger.create_session(session_id="s", title="scope", workspace_mode="public_only")

        def review(
            name: str,
            *,
            target: str = "arm",
            question: str = "same",
            estimand: str = "log2FC",
            levels: tuple[str, str] = ("ctrl", "stim"),
            fdr: float = 0.05,
        ) -> dict[str, Any]:
            raw = build_calibrated_bulk_cohort(seed=2026 + len(name))
            meta = raw["metadata"].rename(columns={"arm": target})
            meta["donor_id"] = name + meta.donor_id
            meta["sample_id"] = meta.donor_id
            meta[target] = [levels[0]] * 5 + [levels[1]] * 5
            y = f"{name}y.csv"
            x = f"{name}x.csv"
            pd.DataFrame(raw["counts"], columns=meta.sample_id, index=raw["genes"]).to_csv(
                ws / y, index_label="feature_id"
            )
            meta.to_csv(ws / x, index=False)
            propose_aim(
                ctl.ledger,
                session_id="s",
                aim_id=name,
                kind="bulk_de",
                question=question,
                estimand=estimand,
                claim_type="differential_expression",
                definition={},
            )
            params: dict[str, Any] = dict(
                expression=y,
                metadata=x,
                formula=f"~ {target} + batch",
                target_term=target,
                batch_columns=["batch"],
                fdr=fdr,
            )
            if name == "default":
                params.update(
                    BulkDEParams(formula=params["formula"], target_term=target).model_dump()
                )
            if name in {"explicit", "reverse"}:
                params.update(
                    numerator="stim" if name == "explicit" else "ctrl",
                    denominator="ctrl" if name == "explicit" else "stim",
                )
            res = ctl.executor.execute_tier1(
                ExecutionRequest(
                    session_id="s",
                    branch_id="s:main",
                    aim_id=name,
                    kernel_id="bulk_de",
                    execution_lane="tier1_curated",
                    purpose="exploratory",
                    parameters=params,
                )
            )
            assert res.status == "completed", res.error
            report = ctl.ops.run_critic_review(
                session_id="s",
                aim_id=name,
                run_id=res.run_id,
                claim_type="differential_expression",
                requested_tier="L1",
            )
            assert report["verdict"] == ("VETO" if name == "reverse" else "PASS")
            return dict(report["table_census"]["primary"])

        a, b = review("a"), review("bb")
        assert a["sources_sha256"] != b["sources_sha256"]
        assert a["comparison_sha256"] == b["comparison_sha256"]
        for mode in ("default", "explicit"):
            assert review(mode)["comparison_sha256"] == a["comparison_sha256"]
        assert review("reverse")["integrity_hold"]
        for bad in (
            review("other", target="sex"),
            review("level", levels=("alt", "stim")),
            review("q", question="changed"),
            review("est", estimand="other"),
            review("fdr", fdr=0.005),
        ):
            assert bad["comparison_sha256"] != a["comparison_sha256"]
        plan = dict(kernel_id="bulk_de", parameters=dict(expression="ay.csv", metadata="ax.csv"))
        assert not ctl.ops._peer_inputs_bound("s", plan, 100, {})
        registered: dict[str, tuple[int, str]] = {}
        for key in ("ay", "ax"):
            digest = sha256_file(ws / (key + ".csv"))
            ctl.ledger.register_artifact(
                artifact_id=key,
                session_id="s",
                relative_path=key + ".csv",
                sha256=digest,
                fmt="csv",
                measurement_class="metadata_only",
                count_1_verified=False,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            registered[key] = (ctl.ledger.verify_chain()[1], digest)
        last = registered["ax"][0]
        assert not ctl.ops._peer_inputs_bound("s", plan, last, registered)
        assert ctl.ops._peer_inputs_bound("s", plan, last + 1, registered)
        assert ctl.ledger.verify_chain()[0]
    finally:
        ctl.close()


def independent_seal(ctl: DevHarnessMcpController) -> None:
    cohort = build_calibrated_bulk_cohort(seed=2028)
    meta = cohort["metadata"]
    meta["donor_id"] = "other" + meta.donor_id
    meta["sample_id"] = meta.donor_id
    pd.DataFrame(cohort["counts"], columns=meta.sample_id, index=cohort["genes"]).to_csv(
        ctl.workspace / "other_y.csv", index_label="feature_id"
    )
    meta.to_csv(ctl.workspace / "other_x.csv", index=False)
    propose_aim(
        ctl.ledger,
        session_id="s",
        aim_id="b",
        kind="bulk_de",
        question="Independent",
        estimand="log2FC",
        claim_type="differential_expression",
        definition={},
    )
    result = ctl.executor.execute_tier1(
        ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            aim_id="b",
            kernel_id="bulk_de",
            execution_lane="tier1_curated",
            purpose="exploratory",
            parameters=dict(
                expression="other_y.csv",
                metadata="other_x.csv",
                formula="~ arm + batch",
                target_term="arm",
                batch_columns=["batch"],
            ),
        )
    )
    assert result.status == "completed"
    report = ctl.ops.run_critic_review(
        session_id="s",
        aim_id="b",
        run_id=result.run_id,
        claim_type="differential_expression",
        requested_tier="L1",
    )
    advance = ctl.ops.transition_aim_with_approvals
    advance(session_id="s", aim_id="b", target_state="E1")
    advance(session_id="s", aim_id="b", target_state="E2")
    advance(session_id="s", aim_id="b", target_state="E3", run_id=result.run_id)
    advance(
        session_id="s",
        aim_id="b",
        target_state="E6",
        run_id=result.run_id,
        review_id=report["review_id"],
        requested_tier="L1",
    )


def exercise_seal(ctl: DevHarnessMcpController, run_id: str, review_id: str) -> None:
    ctl.ops.transition_aim_with_approvals(session_id="s", aim_id="a", target_state="E1")
    ctl.ops.transition_aim_with_approvals(session_id="s", aim_id="a", target_state="E2")
    ctl.ops.transition_aim_with_approvals(
        session_id="s", aim_id="a", target_state="E3", run_id=run_id
    )
    with ctl.ledger.transaction() as conn:
        assert (
            conn.execute(
                "SELECT stale FROM critic_reviews WHERE review_id=?", (review_id,)
            ).fetchone()[0]
            == 0
        )

    ctl.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=run_id,
        claim_type="differential_expression",
        requested_tier="L3",
    )

    def seal() -> dict[str, Any]:
        return ctl.ops.transition_aim_with_approvals(
            session_id="s",
            aim_id="a",
            target_state="E6",
            run_id=run_id,
            review_id=review_id,
            requested_tier="L1",
        )

    with ctl.ledger.transaction() as conn:
        assert (
            conn.execute(
                "SELECT stale FROM critic_reviews WHERE review_id=?", (review_id,)
            ).fetchone()[0]
            == 0
        )
    (table,) = ctl.outputs_dir.glob("tbl_bulk_de_*.parquet")
    data = table.read_bytes()
    table.write_bytes(data + b"x")
    with pytest.raises((PermissionError, ValueError)):
        seal()
    table.write_bytes(data)
    path = ctl.workspace / "x.csv"
    original = path.read_bytes()
    path.write_text("sample_id,arm\n")
    with pytest.raises((PermissionError, ValueError)):
        seal()
    veto = ctl.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=run_id,
        claim_type="differential_expression",
        requested_tier="L1",
    )
    assert veto["verdict"] == "VETO"
    path.write_bytes(original)
    with pytest.raises(ValueError, match="non-stale"):
        transition_aim(
            ctl.ledger,
            session_id="s",
            aim_id="a",
            target_state="E6",
            run_id=run_id,
            review_id=review_id,
            requested_tier="L1",
        )
    with pytest.raises((PermissionError, ValueError)):
        seal()
    fresh = ctl.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=run_id,
        claim_type="differential_expression",
        requested_tier="L1",
    )
    review_id = fresh["review_id"]
    assert seal()["epistemic_state"] == "E6"
    independent_seal(ctl)
    assert evaluate_stopping(ctl.ledger, session_id="s")["ready_to_seal"]
    ctl.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=run_id,
        claim_type="differential_expression",
        requested_tier="L3",
    )
    assert evaluate_stopping(ctl.ledger, session_id="s")["ready_to_seal"]
    path.write_text("sample_id,arm\n")
    changed = ctl.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=run_id,
        claim_type="differential_expression",
        requested_tier="L1",
    )
    assert changed["verdict"] == "VETO"
    status = evaluate_stopping(ctl.ledger, session_id="s")
    assert not status["ready_to_seal"]
    aims = {a["aim_id"]: a for a in status["aims"]}
    assert aims["a"]["disposition"] == "invalidated"
    assert aims["a"]["claim_tier"] == "none"
    assert aims["b"]["epistemic_state"] == "E6" and aims["b"]["claim_tier"] == "L1"
    with ctl.ledger.transaction() as conn:
        assert not conn.execute(
            "SELECT stale FROM critic_reviews WHERE review_id=?", (changed["review_id"],)
        ).fetchone()[0]


@pytest.mark.parametrize("fault", ["complete", "one_failed", "unknown", "wide", "pb_failed"])
def test_null_sealing_requires_all_eligible_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scipy.stats import t

    from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet

    ws = tmp_path / "null"
    init_workspace_policy(ws, "public_only")
    cohort = build_calibrated_bulk_cohort()
    meta = cohort["metadata"]
    meta["sample_id"] = meta.donor_id
    frame = pd.DataFrame(cohort["counts"], columns=meta.sample_id, index=cohort["genes"])
    frame.loc["zero"] = 0
    frame.to_csv(ws / "y.csv", index_label="feature_id")
    meta.to_csv(ws / "x.csv", index=False)

    def candidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = run_bulk_de(*args, **kwargs)
        se = 0.23 if fault == "wide" else 0.1
        half = float(t.ppf(0.975, 7)) * se
        for row in result["rows"][:-1]:
            row.update(
                status="estimated",
                effect=0.0,
                p_value=1.0,
                q_value=1.0,
                se=se,
                lower=-half,
                upper=half,
            )
        if fault in ("one_failed", "unknown"):
            result["rows"][0].update(
                status="failed" if fault == "one_failed" else "unknown",
                effect=None,
                p_value=None,
                q_value=None,
                se=None,
                lower=None,
                upper=None,
            )
        return result

    def partial(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = run_scrna_pseudobulk_dreamlet(*args, **kwargs)
        kept: list[dict[str, Any]] = []
        for row in result["rows"]:
            if (
                len(kept) < 25
                and row["lower"] is not None
                and -0.5 <= row["lower"] <= row["upper"] <= 0.5
                and row["p_value"] > 0.05
            ):
                kept.append(row)
            else:
                row.update(
                    status="failed",
                    effect=None,
                    p_value=None,
                    q_value=None,
                    se=None,
                    lower=None,
                    upper=None,
                )
        assert len(kept) == 25
        suffix = 1.0
        for i, row in enumerate(sorted(kept, key=lambda r: r["p_value"], reverse=True)):
            suffix = min(suffix, row["p_value"] * (100 / (25 - i)))
            row["q_value"] = suffix
        return result

    kernel = "bulk_de"
    params: dict[str, Any] = dict(
        expression="y.csv",
        metadata="x.csv",
        formula="~ arm + batch",
        target_term="arm",
        batch_columns=["batch"],
    )
    if fault == "pb_failed":
        kernel = "scrna_pseudobulk_dreamlet"
        write_calibrated_scrna_cohort_h5ad(ws / "a.h5ad")
        params = dict(
            expression="a.h5ad",
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            cell_type_column="cell_type",
            target_cell_type="T_cell",
        )
        monkeypatch.setattr(workspace_ops, "run_scrna_pseudobulk_dreamlet", partial)
    else:
        monkeypatch.setattr(workspace_ops, "run_bulk_de", candidate)
    ctl = DevHarnessMcpController(ws)
    try:
        ctl.ledger.create_session(session_id="s", title="null", workspace_mode="public_only")
        propose_aim(
            ctl.ledger,
            session_id="s",
            aim_id="a",
            kind=kernel,
            question="equivalence",
            estimand="log2FC",
            claim_type="null_finding",
            definition={},
        )
        run = ctl.executor.execute_tier1(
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
        assert run.status == "completed"
        report = ctl.ops.run_critic_review(
            session_id="s",
            aim_id="a",
            run_id=run.run_id,
            claim_type="null_finding",
            requested_tier="L1",
        )
        counts = report["table_census"]["primary"]
        if fault == "pb_failed":
            assert counts["estimated"] == 25 and counts["failed"] == 75
            assert counts["family_size"] == 100 and counts["adjustment_verified"]
        else:
            assert counts["filtered"] == 1 and counts["family_size"] == 120
            assert counts["failed"] == int(fault == "one_failed")
        assert counts["null_supported"] == (fault == "complete")
        assert (report["verdict"] == "PASS") == (fault == "complete")
        ctl.ops.transition_aim_with_approvals(session_id="s", aim_id="a", target_state="E1")
        ctl.ops.transition_aim_with_approvals(session_id="s", aim_id="a", target_state="E2")
        ctl.ops.transition_aim_with_approvals(
            session_id="s", aim_id="a", target_state="E3", run_id=run.run_id
        )

        def seal() -> dict[str, Any]:
            return ctl.ops.transition_aim_with_approvals(
                session_id="s",
                aim_id="a",
                target_state="E6",
                run_id=run.run_id,
                review_id=report["review_id"],
                requested_tier="L1",
            )

        if fault == "complete":
            assert seal()["epistemic_state"] == "E6"
        else:
            with pytest.raises(ValueError):
                seal()
        assert ctl.ledger.verify_chain()[0]
    finally:
        ctl.close()
