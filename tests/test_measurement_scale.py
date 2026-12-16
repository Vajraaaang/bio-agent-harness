"""Legacy COUNT-1 metadata must follow the selected values."""

from pathlib import Path

import anndata as ad
import h5py
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.measurement import inspect_expression_artifact


@pytest.mark.parametrize("kind", ["h5ad", "zarr", "parquet"])
@pytest.mark.parametrize(
    "marker", ["notes", "scale", "ComBat", "batch-corrected", "measurement_scale"]
)
def test_selected_declaration(tmp_path: Path, kind: str, marker: str) -> None:
    path = tmp_path / f"counts.{kind}"
    values = np.array([[0, 6], [8, 0]], dtype=np.int64)
    attrs = {marker: "normalized"}
    if kind == "parquet":
        table = pa.table({"gene": ["a", "b"], "x": [0, 6], "y": [8, 0]})
        table = table.set_column(2, pa.field("y", pa.int64(), metadata=attrs), table.column(2))
        pq.write_table(table, path)
    elif kind == "h5ad":
        ad.AnnData(values).write_h5ad(path)
        with h5py.File(path, "r+") as f:
            f["X"].attrs.update(attrs)
    else:
        import zarr

        ad.AnnData(values).write_zarr(path)
        zarr.open_group(str(path), mode="r+", use_consolidated=False)["X"].attrs.update(attrs)
    result = inspect_expression_artifact(path)
    assert not result.suspected_transform
    assert result.count_1_verified == (marker == "notes")
    assert ("declared_transformed_metadata" in result.reasons) == (marker != "notes")


@pytest.mark.parametrize("alias", [False, True])
def test_auto_discovery_and_alias(tmp_path: Path, alias: bool) -> None:
    path = tmp_path / "raw.h5ad"
    ad.AnnData(np.array([[0, 6], [8, 0]])).write_h5ad(path)
    with h5py.File(path, "r+") as f:
        f["uns/ComBat"] = "applied"
        if alias:
            f["layers/counts"] = f["X"]
        else:
            f.copy("X", "layers/counts")
        f["layers/counts"].attrs["scale"] = "counts"
    assert not inspect_expression_artifact(path, layer="X").count_1_verified
    result = inspect_expression_artifact(path)
    assert result.selected_layer == "counts" and result.count_1_verified is not alias
    if alias:
        assert result.reasons == ("ambiguous_hdf_layer",)
