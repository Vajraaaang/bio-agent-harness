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
    "marker", ["notes", "scale", "ComBat", "batch-corrected", "measurement_scale", "is_normalised"]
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


@pytest.mark.parametrize("indexed", [True, False])
@pytest.mark.parametrize("tainted", [True, False])
def test_parquet_sample_zero(tmp_path: Path, indexed: bool, tainted: bool) -> None:
    import pandas as pd

    from devharness.bio.storage import ChunkedExpressionStore

    sample_names = [f"s{i}" for i in range(8)]
    frame = pd.DataFrame(
        np.arange(48).reshape(6, 8),
        columns=sample_names,
        index=pd.Index([f"g{i}" for i in range(6)], name="gene_id"),
    )
    table = pa.Table.from_pandas(frame if indexed else frame.reset_index(), preserve_index=indexed)
    i = table.schema.get_field_index("s0")
    if tainted:
        table = table.set_column(
            i, table.field(i).with_metadata({"scale": "normalized"}), table.column(i)
        )
    path = tmp_path / "counts.parquet"
    pq.write_table(table, path)
    if indexed:
        with pytest.raises(ValueError, match="explicit feature"):
            inspect_expression_artifact(path)
        return
    store = ChunkedExpressionStore(path)
    assert store.obs_names == sample_names
    np.testing.assert_array_equal(
        np.vstack([b.toarray() for b in store.iter_csr_blocks()]), frame.to_numpy().T
    )
    assert inspect_expression_artifact(path).count_1_verified is not tainted


def test_soft_link(tmp_path: Path) -> None:
    path = tmp_path / "soft.h5ad"
    ad.AnnData(np.array([[0, 6], [8, 0]])).write_h5ad(path)
    with h5py.File(path, "r+") as f:
        f.create_group("uns/log1p")
        f["layers/counts"] = h5py.SoftLink("/X")
    with pytest.raises(ValueError, match="link"):
        inspect_expression_artifact(path, layer="counts")


@pytest.mark.parametrize("kind", ["h5ad", "zarr"])
@pytest.mark.parametrize("scale", ["raw_integer_counts", "length_scaled_expected_counts"])
def test_compatible_legacy(tmp_path: Path, kind: str, scale: str) -> None:
    path = tmp_path / f"data.{kind}"
    data = ad.AnnData(np.array([[1, 6], [8, 2]]))
    data.uns["representation"] = scale
    if kind == "h5ad":
        data.write_h5ad(path)
    else:
        data.write_zarr(path)
    lengths = tmp_path / "lengths.csv"
    lengths.write_text("a,b\n10,20\n30,40\n")
    if scale == "raw_integer_counts":
        assert inspect_expression_artifact(path).count_1_verified
    else:
        assert not inspect_expression_artifact(path).count_1_verified
        result = inspect_expression_artifact(
            path, declared_class="length_scaled_expected_counts", effective_lengths_path=lengths
        )
        assert result.count_1_verified and result.requires_effective_lengths


def test_parquet_no_feature_key(tmp_path: Path) -> None:
    path = tmp_path / "samples.parquet"
    pq.write_table(pa.table({"s0": [1, 2], "s1": [3, 4]}), path)
    with pytest.raises(ValueError, match="explicit feature"):
        inspect_expression_artifact(path)


@pytest.mark.parametrize("sparse", [False, True])
@pytest.mark.parametrize("backing", ["virtual", "external", "copy"])
def test_independent_backing(tmp_path: Path, sparse: bool, backing: str) -> None:
    from scipy.sparse import csr_matrix

    path = tmp_path / "backing.h5ad"
    values = np.array([[0, 3], [4, 0]], dtype=np.int64)
    ad.AnnData(csr_matrix(values) if sparse else values).write_h5ad(path)
    with h5py.File(path, "r+") as f:
        f.copy("X", "layers/counts")
        f["X"].attrs["transformation"] = "log1p"
        src = f["X/data" if sparse else "X"]
        target = "layers/counts/data" if sparse else "layers/counts"
        if backing != "copy":
            del f[target]
        if backing == "virtual":
            layout = h5py.VirtualLayout(shape=src.shape, dtype=src.dtype)
            layout[:] = h5py.VirtualSource(".", src.name, shape=src.shape)
            f.create_virtual_dataset(target, layout)
        if backing == "external":
            f.create_dataset(
                target, data=src[()], external=[(str(tmp_path / "outside.bin"), 0, src.nbytes)]
            )
    if backing == "copy":
        assert inspect_expression_artifact(path, layer="counts").count_1_verified
    else:
        with pytest.raises(ValueError, match="backing"):
            inspect_expression_artifact(path, layer="counts")


@pytest.mark.parametrize("kind", ["h5ad", "zarr"])
@pytest.mark.parametrize("value", [False, True, "unknown"])
def test_scalar_uns_flag(tmp_path: Path, kind: str, value: bool | str) -> None:
    path = tmp_path / f"flag.{kind}"
    data = ad.AnnData(np.array([[0, 3], [4, 0]]))
    data.uns["is_normalized"] = value
    data.uns["representation"] = "raw_integer_counts"
    if kind == "h5ad":
        data.write_h5ad(path)
    else:
        data.write_zarr(path)
    assert inspect_expression_artifact(path).count_1_verified is (value is False)


@pytest.mark.parametrize("kind", ["h5ad", "zarr"])
@pytest.mark.parametrize(
    "case", ["balanced", "confounded", "repeated", "absent", "unknown", "missing"]
)
def test_design_axis(tmp_path: Path, kind: str, case: str) -> None:
    import pandas as pd
    import zarr

    from devharness.bio.storage import ChunkedExpressionStore

    obs = pd.DataFrame(index=[f"s{i}" for i in range(8)])
    if case != "absent":
        obs["batch"] = pd.array(
            [0] * 4 + [1] * 4 if case == "confounded" else [0, 1] * 4, dtype="Int64"
        )
        obs["donor_id"] = pd.array(
            [i // 2 if case == "repeated" else i for i in range(8)], dtype="UInt32"
        )
        obs["blocked"] = pd.array([True, False] * 4, dtype="boolean")
    if case == "missing":
        obs.loc["s0", "batch"] = pd.NA
    data = ad.AnnData(np.arange(48).reshape(8, 6), obs=obs)
    path = tmp_path / f"axes.{kind}"
    if kind == "h5ad":
        data.write_h5ad(path)
        with h5py.File(path, "r+") as f:
            if case == "unknown":
                f["obs/batch"].attrs["encoding-type"] = "unrecognized"
    else:
        data.write_zarr(path)
        if case == "unknown":
            zarr.open_group(str(path), mode="r+", use_consolidated=False)["obs/batch"].attrs[
                "encoding-type"
            ] = "unrecognized"
    if case == "unknown":
        with pytest.raises(ValueError, match="axis"):
            ChunkedExpressionStore(path)
        return
    frame = ChunkedExpressionStore(path).obs_frame
    pd.testing.assert_frame_equal(frame[obs.columns], obs, check_names=False)
    if case == "absent":
        assert not len(frame.columns)


@pytest.mark.parametrize("kind", ["h5ad", "zarr"])
@pytest.mark.parametrize(
    "location",
    [
        "local",
        "obs",
        "var",
        "obs/_index",
        "var/_index",
        "obs/batch",
        "obs/donor/categories",
        "obs/donor/codes",
        "obs/run/values",
        "obs/run/mask",
    ],
)
def test_design_backing(tmp_path: Path, kind: str, location: str) -> None:
    import pandas as pd

    from devharness.bio.storage import ChunkedExpressionStore

    obs = pd.DataFrame(
        {
            "batch": [0, 1, 0, 1],
            "donor": pd.Categorical(["a", "a", "b", "b"]),
            "run": pd.array([1, 2, 3, 4], dtype="Int64"),
        },
        index=["s1", "s2", "s3", "s4"],
    )
    data = ad.AnnData(np.arange(8).reshape(4, 2), obs=obs)
    path = tmp_path / f"axes.{kind}"
    outside = tmp_path / "other"
    if kind == "h5ad":
        data.write_h5ad(path)
        if location != "local":
            with h5py.File(path, "r+") as f, h5py.File(outside, "w") as g:
                f.copy(location, g, name="side")
                del f[location]
                f[location] = h5py.ExternalLink(str(outside), "/side")
    else:
        data.write_zarr(path)
        if location != "local":
            entry = path / location
            entry.rename(outside)
            entry.symlink_to(outside, target_is_directory=True)
    if location != "local":
        with pytest.raises(ValueError, match="link|backing"):
            ChunkedExpressionStore(path)
        return
    store = ChunkedExpressionStore(path)
    assert store.obs_names == list(obs.index)
    assert store.obs_frame["batch"].tolist() == [0, 1, 0, 1]
    assert store.obs_frame["donor"].tolist() == ["a", "a", "b", "b"]
    assert store.obs_frame["run"].tolist() == [1, 2, 3, 4]


@pytest.mark.parametrize("location", ["obs/batch", "obs/donor/codes", "obs/run/mask"])
def test_virtual_design(tmp_path: Path, location: str) -> None:
    import pandas as pd

    from devharness.bio.storage import ChunkedExpressionStore

    path = tmp_path / "design.h5ad"
    obs = pd.DataFrame(
        {
            "batch": [0, 1],
            "donor": pd.Categorical(["a", "b"]),
            "run": pd.array([1, 2], dtype="Int64"),
        },
        index=["s1", "s2"],
    )
    ad.AnnData(np.array([[0, 3], [4, 0]]), obs=obs).write_h5ad(path)
    with h5py.File(path, "r+") as f:
        f.move(location, "side")
        source = f["side"]
        layout = h5py.VirtualLayout(shape=source.shape, dtype=source.dtype)
        layout[:] = h5py.VirtualSource(".", "/side", shape=source.shape)
        f.create_virtual_dataset(location, layout)
    with pytest.raises(ValueError, match="backing"):
        ChunkedExpressionStore(path)


def test_indexed_parquet_key_mismatch(tmp_path: Path) -> None:
    import pandas as pd

    path = tmp_path / "indexed.parquet"
    frame = pd.DataFrame({"s0": [0, 3], "s1": [4, 0]}, index=pd.Index(["a", "b"], name="gene_id"))
    frame.to_parquet(path, index=True)
    with pytest.raises(ValueError, match="^KEY_MISMATCH.*explicit feature column"):
        inspect_expression_artifact(path)


@pytest.mark.parametrize("kind", ["h5ad", "zarr"])
@pytest.mark.parametrize("case", ["dual", "index_only", "duplicate", "foreign", "indirect"])
def test_named_index_column(tmp_path: Path, kind: str, case: str) -> None:
    import pandas as pd
    import zarr

    from devharness.bio.storage import ChunkedExpressionStore

    keys = ["d1", "d2", "d3", "d4"]
    obs = pd.DataFrame({"batch": [0, 1, 0, 1]}, index=pd.Index(keys, name="donor_id"))
    if case != "index_only":
        obs["donor_id"] = keys
    data = ad.AnnData(np.arange(8).reshape(4, 2), obs=obs)
    path = tmp_path / f"dual.{kind}"
    order = ["batch", "donor_id", "donor_id" if case == "duplicate" else "foreign"]
    if kind == "h5ad":
        data.write_h5ad(path)
        with h5py.File(path, "r+") as f:
            if case in {"duplicate", "foreign"}:
                f["obs"].attrs["column-order"] = order
            elif case == "indirect":
                f.move("obs/donor_id", "side")
                f["obs/donor_id"] = h5py.SoftLink("/side")
    else:
        data.write_zarr(path)
        if case in {"duplicate", "foreign"}:
            zarr.open_group(str(path), mode="r+", use_consolidated=False)["obs"].attrs[
                "column-order"
            ] = order
        elif case == "indirect":
            child = path / "obs" / "donor_id"
            child.rename(tmp_path / "side")
            child.symlink_to(tmp_path / "side", target_is_directory=True)
    if case in {"duplicate", "foreign", "indirect"}:
        with pytest.raises(ValueError, match="axis|link|backing"):
            ChunkedExpressionStore(path)
        return
    frame = ChunkedExpressionStore(path).obs_frame
    assert list(frame.index) == keys and frame.index.name == "donor_id"
    if case == "dual":
        assert frame["donor_id"].tolist() == keys
    else:
        assert "donor_id" not in frame
