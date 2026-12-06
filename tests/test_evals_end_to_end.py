"""Milestone 3 standalone evals suite tests & wheel isolation check."""

from __future__ import annotations

import zipfile
from pathlib import Path

from evals.runner import run_eval_suite

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_evals_suite_passes_all_traps_and_calibrated_de() -> None:
    scorecard = run_eval_suite()
    assert scorecard.passed is True
    assert scorecard.passed_cases == scorecard.total_cases
    assert scorecard.total_cases >= 6
    assert scorecard.clinical_release_allowed is False
    for case in scorecard.cases:
        assert case.passed is True, f"Eval case failed: {case}"

    seqc_dir = REPO_ROOT / "benchmarks" / "cache" / "public" / "seqc"
    if (seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz").exists():
        assert "real_bulk_seqc" in scorecard.real_cohorts_evaluated

    inputs_dir = REPO_ROOT / "results" / "public-inputs"
    if (inputs_dir / "e09_integrated.h5ad").exists() and (
        inputs_dir / "e10_integrated.h5ad"
    ).exists():
        assert "real_scrna_e09_e10" in scorecard.real_cohorts_evaluated


def test_evals_not_imported_in_src_and_studio_static_bundled() -> None:
    src_root = REPO_ROOT / "src" / "devharness"
    for py in src_root.rglob("*.py"):
        txt = py.read_text(encoding="utf-8")
        assert "import evals" not in txt and "from evals" not in txt

    static_index = src_root / "interfaces" / "studio_static" / "index.html"
    assert static_index.exists()

    for whl in sorted((REPO_ROOT / "dist").glob("devharness-*.whl")):
        with zipfile.ZipFile(whl) as zf:
            names = zf.namelist()
        assert not any(n.startswith("evals/") for n in names)
        assert any("studio_static/index.html" in n for n in names)
