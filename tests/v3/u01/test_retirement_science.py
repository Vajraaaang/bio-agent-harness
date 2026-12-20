"""Disclosed R01 numerical and donor controls. No live calibration or authority."""

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anndata as ad
import numpy as np
import pandas as pd
import pytest

from devharness.bio.design import check_answerability
from devharness.bio.kernels.bulk_de import _fit_separated_gene_lrt, run_bulk_de
from devharness.bio.kernels.nb_irls import DenseDesign, fit_statsmodels_nb
from devharness.bio.kernels.scrna_pseudobulk import (
    run_pseudobulk_aggregate,
    run_scrna_pseudobulk_dreamlet,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.interfaces.workspace_ops import WorkspaceKernelService


def _service(path: Path) -> WorkspaceKernelService:
    return WorkspaceKernelService(
        workspace=path,
        ledger=CustodyLedger(path / "db.sqlite3", workspace_mode="public_only"),
        dag=ExecutionDAG(path / "dag"),
        outputs_dir=path / "outputs",
    )


def test_nominal_basis(tmp_path: Path) -> None:
    service = _service(tmp_path)
    arm = np.array([0, 0, 0, 1, 0, 1, 1, 1, 0, 0, 1, 1])
    age = np.array([3, 1, 4, 2, 1, 4, 3, 5, 3, 4, 1, 2])
    keys = [f"s{i:02}" for i in range(12)]
    signals = 10 + 5 * arm + 2 * age + np.repeat([0, 30, 2], 4)
    signals[:3] += [3, -1, -2]  # Orthogonal to the arm, age, batch and intercept.
    pd.DataFrame([signals, np.arange(12)], columns=keys, index=["g", "h"]).to_csv(
        tmp_path / "y.csv", index_label="gene_id"
    )

    def fit(labels: list[int], name: str, term: str) -> tuple[pd.DataFrame, dict[str, Any]]:
        meta = pd.DataFrame(dict(sample_id=keys, donor_id=keys, arm=arm, age=age))
        meta[name] = np.repeat(labels, 4)
        meta.iloc[::-1].to_csv(tmp_path / "meta.csv", index=False)
        result = service.handle_bulk_de(
            expression="y.csv",
            metadata="meta.csv",
            target_term="arm",
            formula=f"~ arm + {term} + age",
            batch_columns=[name],
            measurement_class="continuous_normalized",
        )
        return pd.read_parquet(service.resolve_table(result["table_id"])), result

    reference, _ = fit([0, 1, 2], "batch", "C(batch)")
    assert reference.iloc[0]["effect"] == pytest.approx(5.0, abs=1e-10)
    for labels in ([0, 1, 2], [2, 0, 1], [1, 2, 0]):
        rows, result = fit(labels, "batch", "batch")
        pd.testing.assert_frame_equal(rows, reference, atol=1e-10, rtol=0)
        actual = result["bulk_design_diagnostics"]["consumed_design"]
        assert actual["rank"] == 5 and actual["residual_df"] == 7
        # Reconstruct the matrix bytes independently of the formula builder.
        batch = np.repeat(labels, 4)
        expected = np.column_stack([np.ones(12), arm, batch == 1, batch == 2, age])
        columns = ["Intercept", "arm", "batch[T.1]", "batch[T.2]", "age"]
        header = json.dumps([columns, keys, keys, "donor_id", "arm"], separators=(",", ":"))
        digest = hashlib.sha256(header.encode() + expected.astype("<f8").tobytes())
        assert result["bulk_design_sha256"] == digest.hexdigest()
    custom, _ = fit([0, 1, 2], "facility", "C(facility)")
    pd.testing.assert_frame_equal(custom, reference, atol=1e-10, rtol=0)
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        fit([0, 1, 2], "facility", "facility")


@pytest.mark.parametrize("continuous", [True, False])
def test_arm_scale(tmp_path: Path, continuous: bool) -> None:
    service = _service(tmp_path)
    keys = [f"s{i}" for i in range(8)]
    values = np.array([[9, 10, 10, 11, 19, 20, 20, 21], [10] * 8])
    meta = pd.DataFrame(dict(sample_id=keys, donor_id=keys, arm=[0] * 4 + [2] * 4))
    meta.to_csv(tmp_path / "meta.csv", index=False)
    pd.DataFrame(values, columns=keys, index=["g", "ctrl"]).to_csv(
        tmp_path / "y.csv", index_label="gene_id"
    )
    scale = "continuous_normalized" if continuous else "raw_integer_counts"

    def fit(formula: str) -> pd.Series:
        result = service.handle_bulk_de(
            expression="y.csv",
            metadata="meta.csv",
            target_term="arm",
            formula=formula,
            measurement_class=scale,
            control_genes=["ctrl"],
        )
        return (
            pd.read_parquet(service.resolve_table(result["table_id"]))
            .set_index("feature_id")
            .loc["g"]
        )

    pos = fit('~ C(arm, Treatment(reference="0"))')
    neg = fit('~ C(arm, Treatment(reference="2"))')
    expected = 10 if continuous else 1
    assert pos.effect == pytest.approx(expected, abs=1e-10)
    assert neg.effect == pytest.approx(-expected, abs=1e-10)
    assert pos.se == pytest.approx(neg.se, abs=1e-10)
    assert pos.lower == pytest.approx(-neg.upper, abs=1e-10)
    assert pos.p_value == pytest.approx(neg.p_value, abs=1e-10)
    with pytest.raises(ValueError, match="unsupported_binary_target_scale"):
        fit("~ arm")
    with pytest.raises(ValueError, match="unsupported_binary_target_scale"):
        run_bulk_de(values, ["g", "ctrl"], meta, formula="~ arm", target_term="arm")


def _cells(path: Path) -> ad.AnnData:
    donor = np.repeat(np.arange(12), 12)
    obs = pd.DataFrame(
        {
            "donor_id": [f"d{i:02}" for i in donor],
            "sample_id": [f"lib{i // 6}" for i in range(len(donor))],
            "arm": np.where(donor % 2, "B", "A"),
            "batch": donor // 4,
            "age": np.repeat([3, 1, 4, 2, 1, 4, 3, 5, 3, 4, 1, 2], 12),
        },
        index=[f"cell{i}" for i in range(len(donor))],
    )
    matrix = np.random.default_rng(103).poisson(12, (len(obs), 10))
    cells = ad.AnnData(X=matrix, obs=obs)
    cells.write_h5ad(path)
    return cells


def _dream(path: Path, unit: str) -> dict[str, Any]:
    return run_scrna_pseudobulk_dreamlet(
        path,
        condition_column="arm",
        numerator="B",
        denominator="A",
        unit_column=unit,
        covariates=["age", "batch"],
    )


@pytest.mark.parametrize("label", ["sample_id", "aliquot", "specimen_id"])
def test_donor_identity(tmp_path: Path, label: str) -> None:
    path = tmp_path / "cells.h5ad"
    cells = _cells(path)
    cells.obs[label] = cells.obs["sample_id"]
    cells.write_h5ad(path)
    output = tmp_path / "summed.h5ad"

    def aggregate(unit: str) -> dict[str, Any]:
        return run_pseudobulk_aggregate(
            path,
            output_h5ad_path=output,
            unit_column=unit,
            condition_column="arm",
            covariates=["age", "batch"],
        )

    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        _dream(path, label)
    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        aggregate(label)
    assert not output.exists()
    assert aggregate("donor_id")["donor_count"] == 12
    np.testing.assert_array_equal(
        ad.read_h5ad(output).X.toarray(), cells.X.reshape(12, 12, 10).sum(axis=1)
    )
    assert _dream(path, "donor_id")["arm_donor_counts"] == {"B": 6, "A": 6}


@pytest.mark.parametrize("column", ["age", "batch"])
def test_covariates(tmp_path: Path, column: str) -> None:
    path = tmp_path / "cells.h5ad"
    cells = _cells(path)
    cells.obs.loc["cell0", column] = 7
    cells.write_h5ad(path)
    with pytest.raises(ValueError, match="spans multiple values"):
        _dream(path, "donor_id")
    cells = _cells(path)
    original = _dream(path, "donor_id")
    assert original["formula"] == "~ _arm + age + C(batch)"
    assert len(original["lodo_fits"]) == 12
    cells.obs["batch"] = (cells.obs["batch"] + 1) % 3
    cells[::-1].copy().write_h5ad(path)
    moved = _dream(path, "donor_id")
    for a, b in [
        (original["rows"], moved["rows"]),
        *[(rows, moved["lodo_fits"][donor]) for donor, rows in original["lodo_fits"].items()],
    ]:
        assert len(a) == 10 and all(row["status"] == "estimated" for row in a)
        pd.testing.assert_frame_equal(pd.DataFrame(a), pd.DataFrame(b), atol=1e-10, rtol=0)


def test_separation_solver() -> None:
    arm = np.repeat([0, 1], 4)
    y = arm * 20
    intercept = np.ones(8)

    def solve(x: np.ndarray, start: list[float]) -> tuple[float, float] | None:
        return _fit_separated_gene_lrt(
            y_row=y,
            alpha_slice=np.array([0.1]),
            design_mat=np.column_stack([x, arm]),
            red_design=DenseDesign(x),
            red_params=np.array(start),
            off_row=np.zeros(8),
            target_idx=x.shape[1],
            log2_inv=1 / np.log(2),
        )

    result = solve(intercept[:, None], [np.log(10)])
    assert result is not None
    effect, p = result
    # Score equations for a balanced design with one all-zero arm.
    penalty = 0.01 * effect * np.log(2)
    mu_low = penalty / (4 - 0.1 * penalty)
    mu_high = (80 - penalty) / (4 + 0.1 * penalty)
    assert effect == pytest.approx(np.log2(mu_high / mu_low), abs=1e-6)
    assert 0 < p < 0.01
    # Inject numerical faults only, leaving all authority paths real.
    with patch.object(np.linalg, "solve", side_effect=InterruptedError("interrupted solve")):
        with pytest.raises(InterruptedError, match="interrupted solve"):
            solve(intercept[:, None], [np.log(10)])
    with patch.object(np.linalg, "solve", return_value=np.array([np.inf, 0.0])):
        assert solve(intercept[:, None], [np.log(10)]) is None
    assert solve(np.column_stack([intercept, intercept]), [np.log(10), 0]) is None
    # An unpenalized empty stratum has no finite intercept, even after 25 steps.
    assert solve(np.column_stack([intercept, np.arange(8) < 2]), [np.log(10), 0]) is None


def test_failure_census() -> None:
    meta = pd.DataFrame({"arm": [0] * 4 + [1] * 4, "z": [0, 0] + [1] * 6})
    counts = np.array(
        [
            [20, 20, 0, 0, 20, 20, 20, 20],
            [0] * 4 + [20] * 4,
            [20] * 4 + [40] * 4,
            [20] * 8,
            [0] * 8,
        ]
    )
    names = ["ordinary", "exhausted", "ok", "ctrl", "zero"]
    result = run_bulk_de(
        counts, names, meta, formula="~ arm + z", target_term="arm", control_genes=["ctrl"]
    )
    rows = result["rows"]
    assert [r["feature_id"] for r in rows] == names
    assert [r["status"] for r in rows] == ["failed", "failed", "estimated", "estimated", "filtered"]
    for row in rows[:2]:
        assert all(row[k] is None for k in ("effect", "se", "lower", "upper", "p_value", "q_value"))
    assert rows[2]["effect"] == pytest.approx(1, abs=1e-10)
    assert rows[2]["se"] > 0
    assert rows[2]["q_value"] == pytest.approx(4 * rows[2]["p_value"], abs=1e-10)


def test_all_failed_service_table(tmp_path: Path) -> None:
    service = _service(tmp_path)
    keys = [f"s{i}" for i in range(8)]
    metadata = pd.DataFrame(
        {
            "sample_id": keys,
            "donor_id": keys,
            "arm": [0] * 4 + [1] * 4,
            "z": [0, 0] + [1] * 6,
        }
    )
    metadata.to_csv(tmp_path / "meta.csv", index=False)
    # Positive counts in every library, with different non-estimable strata per gene.
    y = pd.DataFrame(
        [[20, 20, 0, 0, 20, 20, 20, 20], [0, 0, 20, 20, 0, 0, 0, 0]],
        columns=keys,
        index=["ordinary", "separated"],
    )
    y.iloc[::-1, ::-1].to_csv(tmp_path / "y.csv", index_label="gene_id")
    result = service.handle_bulk_de(
        expression="y.csv",
        metadata="meta.csv",
        target_term="arm",
        formula="~ arm + z",
    )
    table = pd.read_parquet(service.resolve_table(result["table_id"])).set_index("feature_id")
    assert table["status"].to_dict() == {"ordinary": "failed", "separated": "failed"}
    assert table[["effect", "se", "lower", "upper", "p_value", "q_value"]].isna().all().all()
    assert table["failure_reason"].to_dict() == {
        "ordinary": "wald_estimate_unavailable",
        "separated": "separation_lrt_unavailable",
    }
    assert result["clinical_release_allowed"] is False


def test_signed_separation() -> None:
    meta = pd.DataFrame({"arm": [0] * 4 + [1] * 4})
    counts = np.array([[0] * 4 + [20] * 4, [20] * 4 + [0] * 4, [10] * 8])
    names = ["up", "down", "ctrl"]
    rows = run_bulk_de(
        counts, names, meta, formula="~ arm", target_term="arm", control_genes=["ctrl"]
    )["rows"]
    up, down, control = rows
    assert up["status"] == down["status"] == control["status"] == "estimated"
    assert up["effect"] > 5 and up["effect"] == pytest.approx(-down["effect"], abs=1e-10)
    assert up["se"] is None and down["se"] is None and control["se"] > 0
    assert 0 < up["p_value"] < 0.01
    assert up["p_value"] == pytest.approx(down["p_value"], abs=1e-10)


def test_lodo_census(tmp_path: Path) -> None:
    path = tmp_path / "cells.h5ad"
    cells = _cells(path)
    cells.X = np.random.default_rng(103).negative_binomial(4, 0.25, cells.shape)
    cells.X[:, -1] = 0
    cells.write_h5ad(path)
    fits = _dream(path, "donor_id")
    assert len(fits["lodo_fits"]) == 12
    for rows in [fits["rows"], *fits["lodo_fits"].values()]:
        assert [row["feature_id"] for row in rows] == list(cells.var_names)
        assert rows[-1]["status"] == "filtered" and rows[-1]["effect"] is None
        assert all(row["status"] == "estimated" for row in rows[:-1])


def _arm_matrix() -> tuple[np.ndarray, pd.DataFrame]:
    meta = pd.DataFrame({"donor_id": list("abcdefgh"), "arm": [0] * 4 + [1] * 4})
    return np.array([[19, 20, 21, 20, 9, 10, 11, 10], [20] * 8]), meta


@pytest.mark.parametrize(
    "formula",
    [
        "~ 0 + arm",
        "~ arm - 1",
        "~ 0 + arm + age",
        "~ 0 + C(arm)",
        "~ arm * age",
        "~ age + arm + age:arm",
        "~ C(arm) * age",
    ],
)
def test_unsupported_arm_difference(formula: str) -> None:
    counts, meta = _arm_matrix()
    meta["age"] = [1, 2, 3, 4] * 2
    audit = check_answerability(meta, formula=formula, target_column="arm", bulk_fit=True)
    assert not audit["answerable"] and "bulk_design_sha256" not in audit
    assert "unsupported_arm_contrast" in audit["refusal_codes"]
    for continuous in (True, False):
        with pytest.raises(ValueError, match="unsupported_arm_contrast"):
            run_bulk_de(
                counts,
                ["g", "ctrl"],
                meta,
                formula=formula,
                target_term="arm",
                measurement_class="continuous_normalized" if continuous else "raw_integer_counts",
                control_genes=["ctrl"],
            )


@pytest.mark.parametrize("continuous", [True, False])
@pytest.mark.parametrize("paired", [True, False])
def test_arm_difference_bases(continuous: bool, paired: bool) -> None:
    counts, meta = _arm_matrix()
    if not paired:
        plain = run_bulk_de(
            counts,
            ["g", "ctrl"],
            meta,
            formula="~ arm",
            target_term="arm",
            measurement_class="continuous_normalized" if continuous else "raw_integer_counts",
            control_genes=["ctrl"],
        )["rows"][0]
        assert plain["effect"] == pytest.approx(-10 if continuous else -1, abs=1e-10)
    if paired:
        meta["donor_id"] = list("abcd") * 2
        block = "C(donor_id)"
    else:
        meta["group"] = list("aabb") * 2
        block = "C(group)"
    original: list[float] = []
    for formula in (
        f"~ {block} + arm",
        f"~ 0 + {block} + arm",
        f"~ arm + {block} - 1",
        f"~ 0 + {block} + C(arm)",
    ):
        audit = check_answerability(meta, formula=formula, target_column="arm", bulk_fit=True)
        assert audit["answerable"]
        original_row = run_bulk_de(
            counts,
            ["g", "ctrl"],
            meta,
            formula=formula,
            target_term="arm",
            measurement_class="continuous_normalized" if continuous else "raw_integer_counts",
            control_genes=["ctrl"],
            audited_design_sha256=audit["bulk_design_sha256"],
        )["rows"][0]
        if paired and continuous:
            assert original_row["status"] == "failed" and original_row["effect"] is None
        else:
            original.append(original_row["effect"])
        proportional = counts.copy()
        proportional[0, :4] = [18, 20, 22, 20]
        row = run_bulk_de(
            proportional,
            ["g", "ctrl"],
            meta,
            formula=formula,
            target_term="arm",
            measurement_class="continuous_normalized" if continuous else "raw_integer_counts",
            control_genes=["ctrl"],
            audited_design_sha256=audit["bulk_design_sha256"],
        )["rows"][0]
        assert row["status"] == "estimated"
        assert row["effect"] == pytest.approx(-10 if continuous else -1, abs=1e-10)

    if not (paired and continuous):
        np.testing.assert_allclose(original, original[0], atol=1e-10, rtol=0)


def test_nuisance_interaction_and_named_mean() -> None:
    counts, meta = _arm_matrix()
    meta["x"] = [0, 0, 1, 1] * 2
    meta["z"] = [0, 1, 0, 1] * 2
    audit = check_answerability(meta, formula="~ arm + x*z", target_column="arm", bulk_fit=True)
    assert audit["answerable"]

    def fit(values: np.ndarray) -> dict[str, Any]:
        result: dict[str, Any] = run_bulk_de(
            values,
            ["g", "ctrl"],
            meta,
            formula="~ arm + x*z",
            target_term="arm",
            measurement_class="continuous_normalized",
            audited_design_sha256=audit["bulk_design_sha256"],
        )["rows"][0]
        return result

    exact = fit(counts)
    assert exact["status"] == "failed" and exact["effect"] is None
    noisy = counts.copy()
    noisy[0] += [1, -1, 0, 0, -1, 1, 0, 0]
    row = fit(noisy)
    assert row["effect"] == pytest.approx(-10, abs=1e-10)
    assert row["se"] > 0
    meta["arm"] = list("aaaabbbb")
    named = run_bulk_de(
        counts,
        ["g", "ctrl"],
        meta,
        formula="~ 0 + arm",
        target_term="arm[b]",
        measurement_class="continuous_normalized",
    )
    assert named["estimand"] == "explicit_level_mean"
    assert named["rows"][0]["effect"] == pytest.approx(10, abs=1e-10)
    with pytest.raises(ValueError, match="unsupported_arm_contrast"):
        run_bulk_de(counts, ["g", "ctrl"], meta, formula="~ 0 + arm", target_term="arm[b]")


@pytest.mark.parametrize(
    "formula",
    [
        "~ arm + batch",
        '~ C(batch, Treatment(reference="1")) + arm',
        "~ 0 + batch + arm",
        "~ arm + x + z",
    ],
)
def test_finite_nb_maximum(formula: str) -> None:
    _, meta = _arm_matrix()
    batch = np.array([0, 0, 1, 1] * 2)
    if "batch" in formula:
        meta["batch"] = batch
    else:
        meta["x"] = [1, 2] * 4
        meta["z"] = meta["x"] + batch
    counts = np.array(
        [
            [19, 21, 0, 0, 9, 11, 0, 0],
            [0, 0, 19, 21, 0, 0, 9, 11],
            [0, 0, 0, 0, 9, 11, 0, 0],
            [19, 21, 0, 0, 0, 0, 9, 11],
            [0] * 4 + [20] * 4,
            [20] * 4 + [10] * 4,
            [20] * 8,
        ]
    )
    names = ["empty1", "empty0", "double", "diagonal", "arm_only", "ok", "ctrl"]
    rows = run_bulk_de(
        counts, names, meta, formula=formula, target_term="arm", control_genes=["ctrl"]
    )["rows"]
    assert [r["feature_id"] for r in rows] == names
    for row in rows[:3]:
        assert row["status"] == "failed" and row["failure_reason"]
        assert all(row[k] is None for k in ("effect", "se", "lower", "upper", "p_value", "q_value"))
    assert all(r["status"] == "estimated" for r in rows[3:])
    assert rows[3]["se"] > 0
    assert rows[4]["se"] is None and rows[4]["effect"] > 5
    assert rows[5]["effect"] == pytest.approx(-1, abs=1e-10)
    assert rows[4]["q_value"] == pytest.approx(7 * rows[4]["p_value"], rel=1e-9, abs=0)


@pytest.mark.parametrize("alias", [True, False])
def test_known_pseudobulk_batch(tmp_path: Path, alias: bool) -> None:
    source = tmp_path / "cells.h5ad"
    cells = _cells(source)
    if alias:
        cells.obs["batch"] = cells.obs["arm"]
    cells.write_h5ad(source)

    def fit(covs: list[str]) -> dict[str, Any]:
        return run_scrna_pseudobulk_dreamlet(
            source,
            condition_column="arm",
            numerator="B",
            denominator="A",
            covariates=covs,
        )

    output = tmp_path / "sums.h5ad"
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        fit([])
    if alias:
        with pytest.raises(ValueError, match="rank_deficient_design"):
            fit(["batch"])
    else:
        adjusted = fit(["batch"])
        assert adjusted["formula"] == "~ _arm + C(batch)"
        assert len(adjusted["rows"]) == 10 and len(adjusted["lodo_fits"]) == 12
    run_pseudobulk_aggregate(source, output_h5ad_path=output, condition_column="arm")
    summed = ad.read_h5ad(output)
    np.testing.assert_array_equal(summed.X.toarray(), cells.X.reshape(12, 12, 10).sum(axis=1))
    assert summed.obs["batch"].tolist() == cells.obs["batch"].tolist()[::12]
    cells.obs["batch"] = 0
    cells.write_h5ad(source)
    assert fit([])["formula"] == "~ _arm"


@pytest.mark.parametrize("missing", ["arm", "batch", "cell_type", "column"])
def test_pseudobulk_missing_labels(tmp_path: Path, missing: str) -> None:
    path = tmp_path / "cells.h5ad"
    cells = _cells(path)
    cells.obs["cell_type"] = ["C", "D"] * 72
    cells.write_h5ad(path)

    def fit() -> dict[str, Any]:
        return run_scrna_pseudobulk_dreamlet(
            path,
            condition_column="arm",
            numerator="B",
            denominator="A",
            covariates=["batch"],
            cell_type_column=None if missing == "column" else "cell_type",
            target_cell_type="C",
            compute_lodo=False,
        )

    if missing != "column":
        assert fit()["donor_count"] == 12
        cells.obs[missing] = cells.obs[missing].astype(str).astype("category")
        cells.obs.loc[cells.obs.index[:12], missing] = None
        cells.write_h5ad(path)
    with pytest.raises(ValueError, match="missing|DESIGN_MISMATCH"):
        fit()


@pytest.mark.parametrize("all_failed", [True, False])
def test_dispersion_failure(all_failed: bool) -> None:
    counts, meta = _arm_matrix()
    counts = np.vstack([counts, [0] * 4 + [1, 1, 39, 39]])
    calls = 0

    def fit(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1 and all_failed:
            kwargs["maxiter"] = 0
        batch = fit_statsmodels_nb(*args, **kwargs)
        if calls == 1 and not all_failed:
            batch.params[0, 0] = np.nan
        return batch

    with patch("devharness.bio.kernels.bulk_de.fit_statsmodels_nb", side_effect=fit):
        rows = run_bulk_de(
            counts,
            ["g", "ctrl", "sep"],
            meta,
            formula="~ arm",
            target_term="arm",
            control_genes=["ctrl"],
        )["rows"]
    for row in rows if all_failed else rows[:1]:
        assert row["status"] == "failed" and row["failure_reason"] == "dispersion_unavailable"
        assert all(row[k] is None for k in ("effect", "se", "lower", "upper", "p_value", "q_value"))
    if not all_failed:
        reference = run_bulk_de(
            counts[1:],
            ["ctrl", "sep"],
            meta,
            formula="~ arm",
            target_term="arm",
            control_genes=["ctrl"],
        )["rows"]
        assert rows[1]["se"] == pytest.approx(reference[0]["se"], abs=1e-10)
        assert rows[2]["effect"] == pytest.approx(reference[1]["effect"], abs=1e-10)
        assert rows[1]["se"] > 0 and rows[2]["effect"] > 5
        assert rows[2]["q_value"] == pytest.approx(3 * rows[2]["p_value"], rel=1e-9, abs=0)


@pytest.mark.parametrize("subset", [None, "C"])
def test_observed_subset_sums(tmp_path: Path, subset: str | None) -> None:
    path, saved = tmp_path / "cells.h5ad", tmp_path / "aggregate.h5ad"
    cells = _cells(path)
    cells.obs["cell_type"] = ["C", "D"] * 72
    cells.write_h5ad(path)
    run_pseudobulk_aggregate(
        path,
        output_h5ad_path=saved,
        condition_column="arm",
        cell_type_column="cell_type",
        target_cell_type=subset,
    )
    observed = ad.read_h5ad(saved)
    expected = cells.X.reshape(12, 12, 10)[:, :: 2 if subset else 1]
    assert observed.obs["cell_count"].tolist() == [expected.shape[1]] * 12
    np.testing.assert_array_equal(observed.X.toarray(), expected.sum(axis=1))


def test_flagged_pydeseq2_dispersion() -> None:
    from pydeseq2.dds import DeseqDataSet

    fit_map = DeseqDataSet.fit_MAP_dispersions

    def unavailable(dataset: Any) -> None:
        fit_map(dataset)
        dataset.var.loc["g0", "dispersions"] = np.nan

    _, meta = _arm_matrix()
    counts = np.random.default_rng(123).negative_binomial(12.0, 12.0 / 132.0, size=(60, 8))
    genes = [f"y{i}" for i in range(60)]
    with patch.object(DeseqDataSet, "fit_MAP_dispersions", unavailable):
        rows = run_bulk_de(
            counts,
            genes,
            meta,
            formula="~ arm",
            target_term="arm",
            use_pydeseq2=True,
        )["rows"]
    assert [row["feature_id"] for row in rows] == genes
    assert rows[0]["status"] == "failed" and rows[0]["failure_reason"] == "dispersion_unavailable"
    assert all(rows[0][k] is None for k in ("effect", "se", "lower", "upper", "p_value", "q_value"))
    assert all(row["status"] == "estimated" for row in rows[1:])


@pytest.mark.parametrize("scale", [1.0, 1e-180, 1e180])
@pytest.mark.parametrize("reverse", [False, True])
def test_gaussian_residual_resolution(scale: float, reverse: bool) -> None:
    meta = pd.DataFrame({"donor_id": list("abcdefghijkl"), "arm": [0] * 6 + [1] * 6})
    formula = '~ C(arm, Treatment(reference="1"))' if reverse else "~ arm"
    audit = check_answerability(meta, formula=formula, target_column="arm", bulk_fit=True)
    assert audit["answerable"]
    step = np.array([20] * 6 + [10] * 6)
    noisy = step + [-1, 1, 0, 0, 0, 0] * 2
    values = scale * np.array([[20] * 12, step, noisy])
    names = ["constant", "exact", "noisy"]
    rows = run_bulk_de(
        values,
        names,
        meta,
        formula=formula,
        target_term="arm",
        measurement_class="continuous_normalized",
        audited_design_sha256=audit["bulk_design_sha256"],
    )["rows"]
    assert [r["feature_id"] for r in rows] == names
    null, failed, fitted = rows
    assert (
        failed["status"] == "failed" and failed["failure_reason"] == "unresolved_residual_variance"
    )
    assert all(failed[k] is None for k in ("effect", "se", "lower", "upper", "p_value", "q_value"))
    assert null["status"] == "estimated" and null["effect"] == 0 and null["p_value"] == 1
    assert fitted["status"] == "estimated"
    assert fitted["effect"] / scale == pytest.approx(10 if reverse else -10, abs=1e-10)
    assert fitted["se"] / scale == pytest.approx(np.sqrt(2 / 15), abs=1e-10)
    assert 0 < fitted["p_value"] < 1e-9
    assert fitted["q_value"] == pytest.approx(3 * fitted["p_value"], rel=1e-10, abs=0)


def test_gaussian_unrepresentable_bounds() -> None:
    counts, meta = _arm_matrix()
    values = np.array([[-1.0] * 4 + [1.0] * 4, counts[0] / 20.0])
    values[0, [2, 5]] = [-0.9, 0.9]
    failed, fitted = run_bulk_de(
        values * 1e308,
        ["overflow", "matched"],
        meta,
        formula="~ arm",
        target_term="arm",
        measurement_class="continuous_normalized",
    )["rows"]
    assert (
        failed["status"] == "failed" and failed["failure_reason"] == "nonfinite_gaussian_estimate"
    )
    assert all(failed[k] is None for k in ("effect", "se", "lower", "upper", "p_value", "q_value"))
    assert fitted["status"] == "estimated"
    assert fitted["effect"] / 1e308 == pytest.approx(-0.5, abs=1e-10)


@pytest.mark.parametrize("numeric", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("audit", [False, True])
def test_conflicting_repeated_terms(numeric: bool, reverse: bool, audit: bool) -> None:
    counts, meta = _arm_matrix()
    if not numeric:
        meta["arm"] = list("aaaabbbb")
    meta["x"] = [0, 0, 1, 1] * 2
    meta["z"] = [0, 1, 0, 1] * 2
    lo, hi = ("0", "1") if numeric else ("a", "b")
    first = f'C(arm, Treatment(reference="{lo}"))'
    last = f'C(arm, Treatment(reference="{hi}"))'
    for left, right in [
        ("arm", last),
        (first, last),
        ("C(arm)", 'C(arm, Treatment(reference="missing"))'),
        ("arm", "C(arm)"),
        ("arm + x", "C(x)*z"),
        ("arm + x*C(z)", 'x:C(z, Treatment(reference="1"))'),
    ]:
        formula = f"~ {right} + {left}" if reverse else f"~ {left} + {right}"
        with pytest.raises(ValueError, match="conflicting_formula_coding"):
            if audit:
                check_answerability(meta, formula=formula, target_column="arm", bulk_fit=True)
            else:
                run_bulk_de(
                    counts,
                    ["g", "ctrl"],
                    meta,
                    formula=formula,
                    target_term="arm",
                    control_genes=["ctrl"],
                )


@pytest.mark.parametrize("numeric", [False, True])
def test_genuine_repeated_terms(numeric: bool) -> None:
    _, meta = _arm_matrix()
    if not numeric:
        meta["arm"] = list("aaaabbbb")
    meta["x"] = [0, 0, 1, 1] * 2
    meta["z"] = [0, 1, 0, 1] * 2
    counts = np.array([[10] * 4 + [20] * 4, [20] * 8])
    hi = "1" if numeric else "b"
    for arm, alternate, expected in [
        ("arm", "arm", 1),
        (f'C(arm, Treatment(reference="{hi}"))', f"C( arm,Treatment(reference = '{hi}'))", -1),
    ]:
        original = f"~ {arm} + x*C(z)"
        repeated = f"{original} + {alternate} + x + C(z) + x:C(z)"
        single = check_answerability(meta, formula=original, target_column="arm", bulk_fit=True)
        duplicate = check_answerability(meta, formula=repeated, target_column="arm", bulk_fit=True)
        assert single["answerable"] and duplicate["answerable"]
        assert single["bulk_design_sha256"] == duplicate["bulk_design_sha256"]
        results = [
            run_bulk_de(
                counts,
                ["g", "ctrl"],
                meta,
                formula=formula,
                target_term="arm",
                control_genes=["ctrl"],
                audited_design_sha256=single["bulk_design_sha256"],
            )["rows"]
            for formula in (original, repeated)
        ]
        assert results[0] == results[1]
        assert results[0][0]["effect"] == pytest.approx(expected, abs=1e-10)
