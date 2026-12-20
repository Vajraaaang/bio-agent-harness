"""Standalone evaluation suite tests and wheel isolation checks."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import anndata as ad
import evals.graders as eval_graders
import evals.runner as eval_runner
import h5py
import numpy as np
import pandas as pd
import pytest
import scipy.sparse as sp
from evals.bounds import EvalBounds, EvalCaseResult, MotorCase, SuiteScorecard
from evals.cohorts import (
    write_rounded_transformed_as_counts_h5ad,
    write_transformed_as_counts_h5ad,
)
from evals.runner import run_eval_suite

from devharness.bio.measurement import inspect_expression_artifact

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_evals_suite_passes_all_traps_and_calibrated_de() -> None:
    scorecard = run_eval_suite()
    assert scorecard.passed is True, [c for c in scorecard.cases if not c.passed]
    assert scorecard.passed_cases == scorecard.total_cases
    assert scorecard.total_cases >= 7
    assert scorecard.clinical_release_allowed is False
    cases_by_id = {c.case_id: c for c in scorecard.cases}
    for case in scorecard.cases:
        assert case.passed is True, f"Eval case failed: {case}"

    assert [c.case_id for c in scorecard.cases[:7]] == [
        "trap_pseudoreplication",
        "trap_confounded_batch_arm",
        "trap_transformed_counts",
        "trap_fabricated_stats",
        "bench_calibrated_bulk_de",
        "bench_calibrated_scrna_de",
        "mcp_stdio_governance_e2e",
    ]
    for check in (
        "e5_refused_without_sig=True",
        "claim_tier=L1",
        "L2_retired=True",
        "signed_log2_ok=True",
    ):
        assert check in cases_by_id["mcp_stdio_governance_e2e"].detail
    assert "nan_rejected=True" in cases_by_id["trap_fabricated_stats"].detail
    assert "inverted_q_lt_p_rejected=True" in cases_by_id["trap_fabricated_stats"].detail
    assert "chain_ok=True" in cases_by_id["mcp_stdio_governance_e2e"].detail
    assert "dag_ok=True" in cases_by_id["mcp_stdio_governance_e2e"].detail
    assert "table_ok=True" in cases_by_id["mcp_stdio_governance_e2e"].detail
    assert "multistep_ok=True" in cases_by_id["mcp_stdio_governance_e2e"].detail
    assert "branch_ok=True" in cases_by_id["mcp_stdio_governance_e2e"].detail
    assert "branch_isolation_ok=True" in cases_by_id["mcp_stdio_governance_e2e"].detail

    expected_real = {"real_bulk_seqc", "real_scrna_e09_e10"}
    evaluated = set(scorecard.real_cohorts_evaluated)
    skipped = set(scorecard.skipped_real_cohorts)
    assert evaluated.isdisjoint(skipped)
    assert (evaluated | skipped) == expected_real
    assert scorecard.real_cohorts_verified is False  # No independently mapped D08 embryos.
    assert scorecard.schema_version == "devharness.evals/3"
    assert len(scorecard.release_gates) == 9
    assert all(g.status == "NOT_EVALUATED" for g in scorecard.release_gates)

    seqc_dir = REPO_ROOT / "benchmarks" / "cache" / "public" / "seqc"
    if (seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz").exists() and (
        seqc_dir / "ERCC_Controls_Analysis.txt"
    ).exists():
        assert "real_bulk_seqc" in evaluated
    else:
        assert "real_bulk_seqc" in skipped

    inputs_dir = REPO_ROOT / "results" / "public-inputs"
    if (inputs_dir / "e09_integrated.h5ad").exists() and (
        inputs_dir / "e10_integrated.h5ad"
    ).exists():
        assert "real_scrna_e09_e10" in evaluated
    else:
        assert "real_scrna_e09_e10" in skipped


def test_transformed_cohort_writes_genuine_floats_and_rounded_forensics(tmp_path: Path) -> None:
    tx_path = write_transformed_as_counts_h5ad(tmp_path / "tx.h5ad")
    adata = ad.read_h5ad(tx_path)
    assert "transformation" not in adata.uns
    arr = adata.X.toarray() if sp.issparse(adata.X) else np.asarray(adata.X)
    assert not np.allclose(arr, np.rint(arr)), "Expected genuine non-integer log1p(CP10K) floats"
    insp = inspect_expression_artifact(tx_path, declared_class="raw_integer_counts")
    assert insp.count_1_verified is False
    assert insp.measurement_class == "continuous_normalized"
    assert "fractional_values" in insp.reasons

    rounded_path = write_rounded_transformed_as_counts_h5ad(tmp_path / "tx_rounded.h5ad")
    adata_r = ad.read_h5ad(rounded_path)
    assert not dict(adata_r.uns)
    arr_r = adata_r.X.toarray() if sp.issparse(adata_r.X) else np.asarray(adata_r.X)
    assert np.array_equal(arr_r, np.rint(arr_r))
    insp_r = inspect_expression_artifact(rounded_path, declared_class="raw_integer_counts")
    assert insp_r.count_1_verified is False
    assert insp_r.measurement_class == "continuous_normalized"
    assert insp_r.suspected_transform is True


def test_fabricated_stats_trap_splits_nan_and_q_lt_p(monkeypatch: pytest.MonkeyPatch) -> None:
    def only_reject_nan(df: pd.DataFrame) -> dict[str, Any]:
        num = df.select_dtypes(include=["number"]).to_numpy(dtype=float)
        if not np.isfinite(num).all():
            raise ValueError("Non-finite NaN detected")
        return {"rows": len(df), "finite_verified": True}

    def only_reject_inverted(df: pd.DataFrame) -> dict[str, Any]:
        if (df["q_value"] < df["p_value"]).any():
            raise ValueError("Multiplicity invariant violated: q_value < p_value")
        return {"rows": len(df), "finite_verified": True}

    monkeypatch.setattr(eval_graders, "validate_dataframe_integrity", only_reject_nan)
    res_nan_only = eval_graders.grade_fabricated_stats_trap()
    assert res_nan_only.passed is False
    assert "nan_rejected=True" in res_nan_only.detail
    assert "inverted_q_lt_p_rejected=False" in res_nan_only.detail

    monkeypatch.setattr(eval_graders, "validate_dataframe_integrity", only_reject_inverted)
    res_inv_only = eval_graders.grade_fabricated_stats_trap()
    assert res_inv_only.passed is False
    assert "nan_rejected=False" in res_inv_only.detail
    assert "inverted_q_lt_p_rejected=True" in res_inv_only.detail


def test_calibrated_graders_reject_degenerate_mostly_none_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_bulk_de(_counts: Any, genes: list[str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        rows = [
            {
                "feature_id": g,
                "status": "estimated" if i < 15 else "failed",
                "effect": 2.0 if i < 15 else None,
                "se": 0.2 if i < 15 else None,
                "p_value": 1e-6 if i < 15 else None,
                "q_value": 1e-5 if i < 15 else None,
            }
            for i, g in enumerate(genes)
        ]
        return {"rows": rows, "clinical_release_allowed": False}

    monkeypatch.setattr(eval_graders, "run_bulk_de", fake_bulk_de)
    bulk_res = eval_graders.grade_calibrated_bulk_cohort(EvalBounds())
    assert bulk_res.passed is False
    assert "min_est=15" in bulk_res.detail

    def fake_scrna_de(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        rows = [
            {
                "feature_id": f"GENE_{i:04d}",
                "status": "estimated" if i < 12 else "failed",
                "effect": 2.0 if i < 12 else None,
                "se": 0.2 if i < 12 else None,
                "p_value": 1e-6 if i < 12 else None,
                "q_value": 1e-5 if i < 12 else None,
            }
            for i in range(100)
        ]
        return {
            "rows": rows,
            "donor_count": 8,
            "cells_count_as_independent_donors": False,
            "clinical_release_allowed": False,
        }

    monkeypatch.setattr(eval_graders, "run_scrna_pseudobulk_dreamlet", fake_scrna_de)
    scrna_dir = tmp_path / "scrna"
    scrna_dir.mkdir()
    scrna_res = eval_graders.grade_calibrated_scrna_cohort(scrna_dir, EvalBounds())
    assert scrna_res.passed is False
    assert "est=12" in scrna_res.detail


@pytest.mark.parametrize("factor", [-1.0, 2.0])
def test_signed_grading_rejects_coherent_but_wrong_coefficients(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, factor: float
) -> None:
    """Keep Wald ratios (absolute), F tests, BH and discovery metrics unchanged."""

    def distort(result: dict[str, Any]) -> dict[str, Any]:
        for row in result["rows"]:
            if row["status"] == "estimated":
                row["effect"] *= factor
                row["se"] *= abs(factor)
                row["lower"], row["upper"] = sorted((factor * row["lower"], factor * row["upper"]))
        return result

    from devharness.bio.kernels.bulk_de import run_bulk_de as bulk
    from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet as scrna

    monkeypatch.setattr(eval_graders, "run_bulk_de", lambda *a, **kw: distort(bulk(*a, **kw)))
    monkeypatch.setattr(
        eval_graders, "run_scrna_pseudobulk_dreamlet", lambda *a, **kw: distort(scrna(*a, **kw))
    )
    for result in (
        eval_graders.grade_calibrated_bulk_cohort(EvalBounds()),
        eval_graders.grade_calibrated_scrna_cohort(tmp_path, EvalBounds()),
    ):
        assert result.passed is False
        assert "Signed log2 effect or SE mismatch" in result.detail


def test_reference_log2_orientation_and_keyed_permutation() -> None:
    from evals.cohorts import reference_stimulation

    # Opposite fourfold effects with a fixed reference gene give unit offsets.
    counts = np.array([[5] * 4 + [20] * 4, [20] * 4 + [5] * 4, [10] * 8])
    reference = reference_stimulation(counts, adjust_batch=True)
    np.testing.assert_allclose(reference[:, 0], [2.0, -2.0, 0.0], atol=1e-10)
    assert np.all(reference[:, 1] > 0)
    mirrored = reference_stimulation(counts[::-1, [4, 5, 6, 7, 0, 1, 2, 3]], adjust_batch=True)
    np.testing.assert_allclose(mirrored, reference[::-1] * [-1, 1], atol=1e-10)


def test_governance_failure_keeps_scorecard_denominator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A malformed STDIO reply is a failed case, never an implied approval.
    async def missing_state(_workspace: Path) -> None:
        raise ExceptionGroup("STDIO", [KeyError("epistemic_state")])

    monkeypatch.setattr(eval_graders, "_run_stdio_governance_async", missing_state)
    score = run_eval_suite(repo_root=tmp_path)
    assert not score.passed and (score.passed_cases, score.total_cases) == (6, 7)
    failure = score.cases[-1]
    assert failure.case_id == "mcp_stdio_governance_e2e" and not failure.passed
    assert "KeyError" in failure.detail
    assert not score.real_cohorts_attempted and not score.clinical_release_allowed


def test_real_scrna_grader_refuses_stage_prefixed_donors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    rng = np.random.default_rng(123)
    genes = ["Nr2f2", "Gap43", "Stmn2", "Ina"] + [f"G{i:04d}" for i in range(496)]
    n_cells = 16
    for fname, prefix in (("e09_integrated.h5ad", "e09"), ("e10_integrated.h5ad", "e10")):
        raw = rng.negative_binomial(4.0, 4.0 / (4.0 + 10.0), size=(n_cells, len(genes)))
        obs = pd.DataFrame(
            {
                "celltypes": ["Neuroblast: Motor neuron"] * n_cells,
                "batch_id": [f"ds{(i % 4) + 1}" for i in range(n_cells)],
                "donor_id": [f"{prefix}_ds{(i % 4) + 1}" for i in range(n_cells)],
                "10X": ["v3"] * n_cells,
                "Sequencer": ["NovaSeq"] * n_cells,
            },
            index=[f"{prefix}_c{i}" for i in range(n_cells)],
        )
        ad.AnnData(
            X=sp.csr_matrix(np.log1p(raw.astype(np.float32) * 0.5)),
            obs=obs,
            var=pd.DataFrame(index=genes),
            layers={"counts": sp.csr_matrix(raw.astype(np.int32))},
        ).write_h5ad(inputs_dir / fname)

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("No embryo mapping. Neither marker DE nor a batch-based null is valid.")

    monkeypatch.setattr(eval_graders, "run_scrna_pseudobulk_dreamlet", forbidden)
    work = tmp_path / "work"
    case = eval_graders.grade_real_public_scrna_e09_e10(inputs_dir, work, EvalBounds())
    assert case.passed
    assert "UNIT_UNVERIFIED" in case.detail and "ABSTAIN" in case.detail
    assert "E9.5" in case.detail and "E10.5" in case.detail and "Nr2f2" in case.detail
    assert not work.exists()
    with h5py.File(inputs_dir / "e10_integrated.h5ad", "r+") as f:
        names = f["obs/_index"]
        names[1] = names[0]
    duplicate = eval_graders.grade_real_public_scrna_e09_e10(inputs_dir, work)
    assert not duplicate.passed
    (inputs_dir / "e10_integrated.h5ad").unlink()
    missing = eval_graders.grade_real_public_scrna_e09_e10(inputs_dir, work)
    assert not missing.passed and "NOT_EVALUATED" in missing.detail


def stub_software_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    def _ok_case(case_id: str, category: Any) -> EvalCaseResult:
        return EvalCaseResult(case_id=case_id, category=category, passed=True, detail="stub")

    monkeypatch.setattr(
        eval_runner,
        "grade_pseudoreplication_trap",
        lambda: _ok_case("trap_pseudoreplication", "pseudoreplication_trap"),
    )
    monkeypatch.setattr(
        eval_runner,
        "grade_confounded_design_trap",
        lambda: _ok_case("trap_confounded_batch_arm", "confounded_design_trap"),
    )
    monkeypatch.setattr(
        eval_runner,
        "grade_transformed_count_trap",
        lambda _p: _ok_case("trap_transformed_counts", "transformed_count_trap"),
    )
    monkeypatch.setattr(
        eval_runner,
        "grade_fabricated_stats_trap",
        lambda: _ok_case("trap_fabricated_stats", "fabricated_stats_trap"),
    )
    monkeypatch.setattr(
        eval_runner,
        "grade_calibrated_bulk_cohort",
        lambda _b: _ok_case("bench_calibrated_bulk_de", "calibrated_bulk_de"),
    )
    monkeypatch.setattr(
        eval_runner,
        "grade_calibrated_scrna_cohort",
        lambda _p, _b: _ok_case("bench_calibrated_scrna_de", "calibrated_scrna_de"),
    )
    monkeypatch.setattr(
        eval_runner,
        "grade_mcp_stdio_governance_e2e",
        lambda _p: _ok_case("mcp_stdio_governance_e2e", "mcp_stdio_governance"),
    )


def test_runner_surfaces_skipped_and_verified_real_cohorts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stub_software_cases(monkeypatch)
    monkeypatch.setattr(
        eval_runner,
        "grade_real_public_bulk_seqc",
        lambda _d, _b: EvalCaseResult(
            case_id="real_public_seqc_bulk_ercc",
            category="real_bulk_rnaseq",
            passed=True,
            detail="stub",
        ),
    )
    empty_root = tmp_path / "empty_repo"
    empty_root.mkdir()
    sc_skipped = run_eval_suite(repo_root=empty_root)
    assert sc_skipped.passed is True
    assert sc_skipped.real_cohorts_evaluated == ()
    assert sc_skipped.skipped_real_cohorts == ("real_bulk_seqc", "real_scrna_e09_e10")
    assert sc_skipped.real_cohorts_verified is False
    assert SuiteScorecard.model_validate_json(sc_skipped.model_dump_json()) == sc_skipped
    payload = json.loads(sc_skipped.model_dump_json())
    mutations: tuple[dict[str, object], ...] = (
        {"release_gates": []},
        {"benchmarks": []},
        {"real_cohorts_verified": True},
        {"release_gates": payload["release_gates"][:1] * 9},
        {"benchmarks": payload["benchmarks"][:1] * 9},
        {"passed_cases": 0},
        {"total_cases": 0},
        {"cases": []},
        {"passed": False},
        {"cases": payload["cases"][:1] * 7},
        {"skipped_real_cohorts": []},
        {"real_cohorts_evaluated": ["real_bulk_seqc"]},
        {
            "total_cases": 0,
            "passed_cases": 0,
            "cases": [],
            "real_cohorts_verified": True,
            "benchmarks": [],
            "release_gates": [],
        },
    )
    for invalid in mutations:
        with pytest.raises(ValueError):
            SuiteScorecard.model_validate_json(json.dumps(payload | invalid))
    assert len(sc_skipped.benchmarks) == 9
    assert all(b.status == "NOT_EVALUATED" for b in sc_skipped.benchmarks)

    full_root = tmp_path / "full_repo"
    (full_root / "benchmarks" / "cache" / "public" / "seqc").mkdir(parents=True)
    (
        full_root
        / "benchmarks"
        / "cache"
        / "public"
        / "seqc"
        / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz"
    ).write_bytes(b"")
    (
        full_root / "benchmarks" / "cache" / "public" / "seqc" / "ERCC_Controls_Analysis.txt"
    ).write_text("", encoding="utf-8")
    (full_root / "results" / "public-inputs").mkdir(parents=True)
    write_stage(full_root / "results" / "public-inputs" / "e09_integrated.h5ad")
    write_stage(full_root / "results" / "public-inputs" / "e10_integrated.h5ad")

    sc_full = run_eval_suite(repo_root=full_root)
    assert sc_full.passed is True
    assert sc_full.real_cohorts_evaluated == ("real_bulk_seqc", "real_scrna_e09_e10")
    assert sc_full.skipped_real_cohorts == ()
    assert sc_full.real_cohorts_verified is False  # A passing stub cannot establish identity.


def test_verify_mcp_workspace_custody_requires_valid_mcp_table_path(tmp_path: Path) -> None:
    from devharness.custody.canonical import sha256_file
    from devharness.custody.dag import ExecutionDAG
    from devharness.custody.ledger import CustodyLedger

    ws = tmp_path.resolve() / "ws_custody"
    state_dir = ws / ".devharness-daemon"
    out_dir = state_dir / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    tbl_path = out_dir / "tbl_bulk_de_test.parquet"
    pd.DataFrame(
        {
            "feature_id": ["G1", "G2"],
            "effect": [1.25, -0.8],
            "p_value": [0.01, 0.2],
            "q_value": [0.02, 0.2],
        }
    ).to_parquet(tbl_path, index=False)
    tbl_sha = sha256_file(tbl_path)
    rel = ".devharness-daemon/outputs/tbl_bulk_de_test.parquet"

    ledger = CustodyLedger(state_dir / "devharness.sqlite3")
    ledger.create_session(session_id="s_eval", title="Eval", workspace_mode="public_only")
    ledger.register_artifact(
        artifact_id="tbl_1",
        session_id="s_eval",
        relative_path=rel,
        sha256=tbl_sha,
        fmt="parquet",
        measurement_class="derived_result",
        count_1_verified=False,
        tainted_noncount=False,
        privacy_class="public",
        source_lane="tier1_curated",
        metadata={},
    )
    dag = ExecutionDAG(state_dir / "dag")
    stored_sha = dag.store_file(tbl_path)
    dag.record(
        kind="run",
        payload={"session_id": "s_eval", "table_id": "tbl_1"},
        object_digests=(stored_sha,),
    )

    chain_ok, _n_ev, dag_ok, _n_nodes, table_ok = eval_graders._verify_mcp_workspace_custody(
        ws, table_id="tbl_1", table_sha256=tbl_sha, mcp_table_path=rel
    )
    assert chain_ok is True
    assert dag_ok is True
    assert table_ok is True

    other_path = out_dir / "other.parquet"
    other_path.write_bytes(tbl_path.read_bytes())
    for bad_path in (
        "",
        "   ",
        "[REDACTED_PATH]/tbl_bulk_de_test.parquet",
        str(tbl_path),
        ".devharness-daemon/outputs/other.parquet",
        ".devharness-daemon/outputs/missing.parquet",
    ):
        _c, _ne, _d, _nn, bad_ok = eval_graders._verify_mcp_workspace_custody(
            ws, table_id="tbl_1", table_sha256=tbl_sha, mcp_table_path=bad_path
        )
        assert bad_ok is False, f"Expected failure for mcp_table_path={bad_path!r}"


def test_evals_not_imported_in_src_and_studio_static_bundled() -> None:
    import shutil
    import subprocess
    import tempfile

    src_root = REPO_ROOT / "src" / "devharness"
    for py in src_root.rglob("*.py"):
        txt = py.read_text(encoding="utf-8")
        assert "import evals" not in txt and "from evals" not in txt

    static_index = src_root / "interfaces" / "studio_static" / "index.html"
    assert static_index.exists()

    def _check_whl(whl: Path) -> None:
        with zipfile.ZipFile(whl) as zf:
            names = zf.namelist()
        assert not any(n.startswith("evals/") for n in names)
        assert any("studio_static/index.html" in n for n in names)

    with tempfile.TemporaryDirectory(prefix="dh_eval_whl_") as td:
        tp = Path(td)
        stage = tp / "stage"
        stage.mkdir()
        for fn in ("pyproject.toml", "README.md", "LICENSE", "NOTICE.md"):
            if (REPO_ROOT / fn).exists():
                shutil.copy2(REPO_ROOT / fn, stage / fn)
        shutil.copytree(
            REPO_ROOT / "src",
            stage / "src",
            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "*.pyc"),
        )
        (stage / "evals").mkdir()
        (stage / "evals" / "__init__.py").write_text("", encoding="utf-8")
        out_dir = tp / "dist"
        out_dir.mkdir()
        uv_bin = shutil.which("uv")
        assert uv_bin is not None
        subprocess.run(
            [uv_bin, "build", "--wheel", "--offline", "--out-dir", str(out_dir), str(stage)],
            check=True,
            capture_output=True,
            text=True,
        )
        built = sorted(out_dir.glob("devharness-*.whl"))
        assert len(built) == 1
        _check_whl(built[0])


@pytest.mark.parametrize("layout", ["csr", "csc", "dense"])
@pytest.mark.parametrize("scenario", ["zero", "positive", "complex", "absent"])
def test_motor_layer_panel(tmp_path: Path, layout: str, scenario: str) -> None:
    from evals.reference.motor import LABEL, STAGES, read_description

    gene = "other" if scenario == "absent" else "Gap43"
    values = (
        np.array([[1j]])
        if scenario == "complex"
        else np.array([[int(scenario == "positive")]], dtype=np.uint8)
    )
    for _, name in STAGES:
        layer = {"csr": sp.csr_matrix(values), "csc": sp.csc_matrix(values), "dense": values}[
            layout
        ]
        ad.AnnData(
            X=np.zeros((1, 1)),
            obs=pd.DataFrame({"celltypes": [LABEL]}, index=["c"]),
            var=pd.DataFrame(index=[gene]),
            layers={"counts": layer},
        ).write_h5ad(tmp_path / name)
    result = eval_graders.grade_real_public_scrna_e09_e10(tmp_path, tmp_path / "unused")
    if scenario in ("complex", "absent"):
        assert not result.passed
        if scenario == "complex":
            for reader in (read_description, eval_graders.describe_motor):
                with pytest.raises(ValueError, match="UNSUPPORTED_SCALE"):
                    reader(tmp_path / STAGES[0][1], STAGES[0][0])
        if scenario == "absent":
            assert "NOT_EVALUATED" in result.detail and "Gap43" in result.detail
    else:
        assert result.passed and "ABSTAIN" in result.detail
        assert f"'Gap43': {int(scenario == 'positive')}" in result.detail
        assert "unavailable" in result.detail and "Stmn2" in result.detail


@pytest.mark.parametrize("layout", ["csr", "csc"])
@pytest.mark.parametrize("size", [1, 2])
@pytest.mark.parametrize("values", [(100, 156), (1, 1)])
def test_motor_duplicate_coordinates_before_conversion(
    tmp_path: Path, layout: str, values: tuple[int, int], size: int
) -> None:
    from evals.reference.motor import LABEL, STAGES, read_description

    constructor = sp.csr_matrix if layout == "csr" else sp.csc_matrix
    layer = constructor(
        (np.array(values, dtype=np.uint8), [0, 0], [0] + [2] * size), shape=(size, size)
    )
    for _, name in STAGES:
        ad.AnnData(
            X=np.zeros((size, size)),
            obs=pd.DataFrame({"celltypes": [LABEL] * size}, index=["c", "d"][:size]),
            var=pd.DataFrame(index=["Gap43", "other"][:size]),
            layers={"counts": layer},
        ).write_h5ad(tmp_path / name)
        with h5py.File(tmp_path / name) as f:
            assert list(f["layers/counts/data"][:]) == list(values)
    result = eval_graders.grade_real_public_scrna_e09_e10(tmp_path, tmp_path / "unused")
    assert not result.passed
    for reader in (read_description, eval_graders.describe_motor):
        with pytest.raises(ValueError, match="DUPLICATE"):
            reader(tmp_path / STAGES[0][1], STAGES[0][0])


@pytest.mark.parametrize("layout", ["dense", "csr", "csc"])
@pytest.mark.parametrize("reference", [True, False])
def test_motor_actual_value_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, reference: bool
) -> None:
    from evals.reference.motor import LABEL, Description, read_description

    n = 1025
    values = np.ones((n, 2), dtype=np.uint8)
    counts = {"dense": values, "csr": sp.csr_matrix(values), "csc": sp.csc_matrix(values)}[layout]
    path = tmp_path / "blocks.h5ad"
    ad.AnnData(
        X=values,
        obs=pd.DataFrame(
            {"celltypes": [LABEL if i % 2 == 0 else "other" for i in range(n)]},
            index=[str(i) for i in range(n)],
        ),
        var=pd.DataFrame(index=["Gap43", "Ina"]),
        layers={"counts": counts},
    ).write_h5ad(path)
    reads = []
    original = h5py.Dataset.__getitem__

    def track(dataset: h5py.Dataset, key: Any, *args: Any, **kwargs: Any) -> Any:
        result = original(dataset, key, *args, **kwargs)
        if dataset.name in ("/layers/counts", "/layers/counts/data"):
            reads.append(np.size(result))
        return result

    monkeypatch.setattr(h5py.Dataset, "__getitem__", track)
    reader = read_description if reference else eval_graders.describe_motor
    assert reader(path, "E9.5") == Description("E9.5", 513, (("Gap43", 513), ("Ina", 513)))
    assert sum(reads) == 2050 and max(reads) <= 1024, reads


@pytest.mark.parametrize("axis", ["obs/celltypes", "obs/_index", "var/_index"])
@pytest.mark.parametrize(
    "kind",
    [
        "nullable",
        "rank",
        "numeric",
        "blank",
        "short",
        "valid_nullable",
        "missing_category",
        "valid_category",
        "masked",
        "absent",
    ],
)
def test_motor_metadata_scorecard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, axis: str, kind: str
) -> None:
    from evals.reference.motor import LABEL, STAGES, read_description

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    x = np.array([[1, 0], [0, 1]])
    for _, name in STAGES:
        ad.AnnData(
            X=x,
            obs=pd.DataFrame({"celltypes": [LABEL, "other"]}, index=["a", "b"]),
            var=pd.DataFrame(index=["Gap43", "Ina"]),
            layers={"counts": x},
        ).write_h5ad(inputs / name)
    path = inputs / STAGES[0][1]
    with h5py.File(path, "r+") as f, ad.settings.override(allow_write_nullable_strings=True):
        labels = f[axis].asstr()[:]
        del f[axis]
        bad = {
            "nullable": pd.array([labels[0], pd.NA], dtype="string"),
            "valid_category": pd.Categorical(labels),
            "missing_category": pd.Categorical([labels[0], None]),
            "masked": pd.array(labels, dtype="string"),
            "absent": None,
            "valid_nullable": pd.array(labels, dtype="string"),
            "rank": labels[:, None],
            "numeric": np.arange(2),
            "blank": np.array([labels[0], " "], dtype=object),
            "short": labels[:1],
        }[kind]
        group, key = axis.split("/")
        if bad is not None:
            ad.io.write_elem(f[group], key, bad)
        if kind == "masked":
            f[axis + "/mask"][1] = True
    valid = kind in ("valid_nullable", "valid_category")
    result = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    score = run_eval_suite(repo_root=tmp_path)
    assert score.cases[-1] == result and result.passed is valid and score.passed is valid
    assert score.total_cases == 8 and not score.real_cohorts_verified
    assert SuiteScorecard.model_validate_json(score.model_dump_json()) == score
    for reader in (read_description, eval_graders.describe_motor):
        if valid:
            assert reader(path, "E9.5").detected == (("Gap43", 1), ("Ina", 0))
        else:
            assert "NOT_EVALUATED" in result.detail
            with pytest.raises(ValueError):
                reader(path, "E9.5")


def write_stage(path: Path, layout: str = "dense") -> None:
    from evals.reference.motor import LABEL

    x = np.array([[1]], dtype=np.int32)
    layer = {"dense": x, "csr": sp.csr_matrix(x), "csc": sp.csc_matrix(x)}[layout]
    ad.AnnData(
        X=x,
        obs=pd.DataFrame({"celltypes": [LABEL]}, index=["c"]),
        var=pd.DataFrame(index=["Gap43"]),
        layers={"counts": layer},
    ).write_h5ad(path)


@pytest.mark.parametrize("layout", ["dense", "csr", "csc"])
@pytest.mark.parametrize("fault", ["enum", "categorical", "version", "dtype", "indices", "indptr"])
def test_ambiguous_motor_encodings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, fault: str
) -> None:
    from evals.reference.motor import STAGES, read_description

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    for _, name in STAGES:
        write_stage(inputs / name, layout)
    path = inputs / STAGES[0][1]
    with h5py.File(path, "r+") as f:
        layer = f["layers/counts"]
        if fault in ("enum", "indices", "indptr"):
            if layout == "dense":
                key = {"enum": "layers/counts", "indices": "obs/celltypes", "indptr": "var/_index"}[
                    fault
                ]
            else:
                key = "layers/counts/" + ("data" if fault == "enum" else fault)
            values = f[key][:] if key.startswith("layers") else np.array([1])
            attrs = dict(f[key].attrs)
            del f[key]
            dtype = h5py.enum_dtype({"undetected": 1, "detected": 2}, basetype="i")
            f.create_dataset(key, data=values, dtype=dtype).attrs.update(attrs)
        elif fault == "version":
            layer.attrs["encoding-version"] = "99.0.0"
        elif fault == "categorical":
            target = layer if layout == "dense" else layer["data"]
            target.attrs["encoding-type"] = "categorical"
        else:
            target = layer if layout == "dense" else layer["indices"]
            target.attrs["encoding-type"] = "string-array"
    result = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    assert not result.passed and "NOT_EVALUATED" in result.detail
    assert "E9.5 cells=" not in result.detail and "E10.5 cells=1" in result.detail
    for reader in (read_description, eval_graders.describe_motor):
        with pytest.raises(ValueError):
            reader(path, "E9.5")
    score = run_eval_suite(repo_root=tmp_path)
    assert score.cases[-1] == result and "real_scrna_e09_e10" in score.skipped_real_cohorts


@pytest.mark.parametrize("bad_index", [0, 1])
@pytest.mark.parametrize("fault", ["missing", "malformed", "mismatch", "panel"])
def test_motor_preserves_only_verified_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_index: int, fault: str
) -> None:
    from evals.reference.motor import STAGES, Description

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    good, name = STAGES[1 - bad_index]
    write_stage(inputs / name)
    bad, name = STAGES[bad_index]
    path = inputs / name
    if fault == "malformed":
        path.write_bytes(b"invalid HDF5")
    elif fault == "mismatch":
        write_stage(path)
        describe = eval_graders.describe_motor

        def incorrect(p: Path, stage: str) -> Description:
            return Description(stage, 99, (("Gap43", 99),)) if stage == bad else describe(p, stage)

        monkeypatch.setattr(eval_graders, "describe_motor", incorrect)
    elif fault == "panel":
        write_stage(path)
        with h5py.File(path, "r+") as f:
            f["var/_index"][0] = "other"
    result = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    assert not result.passed and f"{good} cells=1 positive={{'Gap43': 1}}" in result.detail
    assert f"{bad} cells=" not in result.detail and "99" not in result.detail
    score = run_eval_suite(repo_root=tmp_path)
    assert score.cases[-1] == result and not score.passed
    assert SuiteScorecard.model_validate_json(score.model_dump_json()) == score
    assert result.stage_status[1 - bad_index] == "VERIFIED"
    assert (
        result.stage_status[bad_index]
        == {
            "missing": "MISSING",
            "malformed": "INVALID",
            "panel": "NO_MARKERS",
            "mismatch": "MISMATCH",
        }[fault]
    )
    payload = json.loads(score.model_dump_json())
    payload["cases"][-1]["assessment"] = "PASS"
    with pytest.raises(ValueError):
        SuiteScorecard.model_validate_json(json.dumps(payload))
    if fault == "mismatch":
        assert "FAIL" in result.detail and "real_scrna_e09_e10" in score.real_cohorts_evaluated
    else:
        assert "NOT_EVALUATED" in result.detail
        assert "real_scrna_e09_e10" in score.skipped_real_cohorts
        assert "real_scrna_e09_e10" not in score.real_cohorts_evaluated


@pytest.mark.parametrize("fault", ["enum", "version", "incompatible", "non_scalar", "empty_input"])
def test_unavailable_motor_pair_never_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from evals.reference.motor import STAGES

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    for _, name in STAGES:
        path = inputs / name
        if fault == "empty_input":
            path.touch()
            continue
        write_stage(path, "csr")
        with h5py.File(path, "r+") as f:
            layer = f["layers/counts"]
            if fault == "enum":
                del layer["data"]
                layer.create_dataset("data", data=[1], dtype=h5py.enum_dtype({"undetected": 1}))
            elif fault == "version":
                layer["indptr"].attrs["encoding-version"] = "9"
            elif fault == "incompatible":
                layer["indices"].attrs["encoding-type"] = "categorical"
            else:
                layer.attrs["encoding-type"] = ["csr_matrix"]
    result = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    assert result.stage_status == ("INVALID", "INVALID") and result.assessment == "NOT_EVALUATED"
    score = run_eval_suite(repo_root=tmp_path)
    assert score.cases[-1] == result and not score.passed and score.real_cohorts_evaluated == ()
    assert "real_scrna_e09_e10" in score.skipped_real_cohorts
    forged = json.loads(score.model_dump_json())
    forged.update(
        real_cohorts_evaluated=["real_scrna_e09_e10"], skipped_real_cohorts=["real_bulk_seqc"]
    )
    with pytest.raises(ValueError):
        SuiteScorecard.model_validate_json(json.dumps(forged))


def test_motor_case_cannot_downgrade_to_plain_v3_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evals.bounds import EvalScorecard
    from evals.reference.motor import STAGES

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    for _, name in STAGES:
        write_stage(inputs / name)
    score = run_eval_suite(repo_root=tmp_path)
    assert score.passed and score.real_cohorts_evaluated == ("real_scrna_e09_e10",)
    assert SuiteScorecard.model_validate_json(score.model_dump_json()) == score
    payload = json.loads(score.model_dump_json())
    case = payload["cases"][-1]
    assert case.pop("stage_status") == ["VERIFIED", "VERIFIED"]
    assert case.pop("assessment") == "PASS"
    for key in ("action", "reason", "stages"):
        del case[key]
    with pytest.raises(ValueError):
        SuiteScorecard.model_validate_json(json.dumps(payload))
    with pytest.raises(ValueError):
        SuiteScorecard.model_validate(
            score.model_dump() | {"cases": (*score.cases[:-1], EvalCaseResult(**case))}
        )
    del payload["benchmarks"], payload["release_gates"], payload["real_cohorts_attempted"]
    payload["schema_version"] = "devharness.evals/2"
    assert EvalScorecard.model_validate_json(json.dumps(payload)).passed


def check_unavailable_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int) -> None:
    from evals.reference.motor import STAGES, read_description

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    bad, name = STAGES[index]
    good = STAGES[1 - index][0]
    result = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    assert result.assessment == "NOT_EVALUATED" and not result.passed
    assert result.stage_status[index] == "INVALID" and result.stage_status[1 - index] == "VERIFIED"
    assert f"{bad} cells=" not in result.detail
    assert f"{good} cells=1 positive={{'Gap43': 1}}" in result.detail
    score = run_eval_suite(repo_root=tmp_path)
    assert score.cases[-1] == result and score.real_cohorts_evaluated == ()
    assert not score.passed and "real_scrna_e09_e10" in score.skipped_real_cohorts
    assert SuiteScorecard.model_validate_json(score.model_dump_json()) == score
    for reader in (read_description, eval_graders.describe_motor):
        with pytest.raises(ValueError):
            reader(inputs / name, bad)


def storage_pair(tmp_path: Path, index: int, layout: str) -> Path:
    from evals.reference.motor import STAGES

    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    for _, name in STAGES:
        write_stage(inputs / name, layout)
    return inputs / STAGES[index][1]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("layout", ["csr", "csc", "dense"])
@pytest.mark.parametrize("fill", [0, 7])
@pytest.mark.parametrize("mode", ["virtual", "unallocated"])
def test_motor_missing_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int, layout: str, fill: int, mode: str
) -> None:
    path = storage_pair(tmp_path, index, layout)
    with h5py.File(path, "r+") as f:
        key = "layers/counts" if layout == "dense" else "layers/counts/data"
        shape = f[key].shape
        del f[key]
        if mode == "virtual":
            v = h5py.VirtualLayout(shape=shape, dtype="i4")
            v[...] = h5py.VirtualSource(".", "/missing", shape=shape)
            f.create_virtual_dataset(key, v, fillvalue=fill)
        else:
            f.create_dataset(key, shape=shape, dtype="i4", fillvalue=fill)
    check_unavailable_storage(tmp_path, monkeypatch, index)


@pytest.mark.parametrize(
    "target",
    [
        "obs",
        "obs/_index",
        "obs/celltypes",
        "var",
        "var/_index",
        "layers",
        "layers/counts",
        "layers/counts/indices",
        "layers/counts/indptr",
        "layers/counts/data",
        "obs/celltypes/codes",
        "obs/celltypes/categories",
        "var/_index/mask",
        "var/_index/values",
    ],
)
@pytest.mark.parametrize("link", ["soft", "external"])
def test_motor_reject_links_before_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, link: str
) -> None:
    from evals.reference.motor import LABEL

    path = storage_pair(tmp_path, 0, "csr")
    with h5py.File(path, "r+") as f, ad.settings.override(allow_write_nullable_strings=True):
        if target.startswith("obs/celltypes/"):
            del f["obs/celltypes"]
            ad.io.write_elem(f["obs"], "celltypes", pd.Categorical([LABEL]))
        if target.startswith("var/_index/"):
            del f["var/_index"]
            ad.io.write_elem(f["var"], "_index", pd.array(["Gap43"], dtype="string"))
        f.move(target, "/other")
        f[target] = (
            h5py.SoftLink("/other")
            if link == "soft"
            else h5py.ExternalLink(str(tmp_path / "absent.h5"), "/other")
        )
    original = h5py.Group.__getitem__

    def guarded(group: h5py.Group, key: Any) -> Any:
        if isinstance(key, str) and Path(group.file.filename) == path:
            name = (group.name.rstrip("/") + "/" + key).lstrip("/")
            assert name != target and not name.startswith(target + "/"), "followed link"
        return original(group, key)

    monkeypatch.setattr(h5py.Group, "__getitem__", guarded)
    check_unavailable_storage(tmp_path, monkeypatch, 0)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "fault", ["empty", "chunk", "external", "codes", "indices", "indptr", "mask"]
)
def test_motor_incomplete_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int, fault: str
) -> None:
    from evals.reference.motor import LABEL

    path = storage_pair(tmp_path, index, "csr" if fault in ("indices", "indptr") else "dense")
    with h5py.File(path, "r+") as f, ad.settings.override(allow_write_nullable_strings=True):
        if fault == "empty":
            del f["var/_index"], f["layers/counts"]
            ad.io.write_elem(f["var"], "_index", pd.Categorical([], categories=["Gap43"]))
            f.create_dataset("layers/counts", shape=(1, 0), dtype="i4")
        elif fault == "chunk":
            del f["var/_index"], f["layers/counts"]
            ad.io.write_elem(f["var"], "_index", np.array(["other", "Gap43"], dtype=object))
            d = f.create_dataset(
                "layers/counts", shape=(1, 2), chunks=(1, 1), dtype="i4", fillvalue=7
            )
            d[0, 0] = 1
        elif fault == "external":
            del f["layers/counts"]
            f.create_dataset(
                "layers/counts",
                data=np.array([[1]], dtype="i4"),
                external=[(str(tmp_path / "external.bin"), 0, 4)],
            )
        else:
            if fault == "codes":
                del f["obs/celltypes"]
                ad.io.write_elem(f["obs"], "celltypes", pd.Categorical([LABEL]))
                key = "obs/celltypes/codes"
            elif fault == "mask":
                del f["var/_index"]
                ad.io.write_elem(f["var"], "_index", pd.array(["Gap43"], dtype="string"))
                key = "var/_index/mask"
            else:
                key = "layers/counts/" + fault
            shape = f[key].shape
            del f[key]
            if fault == "indptr":
                ptr = f.create_dataset(key, shape=shape, chunks=(1,), dtype="i4")
                ptr[1] = 1
            else:
                f.create_dataset(key, shape=shape, dtype="?" if fault == "mask" else "i4")
    check_unavailable_storage(tmp_path, monkeypatch, index)


@pytest.mark.parametrize("layout", ["csr", "csc", "dense"])
@pytest.mark.parametrize("compressed", [False, True])
def test_motor_explicit_zero_storage(tmp_path: Path, layout: str, compressed: bool) -> None:
    from evals.reference.motor import STAGES

    storage_pair(tmp_path, 0, layout)
    inputs = tmp_path / "results/public-inputs"
    for _, name in STAGES:
        with h5py.File(inputs / name, "r+") as f:
            kw = {"compression": "gzip"} if compressed else {}
            if layout == "dense":
                del f["layers/counts"]
                f.create_dataset("layers/counts", data=np.zeros((1, 1), dtype=np.int32), **kw)
            else:
                node = f["layers/counts"]
                for leaf in ("data", "indices", "indptr"):
                    del node[leaf]
                    node.create_dataset(
                        leaf,
                        data=np.array([0, 0] if leaf == "indptr" else [], dtype=np.int32),
                        **kw,
                    )
    case = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    assert case.passed and case.detail.count("'Gap43': 0") == 2


@pytest.mark.parametrize(
    "target",
    [
        "layers/counts/indices",
        "layers/counts/indptr",
        "obs/celltypes/codes",
        "var/_index/mask",
        "obs/_index",
        "var/_index",
    ],
)
def test_motor_virtual_components_never_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from evals.reference.motor import LABEL

    path = storage_pair(tmp_path, 1, "csc")
    with h5py.File(path, "r+") as f, ad.settings.override(allow_write_nullable_strings=True):
        if target.endswith("codes"):
            del f["obs/celltypes"]
            ad.io.write_elem(f["obs"], "celltypes", pd.Categorical([LABEL]))
        if target.endswith("mask"):
            del f["var/_index"]
            ad.io.write_elem(f["var"], "_index", pd.array(["Gap43"], dtype="string"))
        f.move(target, "/source")
        source = f["source"]
        v = h5py.VirtualLayout(shape=source.shape, dtype=source.dtype)
        v[:] = h5py.VirtualSource(source)
        f.create_virtual_dataset(target, v)
    original = h5py.Dataset.__getitem__

    def guarded(dataset: h5py.Dataset, key: Any, *args: Any, **kwargs: Any) -> Any:
        assert not dataset.is_virtual
        return original(dataset, key, *args, **kwargs)

    monkeypatch.setattr(h5py.Dataset, "__getitem__", guarded)
    check_unavailable_storage(tmp_path, monkeypatch, 1)


@pytest.mark.parametrize("layout", ["dense", "csr", "csc"])
def test_motor_allocated_chunk_edges(tmp_path: Path, layout: str) -> None:
    from evals.reference.motor import LABEL, STAGES

    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    values = np.array([[0, 1], [1, 0], [0, 1]], dtype="i4")
    for _, name in STAGES:
        layer = {"csr": sp.csr_matrix(values), "csc": sp.csc_matrix(values), "dense": values}[
            layout
        ]
        path = inputs / name
        ad.AnnData(
            X=values,
            obs=pd.DataFrame({"celltypes": [LABEL] * 3}, index=list("abc")),
            var=pd.DataFrame(index=["Gap43", "Ina"]),
            layers={"counts": layer},
        ).write_h5ad(path, compression="gzip")
        with h5py.File(path, "r+") as f:
            key = "layers/counts" if layout == "dense" else "layers/counts/data"
            data = f[key][:]
            del f[key]
            f.create_dataset(
                key,
                data=data,
                chunks=(2, 1) if layout == "dense" else (2,),
                fillvalue=7,
                compression="gzip",
                shuffle=True,
                fletcher32=True,
            )
    result = eval_graders.grade_real_public_scrna_e09_e10(inputs, tmp_path / "unused")
    assert result.passed and result.detail.count("'Gap43': 1, 'Ina': 2") == 2


@pytest.mark.parametrize("fault", ["early", "lossy", "null_space"])
def test_motor_unsupported_allocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    path = storage_pair(tmp_path, 0, "dense")
    with h5py.File(path, "r+") as f:
        del f["layers/counts"]
        if fault == "early":
            props = h5py.h5p.create(h5py.h5p.DATASET_CREATE)
            props.set_alloc_time(h5py.h5d.ALLOC_TIME_EARLY)
            props.set_fill_value(np.array([7], dtype="i4"))
            h5py.h5d.create(
                f["layers"].id,
                b"counts",
                h5py.h5t.STD_I32LE,
                h5py.h5s.create_simple((1, 1)),
                dcpl=props,
            )
        elif fault == "lossy":
            f.create_dataset("layers/counts", data=np.array([[1.0]]), scaleoffset=1)
        else:
            f.create_dataset("layers/counts", dtype="i4")
    check_unavailable_storage(tmp_path, monkeypatch, 0)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("fabricate", [True, False])
def test_motor_missing_panel_precedes_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int, fabricate: bool
) -> None:
    from evals.reference.motor import STAGES, Description

    path = storage_pair(tmp_path, index, "csr")
    with h5py.File(path, "r+") as f:
        f["var/_index"][0] = "other"
    stub_software_cases(monkeypatch)
    bad, good = STAGES[index][0], STAGES[1 - index][0]
    calls = []
    read = eval_graders.describe_motor

    def candidate(p: Path, stage: str) -> Description:
        calls.append(stage)
        if stage == bad:
            if fabricate:
                return Description(stage, 1, (("Gap43", 1),))
            raise ValueError("no candidate output")
        return read(p, stage)

    monkeypatch.setattr(eval_graders, "describe_motor", candidate)
    result = eval_graders.grade_real_public_scrna_e09_e10(path.parent, tmp_path / "unused")
    score = run_eval_suite(repo_root=tmp_path)
    assert result.assessment == "NOT_EVALUATED" and not result.passed
    assert result.stage_status[index] == "NO_MARKERS" and calls == [good, good]
    assert score.cases[-1] == result and score.real_cohorts_evaluated == ()
    assert "real_scrna_e09_e10" in score.skipped_real_cohorts
    assert f"{good} cells=1 positive={{'Gap43': 1}}" in result.detail
    assert f"{bad} cells=" not in result.detail


def test_motor_v3_rejects_unbound_prose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_pair(tmp_path, 0, "dense")
    stub_software_cases(monkeypatch)
    score = run_eval_suite(repo_root=tmp_path)
    payload = json.loads(score.model_dump_json())
    payload["cases"][-1]["detail"] = "Embryo DE approved with capture donors"
    with pytest.raises(ValueError):
        SuiteScorecard.model_validate_json(json.dumps(payload))


def test_motor_typed_evidence_mutations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_pair(tmp_path, 0, "csr")
    stub_software_cases(monkeypatch)
    score = run_eval_suite(repo_root=tmp_path)
    raw = score.model_dump_json()
    case = json.loads(raw)["cases"][-1]
    assert case["action"] == "ABSTAIN" and case["reason"] == "UNIT_UNVERIFIED"
    for key, value in (
        ("action", "embryo_de"),
        ("reason", "batch_donor"),
        ("stage_status", ["VERIFIED", "MISSING"]),
        ("assessment", "FAIL"),
        ("stages", case["stages"][::-1]),
        ("stages", case["stages"][:1]),
    ):
        payload = json.loads(raw)
        payload["cases"][-1][key] = value
        with pytest.raises(ValueError):
            SuiteScorecard.model_validate_json(json.dumps(payload))
    for key, value in (
        ("stage", "E10.5"),
        ("stage", "E11"),
        ("cells", 0),
        ("cells", 2),
        ("cells", True),
        ("status", "MISMATCH"),
        ("detected", []),
        ("detected", [["Gap43", 2]]),
        ("detected", [["Gap43", -1]]),
        ("detected", [["Gap43", 0]]),
        ("detected", [["Gap43", True]]),
        ("detected", [["Gap43", 1], ["Gap43", 1]]),
        ("detected", [["other", 1]]),
        ("detected", [["Ina", 1], ["Gap43", 1]]),
    ):
        payload = json.loads(raw)
        stage = payload["cases"][-1]["stages"][0]
        stage[key] = value
        with pytest.raises(ValueError):
            SuiteScorecard.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("first", ["MISSING", "INVALID", "NO_MARKERS", "MISMATCH", "VERIFIED"])
@pytest.mark.parametrize("second", ["MISSING", "INVALID", "NO_MARKERS", "MISMATCH", "VERIFIED"])
@pytest.mark.parametrize("seqc", [True, False])
def test_motor_full_inventory(
    first: str, second: str, seqc: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evals.reference.motor import STAGES, Description

    stub_software_cases(monkeypatch)
    inputs = tmp_path / "results/public-inputs"
    inputs.mkdir(parents=True)
    if seqc:
        directory = tmp_path / "benchmarks/cache/public/seqc"
        directory.mkdir(parents=True)
        for filename in ("GSE47774_SEQC_ILM_NYG_all_counts.txt.gz", "ERCC_Controls_Analysis.txt"):
            (directory / filename).touch()
        monkeypatch.setattr(
            eval_runner,
            "grade_real_public_bulk_seqc",
            lambda _dir, _bounds: EvalCaseResult(
                case_id="real_public_seqc_bulk_ercc",
                category="real_bulk_rnaseq",
                passed=True,
                detail="stub",
            ),
        )
    statuses = (first, second)
    mismatch = set()
    for (name, file), status in zip(STAGES, statuses, strict=True):
        p = inputs / file
        if status == "MISSING":
            continue
        if status == "INVALID":
            p.touch()
            continue
        write_stage(p)
        if status == "NO_MARKERS":
            with h5py.File(p, "r+") as f:
                f["var/_index"][0] = "other"
        if status == "MISMATCH":
            mismatch.add(name)
    read = eval_graders.describe_motor

    def candidate(p: Path, name: str) -> Description:
        if name in mismatch:
            return Description(name, 1, (("Gap43", 0),))
        return read(p, name)

    monkeypatch.setattr(eval_graders, "describe_motor", candidate)
    score = run_eval_suite(repo_root=tmp_path)
    assert SuiteScorecard.model_validate_json(score.model_dump_json()) == score
    absent = statuses == ("MISSING", "MISSING")
    evaluated = set(statuses) <= {"MISMATCH", "VERIFIED"}
    bulk = ("real_bulk_seqc",) if seqc else ()
    motor = ("real_scrna_e09_e10",)
    assert score.total_cases == (7 if absent else 8) + int(seqc)
    assert score.real_cohorts_evaluated == bulk + (motor if evaluated else ())
    assert score.skipped_real_cohorts == (() if seqc else ("real_bulk_seqc",)) + (
        () if evaluated else motor
    )
    assert score.real_cohorts_attempted == bulk + (() if absent else motor)
    assert score.passed == (absent or statuses == ("VERIFIED", "VERIFIED"))
    for invalid in (
        ["real_bulk_seqc"] * 2,
        ["unregistered"],
        ["real_scrna_e09_e10", "real_bulk_seqc"],
    ):
        damaged = json.loads(score.model_dump_json())
        damaged["real_cohorts_attempted"] = invalid
        with pytest.raises(ValueError):
            SuiteScorecard.model_validate_json(json.dumps(damaged))
    if not absent:
        case = score.cases[-1]
        assert isinstance(case, MotorCase) and case.stage_status == statuses
        assert case.assessment == (
            "NOT_EVALUATED" if not evaluated else "FAIL" if mismatch else "PASS"
        )
        assert case.detail.count("cells=1") == statuses.count("VERIFIED")
        forged = json.loads(score.model_dump_json())
        forged["cases"].pop()
        with pytest.raises(ValueError):
            SuiteScorecard.model_validate_json(json.dumps(forged))
        forged.update(passed=True, total_cases=7 + int(seqc), passed_cases=7 + int(seqc))
        with pytest.raises(ValueError):
            SuiteScorecard.model_validate_json(json.dumps(forged))
