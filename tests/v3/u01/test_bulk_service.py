"""Synthetic legacy bulk controls through the workspace service."""

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.interfaces.workspace_ops import WorkspaceKernelService


@pytest.fixture
def service(tmp_path: Path) -> WorkspaceKernelService:
    return WorkspaceKernelService(
        workspace=tmp_path,
        ledger=CustodyLedger(tmp_path / "db.sqlite3", workspace_mode="public_only"),
        dag=ExecutionDAG(tmp_path / "dag"),
        outputs_dir=tmp_path / "outputs",
    )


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
            "arm": ["C"] * (n // 2) + ["A"] * (n // 2),
        }
    )
    return y, meta, lengths


def execute(
    service: WorkspaceKernelService,
    y: pd.DataFrame,
    meta: pd.DataFrame,
    lengths: pd.DataFrame | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    y.to_csv(service.workspace / "y.csv", index_label="gene_id")
    meta.to_csv(service.workspace / "meta.csv", index=False)
    if lengths is not None:
        lengths.to_csv(service.workspace / "lengths.csv", index_label="gene_id")
        kwargs["effective_lengths"] = "lengths.csv"
    kwargs.setdefault("formula", "~ arm")
    kwargs.setdefault("unit_column", "mouse")
    return service.handle_bulk_de(
        expression="y.csv", metadata="meta.csv", target_term="arm", **kwargs
    )


def rows(service: WorkspaceKernelService, result: dict[str, Any]) -> pd.DataFrame:
    return (
        pd.read_parquet(service.resolve_table(result["table_id"]))
        .set_index("feature_id")
        .sort_index()
    )


def test_permutation(service: WorkspaceKernelService) -> None:
    y, meta, lengths = inputs(4)
    control = execute(service, y, meta, lengths)
    result = execute(
        service,
        y.iloc[[2, 0, 1], [2, 0, 3, 1]],
        meta.iloc[[1, 3, 0, 2]],
        lengths.iloc[[1, 2, 0], [3, 2, 0, 1]],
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


def test_batch(service: WorkspaceKernelService) -> None:
    y, meta, _ = inputs()
    meta["batch"] = list("00010111")
    assert (
        execute(service, y, meta, formula="~ C(batch) + arm", batch_columns=["batch"])["n_rows"]
        == 3
    )
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        execute(service, y, meta, batch_columns=["batch"])
