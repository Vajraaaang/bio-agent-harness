"""Independent mutation controls for the seven required engineering evaluations."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from evals import graders, runner
from evals.bounds import EvalBounds, EvalCaseResult, SuiteScorecard
from scipy.stats import false_discovery_control

from devharness.custody.dag import ExecutionDAG


def _grade(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bulk: bool,
    change: Callable[[list[dict[str, Any]]], None],
) -> EvalCaseResult:
    """Change just one fixed fixture. Keep both other bulk seeds intact."""
    name = "run_bulk_de" if bulk else "run_scrna_pseudobulk_dreamlet"
    kernel = getattr(graders, name)
    calls = 0

    def candidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        result: dict[str, Any] = kernel(*args, **kwargs)
        calls += 1
        if calls == (2 if bulk else 1):
            change(result["rows"])
        return result

    with monkeypatch.context() as patch:
        patch.setattr(graders, name, candidate)
        if bulk:
            case = graders.grade_calibrated_bulk_cohort(EvalBounds())
        else:
            case = graders.grade_calibrated_scrna_cohort(tmp_path, EvalBounds())
    assert calls >= (2 if bulk else 1)
    return case


@pytest.mark.parametrize("bulk", [True, False])
@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("q", "full-family BH mismatch"),
        ("interval", "Inconsistent synthetic Wald evidence"),
        ("failed", "Non-null unavailable estimate"),
        ("omit", "Invalid DE disposition"),
        ("fabricated", "Invalid DE disposition"),
        ("filtered", "Invalid DE disposition"),
        ("nan", "Invalid finite JSON"),
        ("duplicate", "DE family mismatch"),
        ("missing", "DE family mismatch"),
        ("order", "DE family mismatch"),
        ("null_se", "Invalid DE number"),
    ],
)
def test_one_corrupted_nondiscovery(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bulk: bool, mutation: str, reason: str
) -> None:
    def mutate(rows: list[dict[str, Any]]) -> None:
        row = next(r for r in rows if 0.05 < r["q_value"] < 1 and r["p_value"] > 0.05)
        match mutation:
            case "q":
                row["q_value"] = 1.0
            case "interval":
                row.update(lower=100.0, upper=101.0)
            case "omit":
                del row["status"]
            case "nan":
                row["effect"] = float("nan")
            case "duplicate":
                row["feature_id"] = rows[0]["feature_id"]
            case "missing":
                rows.remove(row)
            case "order":
                rows[-2:] = rows[-2:][::-1]
            case "null_se":
                row["se"] = None
            case _:
                row["status"] = mutation

    case = _grade(monkeypatch, tmp_path, bulk, mutate)
    assert not case.passed and reason in case.detail, case


@pytest.mark.parametrize("bulk", [True, False])
@pytest.mark.parametrize("floor", ["estimated", "null"])
def test_each_coverage_floor_in_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bulk: bool, floor: str
) -> None:
    # Match the frozen fixture counts explicitly. At the null boundary keep one
    # extra signal so losing a null never crosses the total estimate floor too.
    signals, total_floor, null_floor = (15, 96, 84) if bulk else (12, 80, 70)
    for deficit in (0, 1):
        kept_signals = total_floor - null_floor + (1 if floor == "null" else -deficit)
        kept_nulls = null_floor - (deficit if floor == "null" else 0)

        def reduce_coverage(
            rows: list[dict[str, Any]], de: int = kept_signals, null: int = kept_nulls
        ) -> None:
            # Fixed positions only. Preserve the entire eligible BH denominator,
            # the original fitted values and all truth labels, even for failures.
            absent = rows[de:signals] + rows[signals + null :]
            for row in absent:
                row.update(
                    status="failed",
                    effect=None,
                    se=None,
                    lower=None,
                    upper=None,
                    p_value=None,
                    q_value=None,
                )
            probabilities = [1.0 if r["status"] == "failed" else r["p_value"] for r in rows]
            for row, q in zip(rows, false_discovery_control(probabilities), strict=True):
                if row["status"] == "estimated":
                    row["q_value"] = float(q)

        case = _grade(monkeypatch, tmp_path, bulk, reduce_coverage)
        assert case.passed is (deficit == 0), case
        assert f"est={kept_signals + kept_nulls}," in case.detail
        assert f"null_est={kept_nulls}," in case.detail
        assert "power=" in case.detail and "null_fpr=" in case.detail


def test_missing_status_and_dag_node_keep_complete_scorecard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from devharness.bio.kernels.bulk_de import run_bulk_de as bulk
    from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet as scrna

    def omit_status(result: dict[str, Any]) -> dict[str, Any]:
        del result["rows"][-1]["status"]
        return result

    monkeypatch.setattr(graders, "run_bulk_de", lambda *a, **kw: omit_status(bulk(*a, **kw)))
    monkeypatch.setattr(
        graders, "run_scrna_pseudobulk_dreamlet", lambda *a, **kw: omit_status(scrna(*a, **kw))
    )
    custody = graders._verify_mcp_workspace_custody

    def hide_head(ws: Path, **kwargs: Any) -> tuple[bool, int, bool, int, bool]:
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        assert dag.verify_root()[0]
        head = dag.nodes_dir / f"{dag.head()}.json"
        head.rename(head.with_suffix(".withheld"))
        return custody(ws, **kwargs)

    monkeypatch.setattr(graders, "_verify_mcp_workspace_custody", hide_head)
    score = runner.run_eval_suite(repo_root=tmp_path)
    assert not score.passed and (score.passed_cases, score.total_cases) == (4, 7)
    assert all("Invalid DE disposition" in c.detail for c in score.cases[4:6])
    assert score.cases[6].detail == "STDIO governance failed at FileNotFoundError"
    assert SuiteScorecard.model_validate_json(score.model_dump_json()) == score


def test_grader_errors_do_not_erase_other_cases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail(*args: Any) -> None:
        raise RuntimeError("untrusted path")

    for name in (
        "grade_pseudoreplication_trap",
        "grade_confounded_design_trap",
        "grade_transformed_count_trap",
        "grade_fabricated_stats_trap",
        "grade_calibrated_bulk_cohort",
        "grade_calibrated_scrna_cohort",
        "grade_mcp_stdio_governance_e2e",
    ):
        monkeypatch.setattr(runner, name, fail)
    score = runner.run_eval_suite(repo_root=tmp_path)
    assert not score.passed and (score.passed_cases, score.total_cases) == (0, 7)
    assert all(not c.passed and c.detail == "Grader failed at RuntimeError" for c in score.cases)
    assert "untrusted path" not in score.model_dump_json()
