"""L1 artifacts can report descriptive estimates and missing inferential fields."""

import gzip
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import execution
from devbench.mcp.exploratory_statistics import verify_withheld_statistics


@pytest.mark.parametrize(
    "payload",
    [
        {"p_value": 0},
        [{"gene": "A", "PValue": 0.01}],
        {"by_group": {"early": [{"q_value": 1}]}},
        {"columns": ["gene", "p_value"], "rows": [["A", 0.1]]},
        {"columns": ["padj"], "data": [[0.2]]},
        {"results": [{"adj.P.Val": 0.1, "logFC": 2}]},
    ],
)
def test_exploratory_json_withholds_populated_probabilities(tmp_path, payload):
    path = tmp_path / "result.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        verify_withheld_statistics(path, "json")


@pytest.mark.parametrize("fmt", ["csv", "tsv", "parquet", "json"])
def test_inferential_columns_can_remain_missing(tmp_path, fmt):
    path = tmp_path / f"summary.{fmt}"
    fields = ["group", "q1", "q3", "q_value"]

    def write(value):
        row = ["early", 2, 3, value]
        if fmt == "parquet":
            pq.write_table(
                pa.Table.from_pylist([dict(zip(fields, row, strict=True))]), path
            )
        elif fmt == "json":
            path.write_text(json.dumps({"columns": fields, "rows": [row]}))
        else:
            delimiter = "," if fmt == "csv" else "\t"
            values = ["" if v is None else str(v) for v in row]
            path.write_text(delimiter.join(fields) + "\n" + delimiter.join(values))

    write(None)
    verify_withheld_statistics(path, fmt)
    write(0)
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        verify_withheld_statistics(path, fmt)


def test_script_sidecar_is_rejected_before_it_can_be_rendered(tmp_path, monkeypatch):
    output = tmp_path / "plot_sidecar.json"
    output.write_text(
        json.dumps(
            {
                "columns": ["gene", "value", "q_value"],
                "rows": [["A", 1, 0.01]],
                "axis_labels": {"x": "Gene", "y": "Mean"},
                "transformations": [],
                "sample_count": 3,
                "donor_count": 0,
            }
        )
    )
    monkeypatch.setattr(execution, "run_script", lambda *args, **kwargs: tmp_path)
    plan = {
        "exploratory_code": {"expected_outputs": ["plot_sidecar.json"]},
        "epistemic_purpose": "sensitivity_probe",
        "exploratory_only": True,
    }
    with pytest.raises(OperationBlocked, match="scientific_refusal") as rejected:
        execution._script(None, None, "synthetic-run", plan, {}, tmp_path)
    assert rejected.value.diagnostics["failure_kind"] == "scientific_refusal"
    assert list(tmp_path.iterdir()) == [output]


def test_compressed_tabular_summary_has_the_same_estimate_gate(tmp_path):
    path = tmp_path / "results.tsv.gz"
    path.write_bytes(gzip.compress(b"gene\tFDR\nA\t0.2\n"))
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        verify_withheld_statistics(path, "tsv")


@pytest.mark.parametrize("slot", ["obs", "var", "uns"])
def test_new_h5ad_statistics_are_missing_or_withheld(tmp_path, slot):
    import anndata as ad
    import numpy as np

    path = tmp_path / "subset.h5ad"
    data = ad.AnnData(np.ones((2, 2), dtype=np.int32))
    for present in (False, True):
        series = np.array([0.1 if present else np.nan, np.nan])
        if slot == "uns":
            data.uns["rank_genes_groups"] = {
                "pvals_adj": np.rec.fromarrays([series], names=["early"])
            }
        else:
            getattr(data, slot)["q_value"] = series
        data.write_h5ad(path)
        if present:
            with pytest.raises(OperationBlocked, match="scientific_refusal"):
                verify_withheld_statistics(path, "h5ad")
        else:
            verify_withheld_statistics(path, "h5ad")


def test_parquet_allows_nan_probability_and_rejects_inf_or_finite(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.exploratory_statistics import verify_withheld_statistics

    root = tmp_path.resolve()
    nan_parquet = root / "nan_probs.parquet"
    pq.write_table(
        pa.table(
            {
                "gene": ["G1", "G2"],
                "p_value": pa.array([float("nan"), float("nan")], type=pa.float64()),
            }
        ),
        nan_parquet,
    )
    verify_withheld_statistics(nan_parquet, "parquet")

    inf_parquet = root / "inf_probs.parquet"
    pq.write_table(
        pa.table(
            {
                "gene": ["G1"],
                "p_value": pa.array([float("inf")], type=pa.float64()),
            }
        ),
        inf_parquet,
    )
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        verify_withheld_statistics(inf_parquet, "parquet")


@pytest.mark.parametrize("fmt", ["json", "parquet", "h5ad"])
def test_malformed_exploratory_outputs_fail_with_structured_contract_refusal(
    tmp_path, fmt
):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.exploratory_statistics import verify_withheld_statistics

    root = tmp_path.resolve()
    bad_path = root / f"corrupt.{fmt}"
    bad_path.write_bytes(b"not a valid exploratory file \xff\xfe")
    with pytest.raises(OperationBlocked) as exc_info:
        verify_withheld_statistics(bad_path, fmt)
    assert exc_info.value.state == "scientific_refusal"
    assert exc_info.value.diagnostics["failure_kind"] == "output_contract_violation"
