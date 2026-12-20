"""Synthetic legacy bulk controls through the workspace service."""

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from devharness.bio.design import build_design_matrix
from devharness.bio.kernels import bulk_de, nb_irls
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy, load_workspace_policy
from devharness.interfaces import workspace_ops
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


@pytest.fixture
def service(tmp_path: Path) -> WorkspaceKernelService:
    return make_service(tmp_path)


def make_service(tmp_path: Path) -> WorkspaceKernelService:
    init_workspace_policy(tmp_path, "public_only")
    ops = WorkspaceKernelService(
        workspace=tmp_path,
        ledger=CustodyLedger(tmp_path / "db.sqlite3", workspace_mode="public_only"),
        dag=ExecutionDAG(tmp_path / "dag"),
        outputs_dir=tmp_path / "outputs",
    )

    ops.ledger.create_session(session_id="bulk", title="Synthetic", workspace_mode="public_only")
    return ops


def run_bulk_fixture(
    service: WorkspaceKernelService, *, publish: bool, **parameters: Any
) -> dict[str, Any]:
    """Select the boundary under test explicitly, before the handler runs."""
    if not publish:
        # Direct handler tests check exception types or fitting details only.
        # Verify the local bytes as test data without resolving them as current.
        result = service.handle_bulk_de(**parameters)
        path = service.outputs_dir / f"{result['table_id']}.parquet"
        assert path.relative_to(service.workspace).as_posix() == result["table_path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == result["table_sha256"]
        frame = pd.read_parquet(path)
        assert len(frame) == result["n_rows"] == frame["feature_id"].nunique()
        assert set(frame["status"]) <= {"estimated", "failed", "filtered"}
        unavailable = frame["status"] != "estimated"
        assert frame.loc[unavailable, ["effect", "p_value", "q_value"]].isna().all().all()
        return result

    # Every table consumed through the service requires a committed L1 producer.
    executor = RuntimeExecutor(
        workspace=service.workspace,
        ledger=service.ledger,
        dag=service.dag,
        policy=load_workspace_policy(service.workspace),
        tier1_handlers={"bulk_de": service.handle_bulk_de},
    )
    run = executor.execute_tier1(
        ExecutionRequest(
            session_id="bulk",
            branch_id="bulk:main",
            execution_lane="tier1_curated",
            purpose="exploratory",
            kernel_id="bulk_de",
            parameters=parameters,
        )
    )
    assert run.status == "completed", run.error
    assert run.evidence_tier == "L1" and run.clinical_release_allowed is False
    result = run.payload
    table = result["table_id"]
    with service.ledger.transaction() as conn:
        (producer,) = conn.execute(
            "SELECT r.run_id, r.receipt_json FROM dependency_edges e JOIN runs r "
            "ON r.session_id=e.session_id AND r.run_id=e.source_id "
            "WHERE e.session_id='bulk' AND e.source_kind='run' AND e.target_kind='artifact' "
            "AND e.target_id=? AND e.edge_use='compute' AND r.status='completed'",
            (table,),
        ).fetchall()
    assert producer["run_id"] == run.run_id
    receipt = json.loads(producer["receipt_json"])
    assert receipt["table_id"] == table
    path = service.resolve_table(table, session_id="bulk")
    assert path == service.outputs_dir / f"{table}.parquet"
    assert (
        hashlib.sha256(path.read_bytes()).hexdigest()
        == receipt["table_sha256"]
        == result["table_sha256"]
    )
    return result


def inputs(n: int = 8) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    samples = [f"s{i + 1}" for i in range(n)]
    genes = ["g1", "g2", "g3"]
    x = np.arange(1, n + 1)
    y = pd.DataFrame([10 * x + j for j in range(1, 4)], columns=samples, index=genes)
    lengths = pd.DataFrame([100 * x + j + 0.5 for j in range(1, 4)], columns=samples, index=genes)
    meta = pd.DataFrame(
        {
            "sample_id": samples,
            "mouse": [f"u{i}" for i in x],
            "arm": ["C"] * (n // 2) + ["A"] * (n - n // 2),
        }
    )
    return y, meta, lengths


def execute(
    service: WorkspaceKernelService,
    y: pd.DataFrame,
    meta: pd.DataFrame,
    lengths: pd.DataFrame | None = None,
    *,
    publish: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    y.to_csv(service.workspace / "y.csv", index_label="gene_id")
    meta.to_csv(service.workspace / "meta.csv", index=False)
    if lengths is not None:
        lengths.to_csv(service.workspace / "lengths.csv", index_label="gene_id")
        kwargs["effective_lengths"] = "lengths.csv"
    kwargs.setdefault("formula", "~ arm")
    kwargs.setdefault("unit_column", "mouse")
    params = dict(expression="y.csv", metadata="meta.csv", target_term="arm", **kwargs)
    return run_bulk_fixture(service, publish=publish, **params)


def rows(service: WorkspaceKernelService, result: dict[str, Any]) -> pd.DataFrame:
    return (
        pd.read_parquet(service.resolve_table(result["table_id"], session_id="bulk"))
        .set_index("feature_id")
        .sort_index()
    )


def test_permutation(service: WorkspaceKernelService) -> None:
    y, meta, lengths = inputs(4)
    control = execute(service, y, meta, lengths, publish=True)
    result = execute(
        service,
        y.iloc[[2, 0, 1], [2, 0, 3, 1]],
        meta.iloc[[1, 3, 0, 2]],
        lengths.iloc[[1, 2, 0], [3, 2, 0, 1]],
        publish=True,
    )
    pd.testing.assert_frame_equal(rows(service, control), rows(service, result), rtol=0, atol=1e-10)
    assert result["bulk_alignment"] == {
        "expression_samples": [1, 3, 0, 2],
        "expression_features": [1, 2, 0],
        "metadata_samples": [2, 0, 3, 1],
        "length_samples": [2, 3, 1, 0],
        "length_features": [2, 0, 1],
    }


def test_custom_repeats(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs(20)
    meta["mouse"] = np.repeat(["m1", "m2", "m3", "m4"], 5)
    meta["batch"] = ["B1", "B2"] * 10
    with pytest.raises(ValueError, match="Pseudoreplication"):
        execute(service, y, meta, formula="~ arm + C(batch)")
    # Four independent aggregate rows, with distinct synthetic sample keys.
    aggregated = pd.DataFrame(
        y.to_numpy().reshape(3, 4, 5).sum(axis=2), index=y.index, columns=["a1", "a2", "a3", "a4"]
    )
    unique = meta.iloc[::5].drop(columns="batch").assign(sample_id=aggregated.columns)
    assert execute(service, aggregated, unique)["biological_unit_count"] == 4


def test_batch(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["batch"] = list("00010111")
    assert (
        execute(service, y, meta, formula="~ C(batch) + arm", batch_columns=["batch"])["n_rows"]
        == 3
    )
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        execute(service, y, meta, batch_columns=["batch"])


@pytest.mark.parametrize("axis", ["y_rows", "y_cols", "meta", "length_rows", "length_cols"])
@pytest.mark.parametrize("fault", ["duplicate", "drop", "extra", "foreign", "blank"])
def test_key_mismatch(
    service: WorkspaceKernelService, axis: str, fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    y, meta, lengths = inputs()
    table = y if axis.startswith("y") else lengths
    keys = list(
        meta["sample_id"]
        if axis == "meta"
        else table.index
        if axis.endswith("rows")
        else table.columns
    )
    keys[0] = {
        "duplicate": keys[1],
        "drop": keys[0],
        "extra": keys[0],
        "foreign": "other",
        "blank": "",
    }[fault]
    if axis == "meta":
        meta["sample_id"] = keys
        source = meta
    else:
        source = table if axis.endswith("rows") else table.T
        source.index = keys
    if fault == "drop":
        source = source.iloc[1:]
    if fault == "extra":
        extra = source.iloc[[0]].copy()
        extra.index = ["other"]
        if axis == "meta":
            extra["sample_id"] = "other"
        source = pd.concat([source, extra])
    if axis.endswith("cols"):
        source = source.T
    monkeypatch.setattr(bulk_de, "fit_statsmodels_nb", forbid_fit)
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        execute(
            service,
            source if axis.startswith("y") else y,
            source if axis == "meta" else meta,
            source if axis.startswith("length") else lengths,
        )
    assert not list(service.outputs_dir.iterdir())


def forbid_fit(*args: Any, **kwargs: Any) -> None:
    pytest.fail("unexpected fit")


@pytest.mark.parametrize("value", [0, -1, np.nan, np.inf])
def test_invalid_lengths_on_filtered_gene(
    service: WorkspaceKernelService, value: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    y, meta, lengths = inputs()
    y.iloc[2] = 0
    lengths.iloc[2, 1] = value
    monkeypatch.setattr(bulk_de, "fit_statsmodels_nb", forbid_fit)
    with pytest.raises(ValueError, match="effective_lengths"):
        execute(service, y, meta, lengths)


def test_consumption(service: WorkspaceKernelService, monkeypatch: pytest.MonkeyPatch) -> None:
    y, meta, lengths = inputs()
    meta["batch"] = [0, 0, 0, 1, 0, 1, 1, 1]
    log_length = np.log(lengths.to_numpy())
    log_length -= log_length.mean(axis=1, keepdims=True)
    adjusted = np.log(y.to_numpy()) - log_length
    ratios = np.median(adjusted - adjusted.mean(axis=1, keepdims=True), axis=0)
    expected = log_length + ratios - ratios.mean()
    with patch.object(bulk_de, "fit_statsmodels_nb", wraps=nb_irls.fit_statsmodels_nb) as fit:
        result = execute(
            service,
            y.iloc[::-1, ::-1],
            meta.iloc[::-1],
            lengths.iloc[[2, 0, 1]],
            formula='~ C(batch) + C(arm, Treatment(reference="C"))',
            measurement_class="length_scaled_expected_counts",
        )
    design, counts, _, offset = fit.call_args_list[0].args
    np.testing.assert_array_equal(counts, y.to_numpy())
    np.testing.assert_array_equal(
        design.matrix.T @ design.matrix, [[8, 4, 4], [4, 4, 3], [4, 3, 4]]
    )
    np.testing.assert_allclose(offset, expected, rtol=0, atol=1e-14)
    diag = result["bulk_design_diagnostics"]
    assert diag["residual_df"] == 5 and diag["rank"] == 3
    assert diag["raw_condition_number"] == pytest.approx(3.63027662111309, abs=1e-10)
    assert diag["standardized_condition_number"] == pytest.approx(np.sqrt(3), abs=1e-10)
    assert result["clinical_release_allowed"] is False

    # Substitute a different full-rank realization after the independent audit.

    def substitute(formula: str, df: pd.DataFrame) -> pd.DataFrame:
        matrix = build_design_matrix(formula, df)
        matrix.iloc[:, 1] = 1 - matrix.iloc[:, 1]
        return matrix

    monkeypatch.setattr(bulk_de, "build_design_matrix", substitute)
    monkeypatch.setattr(bulk_de, "fit_statsmodels_nb", forbid_fit)
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        execute(service, y, meta, lengths, formula="~ batch + arm")


def test_repeats_and_minimum(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["mouse"] = ["u1", "u2", "u3", "u4"] * 2
    with pytest.raises(ValueError, match="Pseudoreplication"):
        execute(service, y, meta)
    with patch.object(workspace_ops, "run_bulk_de", wraps=bulk_de.run_bulk_de) as kernel:
        result = execute(service, y, meta, formula="~ mouse + arm")
    assert kernel.call_args.kwargs["unit_column"] == "mouse"
    assert result["biological_unit_count"] == 4
    assert result["bulk_design_diagnostics"]["residual_df"] == 3
    keep = meta["mouse"] != "u4"
    with pytest.raises(ValueError, match="insufficient_total_biological_units.*residual_df': 2"):
        execute(service, y.loc[:, keep.tolist()], meta.loc[keep], formula="~ mouse + arm")
    meta["donor_id"] = meta["mouse"]
    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        execute(service, y, meta, unit_column="sample_id")
    meta["custom"] = meta["sample_id"]
    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        execute(service, y, meta, unit_column="custom")
    meta["mouse"] = [1, 2, 3, 4] * 2
    with pytest.raises(ValueError, match="Pseudoreplication"):
        execute(service, y, meta, formula="~ mouse + arm")
    assert execute(service, y, meta, formula="~ C(mouse) + arm")["biological_unit_count"] == 4


def test_aggregate_and_batch_controls(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs(4)
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        execute(service, y, meta.drop(columns="sample_id"))
    meta["batch"] = "constant"
    assert execute(service, y, meta)["biological_unit_count"] == 4
    meta["batch"] = meta["arm"]
    with pytest.raises(ValueError, match="rank_deficient_or_confounded_design"):
        execute(service, y, meta, formula="~ batch + arm")
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        execute(service, y, meta)
    meta["batch"] = "unknown"
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        execute(service, y, meta)


def test_scaling_policy(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["age"] = [62, 66, 70, 74] * 2
    with pytest.raises(
        ValueError, match="ill_conditioned_design.*1040.95.*standardized_condition_number"
    ):
        execute(service, y, meta, formula="~ arm + age")
    meta["centered"] = meta["age"] - 68
    diag = execute(service, y, meta, formula="~ arm + centered")["bulk_design_diagnostics"]
    assert diag["standardized_condition_number"] == pytest.approx(1, abs=1e-10)
    assert diag["condition_number_validated"]


def test_registered_lengths_cannot_change(service: WorkspaceKernelService) -> None:
    y, meta, lengths = inputs()
    path = service.workspace / "lengths.csv"
    lengths.to_csv(path, index_label="gene_id")
    service.register_derived_artifact(
        artifact_id="lens",
        session_id="_workspace",
        path=path,
        fmt="csv",
        source_lane="intake",
        metadata={},
    )
    lengths.iloc[:, [0, 1]] = lengths.iloc[:, [1, 0]].to_numpy()
    with pytest.raises(PermissionError, match="SHA-256 mismatch"):
        execute(service, y, meta, lengths)


def test_embedded_bindings(service: WorkspaceKernelService) -> None:
    import anndata as ad

    y, meta, _ = inputs()
    expected = execute(service, y, meta, publish=True)
    meta.iloc[::-1].to_csv(service.workspace / "meta.csv", index=False)

    def run(obs: pd.DataFrame, *, publish: bool = False) -> dict[str, Any]:
        ad.AnnData(X=y.to_numpy().T, obs=obs, var=pd.DataFrame(index=y.index)).write_h5ad(
            service.workspace / "matrix.h5ad"
        )
        params = dict(
            expression="matrix.h5ad",
            metadata="meta.csv",
            formula="~ arm",
            target_term="arm",
            unit_column="mouse",
        )
        return run_bulk_fixture(service, publish=publish, **params)

    obs = meta.set_index("sample_id")
    pd.testing.assert_frame_equal(rows(service, expected), rows(service, run(obs, publish=True)))
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        run(obs.assign(arm=obs.arm.tolist()[::-1]))
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        run(obs.assign(batch=["a", "b"] * 4))
    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        run(obs.assign(donor_id=["u1", "u2"] * 4))


def test_continuous_and_transposed_lengths(service: WorkspaceKernelService) -> None:
    y, meta, lengths = inputs()
    expected = execute(service, y, meta, lengths, publish=True)
    lengths.T.iloc[::-1, ::-1].to_csv(service.workspace / "lengths.csv", index_label="sample_id")
    result = execute(service, y, meta.iloc[::-1], effective_lengths="lengths.csv", publish=True)
    pd.testing.assert_frame_equal(rows(service, expected), rows(service, result))
    model = execute(service, y, meta, measurement_class="continuous_normalized")
    assert model["model"] == "gaussian_ols"
    with pytest.raises(ValueError, match="cannot consume effective_lengths"):
        execute(service, y, meta, lengths, measurement_class="continuous_normalized")


def test_nominal_batch_identification(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs(12)
    meta["batch"] = np.repeat([0, 1, 2], 4)
    meta["arm"] = list("AAAABBBBAAAA")
    with pytest.raises(ValueError, match="rank_deficient_or_confounded_design"):
        execute(service, y, meta, formula="~ C(batch) + arm", batch_columns=["batch"])
    with pytest.raises(ValueError, match="rank_deficient_or_confounded_design"):
        execute(service, y, meta, formula="~ batch + arm", batch_columns=["batch"])
    meta["arm"] = list("ABAB" * 3)
    for formula, rank in (("~ batch + arm", 3), ("~ C(batch) + arm", 4)):
        result = execute(service, y, meta, formula=formula, batch_columns=["batch"])
        assert result["bulk_design_diagnostics"]["rank"] == rank


def test_singleton_cannot_supply_pair(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs(7)
    meta["donor_id"] = list("aabbccd")
    meta["arm"] = list("ABABABA")
    with pytest.raises(ValueError, match="insufficient_paired_biological_units"):
        execute(service, y, meta, formula="~ donor_id + arm", unit_column="donor_id")
    y, meta, _ = inputs(8)
    meta["donor_id"] = list("aabbccdd")
    meta["arm"] = list("ABABABAB")
    assert (
        execute(service, y, meta, formula="~ donor_id + arm", unit_column="donor_id")[
            "biological_unit_count"
        ]
        == 4
    )


def test_numeric_batch_crosscheck(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["arm"] = list("AAAABBBB")
    meta["batch"] = [1, 1, 3, 3, 2, 2, 4, 4]
    with pytest.raises(ValueError, match="rank_deficient_or_confounded_design"):
        execute(service, y, meta, formula="~ batch + arm")
    meta["batch"] = [1, 2, 3, 4] * 2
    result = execute(service, y, meta, formula="~ C(batch) + arm")
    assert result["bulk_design_diagnostics"]["rank"] == 5


def test_parquet_projection(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    y.index = pd.Index([101, 102, 103], name="gene_id")
    meta.to_csv(service.workspace / "meta.csv", index=False)
    path = service.workspace / "matrix.parquet"

    def run() -> dict[str, Any]:
        return run_bulk_fixture(
            service,
            publish=False,
            expression="matrix.parquet",
            metadata="meta.csv",
            formula="~ arm",
            target_term="arm",
            unit_column="mouse",
        )

    y.reset_index().to_parquet(path, index=False)
    assert run()["n_rows"] == 3
    y.to_parquet(path, index=True)
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        run()


def test_parquet_metadata_levels(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    reference = execute(service, y, meta, publish=True)

    def run(frame: pd.DataFrame, *, publish: bool = False) -> dict[str, Any]:
        frame.to_parquet(service.workspace / "design.parquet", index=True)
        params = dict(
            expression="y.csv",
            metadata="design.parquet",
            formula="~ arm",
            target_term="arm",
            unit_column="mouse",
        )
        return run_bulk_fixture(service, publish=publish, **params)

    for col, labels, reason in (
        ("donor_id", ["d1", "d2", "d3", "d4"] * 2, "UNIT_UNVERIFIED"),
        ("batch", meta.arm.tolist(), "DESIGN_MISMATCH"),
    ):
        sheet = meta.assign(**{col: labels})
        for frame in (sheet, sheet.set_index(col), sheet.set_index(["sample_id", col])):
            with pytest.raises(ValueError, match=reason):
                run(frame)
    for key in ("sample_id", "mouse", ["sample_id", "mouse"]):
        valid = run(meta.iloc[::-1].set_index(key), publish=True)
        pd.testing.assert_frame_equal(rows(service, reference), rows(service, valid))
    conflict = meta.copy()
    conflict.index = pd.Index(["m1", "m2"] * 4, name="mouse")
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        run(conflict)


def test_incomplete_after_minimum(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs(9)
    meta["donor_id"] = list("aabbccdde")
    meta["arm"] = list("ABABABABA")
    with pytest.raises(ValueError, match="PAIR_INCOMPLETE"):
        execute(service, y, meta, formula="~ donor_id + arm", unit_column="donor_id")


@pytest.mark.parametrize("column", ["batch", "custom_batch", "mouse", "donor_id", "arm"])
def test_lexical_labels(service: WorkspaceKernelService, column: str) -> None:
    y, meta, _ = inputs()
    batches = [column] if "batch" in column else []
    unit = column if column in ("mouse", "donor_id") else "mouse"
    meta[column] = ["01"] * 4 + ["1"] * 4
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        execute(service, y, meta, batch_columns=batches, unit_column=unit)


def test_interaction_is_not_main_target(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["arm"] = list("AAAABBBB")
    meta["batch"] = [1] * 4 + [2] * 4
    meta["age"] = [1, 2, 3, 4] * 2
    formula = "~ batch + arm:age"
    with pytest.raises(ValueError, match="target_column_absent_from_formula"):
        execute(service, y, meta, formula=formula, batch_columns=["batch"])
    with pytest.raises(ValueError, match="target term"):
        bulk_de.run_bulk_de(
            y.to_numpy(),
            y.index.tolist(),
            meta,
            formula=formula,
            unit_column="mouse",
            target_term="arm",
        )
    meta["batch"] = [1, 2, 1, 2] * 2
    assert execute(service, y, meta, formula="~ batch + arm + age")["n_rows"] == 3


def test_punctuation_in_main_level(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["arm"] = ["A"] * 4 + ["B"] * 4
    expected = execute(service, y, meta, publish=True)
    meta["arm"] = ["A"] * 4 + ["B:20"] * 4
    result = execute(service, y, meta, publish=True)
    pd.testing.assert_frame_equal(rows(service, expected), rows(service, result))
    direct = bulk_de.run_bulk_de(
        y.to_numpy(),
        y.index.tolist(),
        meta,
        formula="~ arm",
        target_term="arm[T.B:20]",
        unit_column="mouse",
    )
    assert direct["design_columns"] == ["Intercept", "arm[T.B:20]"]


def test_pseudobulk_keys_and_collisions(service: WorkspaceKernelService) -> None:
    import anndata as ad

    from devharness.bio.kernels import scrna_pseudobulk as pb

    source = service.workspace / "cells.h5ad"
    result_path = service.workspace / "aggregate.h5ad"
    cells = ad.AnnData(
        X=np.random.default_rng(819).poisson(12, (48, 15)),
        obs=pd.DataFrame(
            {
                "mouse": np.repeat(list("abcdefgh"), 6),
                "arm": np.repeat(["A", "B"], 24),
                "sample_id": ["foreign"] * 48,
            },
            index=[f"cell{i}" for i in range(48)],
        ),
        var=pd.DataFrame(index=[f"g{i}" for i in range(15)]),
    )
    cells.write_h5ad(source)

    def aggregate(path: Path, **kwargs: Any) -> dict[str, Any]:
        return pb.run_pseudobulk_aggregate(
            source, output_h5ad_path=path, condition_column="arm", unit_column="mouse", **kwargs
        )

    result = aggregate(result_path)
    sheet = pd.DataFrame(result["metadata_rows"])
    stored = ad.read_h5ad(result_path)
    assert stored.obs_names.name is None
    assert sheet["sample_id"].tolist() == stored.obs_names.tolist() == sheet["mouse"].tolist()
    assert stored.obs["mouse"].tolist() == sheet["mouse"].tolist()

    def fit(table: pd.DataFrame) -> pd.DataFrame:
        table.to_parquet(service.workspace / "sheet.parquet", index=False)
        return rows(
            service,
            run_bulk_fixture(
                service,
                publish=True,
                expression=result_path.name,
                metadata="sheet.parquet",
                formula="~ arm",
                target_term="arm",
                unit_column="mouse",
            ),
        )

    pd.testing.assert_frame_equal(fit(sheet), fit(sheet.iloc[::-1]))
    bad = service.workspace / "bad.h5ad"
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        aggregate(bad, covariates=("sample_id",))
    assert not bad.exists()
    corrupt = sheet.drop(columns="sample_id").set_index("mouse", drop=False)
    corrupt.index = pd.Index(["a"] * len(sheet), name="mouse")
    with patch.object(
        pb, "aggregate_donor_pseudobulk", return_value=(stored.X.toarray().T, corrupt)
    ):
        with pytest.raises(ValueError, match="KEY_MISMATCH"):
            aggregate(bad)
    assert not bad.exists()
