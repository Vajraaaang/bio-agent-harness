import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy import io, sparse

from rna_kernels.spatial_graphs import build_tissue_graph
from rna_kernels.spatial_io import (
    inspect_spatialdata,
    read_spatial_inputs,
    stage_spatial_inputs,
    stage_spatialdata,
    verify_spatial_stage,
)


@pytest.fixture
def layout():
    pytest.importorskip("shapely")
    from shapely.geometry import Polygon, box, mapping

    key = dict(donor_id="d", section_id="s", tissue_mask_id="m")
    polygon = Polygon(
        box(0, 0, 10, 5).exterior.coords, [box(0.71, 0.9, 0.72, 1.3).exterior.coords]
    )
    coords = [(0.5, 1), (4, 1), (4, 4), (5, 1)]
    spots = [
        dict(**key, spot_id=f"p{i}", x=x, y=y, arm="control")
        for i, (x, y) in enumerate(coords)
    ]
    return spots, [dict(**key, geometry=mapping(polygon))]


@pytest.mark.parametrize("mode", ["delaunay", "radius"])
def test_whole_segment_polygon_hole_and_section_isolation(layout, mode):
    from shapely.geometry import LineString, shape

    spots, masks = layout
    for donor, section in (("e", "s"), ("d", "t")):
        spots.append(
            {
                **spots[1],
                "donor_id": donor,
                "section_id": section,
                "spot_id": f"{donor}-{section}",
            }
        )
        masks.append({**masks[0], "donor_id": donor, "section_id": section})
    graph, distances, diag = build_tissue_graph(
        spots, masks, graph_mode=mode, max_radius=4.8
    )
    assert sparse.isspmatrix_csr(graph) and sparse.isspmatrix_csr(distances)
    assert (graph != graph.T).nnz == 0 and (distances != distances.T).nnz == 0
    assert graph[0, 1] == 0 and graph[1, 3] == 1 and distances[1, 3] == 1
    assert graph[4:].nnz == 0 and set(diag["isolated_spot_ids"]) >= {"d-t", "e-s"}
    assert sum(r["mask_rejected"] for r in diag["sections"]) > 0
    poly = shape(masks[0]["geometry"])
    for a, b in zip(*graph.nonzero(), strict=True):
        line = LineString([(spots[i]["x"], spots[i]["y"]) for i in (a, b)])
        assert poly.covers(line) and line.length == pytest.approx(distances[a, b])


@pytest.mark.parametrize("mode", ["radius", "delaunay"])
def test_radius_cap_prevents_long_edges_and_honors_explicit_cap(layout, mode):
    spots, masks = layout
    spots = [
        dict(spots[0], spot_id=str(i), x=x, y=3) for i, x in enumerate([1, 2, 8, 9])
    ]
    for cap in (None, 1.1):
        graph, distance, info = build_tissue_graph(
            spots, masks, graph_mode=mode, max_radius=cap
        )
        assert graph.nnz == 4 and distance.max() == 1
        assert info["sections"][0]["max_radius"] == (2 if cap is None else cap)


def test_different_declared_masks_never_join(layout):
    spots, masks = layout
    masks.append(dict(masks[0], tissue_mask_id="other"))
    spots[3] = dict(spots[3], tissue_mask_id="other")
    graph, _, _ = build_tissue_graph(spots, masks, graph_mode="radius", max_radius=100)
    assert graph[3].nnz == 0


@pytest.mark.parametrize(
    "problem,match",
    [
        ("missing", "unknown_tissue_mask"),
        ("outside", "spot_outside"),
        ("duplicates", "duplicate_spatial_coordinates"),
        ("negative_radius", "max_radius"),
        ("self_crossing", "invalid_tissue_mask_polygon"),
    ],
)
def test_rejects_invalid_registered_layout(layout, problem, match):
    spots, masks = layout
    if problem == "missing":
        spots[0]["tissue_mask_id"] = "absent"
    elif problem == "outside":
        spots[0]["x"] = -2
    elif problem == "duplicates":
        spots[0].update(x=spots[1]["x"], y=spots[1]["y"])
    elif problem == "self_crossing":
        masks[0]["geometry"] = {
            "type": "Polygon",
            "coordinates": [[(0, 0), (2, 2), (0, 2), (2, 0), (0, 0)]],
        }
    with pytest.raises(ValueError, match=match):
        build_tissue_graph(
            spots,
            masks,
            graph_mode="radius",
            max_radius=-1 if problem == "negative_radius" else None,
        )


def test_sparse_stage_matrix_market_orientation_and_digest_tamper(tmp_path, layout):
    spots, masks = layout
    counts = sparse.csr_matrix(np.arange(12).reshape(4, 3))
    genes = ["z", "a", "b"]
    stage = stage_spatial_inputs(tmp_path / "stage", spots, counts, genes, masks)
    assert np.array_equal(io.mmread(stage / "counts.mtx").toarray(), counts.T.toarray())
    out, matrix, names, polygons = read_spatial_inputs(stage)
    assert out == spots and (matrix != counts).nnz == 0 and genes == names
    assert polygons[0]["tissue_mask_id"] == "m"
    with pytest.raises(ValueError, match="empty"):
        stage_spatial_inputs(stage, spots, counts, genes, masks)
    with (stage / "genes.parquet").open("ab") as stream:
        stream.write(b"corruption")
    with pytest.raises(ValueError, match="hash_mismatch"):
        verify_spatial_stage(stage)


def test_stage_refuses_continuous_counts_with_no_files_published(tmp_path, layout):
    spots, masks = layout
    with pytest.raises(ValueError, match="exact_integers"):
        stage_spatial_inputs(
            tmp_path / "stage",
            spots,
            sparse.csr_matrix(np.full((4, 1), 1.5, dtype=float)),
            ["g"],
            masks,
        )
    assert not (tmp_path / "stage").exists()


def test_metadata_only_inspection_reports_frames_units_and_lazy_ome_image(tmp_path):
    def group(path, attrs):
        path.mkdir(exist_ok=True, parents=True)
        (path / "zarr.json").write_text(
            json.dumps({"node_type": "group", "zarr_format": 3, "attributes": attrs})
        )

    group(
        tmp_path,
        {
            "spatialdata_attrs": {
                "version": "0.2",
                "spatialdata_software_version": "0.8.0",
            }
        },
    )
    axes = [
        {"name": axis, "type": "space", "unit": "micrometer"} for axis in ("x", "y")
    ]
    group(
        tmp_path / "images" / "atlas",
        {
            "ome": {
                "multiscales": [
                    {
                        "axes": axes,
                        "datasets": [{"path": "s0"}],
                        "coordinateTransformations": [
                            {
                                "type": "identity",
                                "output": {"name": "atlas", "axes": axes},
                            }
                        ],
                    }
                ]
            }
        },
    )
    # An unreadable array marker is deliberate: inspection must not descend into it.
    tiles = tmp_path / "images" / "atlas" / "s0"
    tiles.mkdir()
    (tiles / "zarr.json").write_bytes(b"not valid array metadata")
    result = inspect_spatialdata(tmp_path)
    assert result["coordinate_units"] == ["micrometer"] and result["frames"] == [
        "atlas"
    ]
    assert result["images"][0]["lazy"] and result["images"][0]["datasets"] == ["s0"]
    assert result["writer_version"] == "0.8.0" and result["count_1_verified"] is False


@pytest.mark.parametrize("zarr_format,geometry_encoding", [(3, "WKB"), (2, "geoarrow")])
def test_native_0_8_zarr_geoparquet_affine_to_sparse_r_stage(
    tmp_path, layout, zarr_format, geometry_encoding
):
    sd = pytest.importorskip("spatialdata", minversion="0.8")
    import anndata as ad
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import box
    from spatialdata.models import Image2DModel, ShapesModel, TableModel
    from spatialdata.transformations import Translation

    spots, _ = layout
    obs = pd.DataFrame(spots).set_index("spot_id")
    xy = obs[["x", "y"]].to_numpy()
    counts = sparse.csr_matrix(np.arange(12, dtype=np.int32).reshape(4, 3))
    # X is deliberately transformed. The worker must read the specified integer layer.
    adata = ad.AnnData(
        X=counts.astype(float) * 0.25,
        obs=obs.drop(columns=["x", "y"]),
        var=pd.DataFrame(index=["c", "a", "b"]),
        obsm={"spatial": xy},
        layers={"counts": counts},
    )
    axes = ("x", "y")
    transform = Translation([10, 0], axes=axes)
    gdf = gpd.GeoDataFrame(
        {"donor_id": ["d"], "section_id": ["s"], "tissue_mask_id": ["m"]},
        geometry=[box(-10, 0, 0, 5)],
    )
    native = sd.SpatialData(
        tables={"measurements": TableModel.parse(adata)},
        shapes={"tissue": ShapesModel.parse(gdf, transformations={"atlas": transform})},
        images={"he": Image2DModel.parse(np.ones((1, 2, 2)), dims=("c", "y", "x"))},
    )
    path = tmp_path / "atlas.zarr"
    from spatialdata._io.format import SpatialDataContainerFormatV01

    native.write(
        path,
        sdata_formats=SpatialDataContainerFormatV01() if zarr_format == 2 else None,
        shapes_geometry_encoding=geometry_encoding,
    )
    # Set this to the locked control-plane interpreter in split-runtime CI.
    if host := os.environ.get("DEVBENCH_M4_TEST_INTAKE_PYTHON"):
        subprocess.run(
            [host, "-m", "tests.test_m4_spatial_graphs_and_io", str(path)],
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            timeout=90,
        )
    info = inspect_spatialdata(path)
    assert info["zarr_format"] == zarr_format and info["images"][0]["lazy"]
    assert info["masks"][0]["geometry_encoding"] == (
        "WKB" if geometry_encoding == "WKB" else "polygon"
    )
    kwargs = dict(
        table="measurements",
        mask_element="tissue",
        coordinate_frame="atlas",
        coordinate_units="um",
    )
    stage = stage_spatialdata(path, tmp_path / "stage", **kwargs)
    out, matrix, genes, _ = read_spatial_inputs(stage)
    assert out == spots and genes == ["c", "a", "b"] and (matrix != counts).nnz == 0
    with pytest.raises(ValueError, match="outside_read_only_source"):
        stage_spatialdata(path, path / "bad", **kwargs)
    with pytest.raises(ValueError, match="exact_integers"):
        stage_spatialdata(path, tmp_path / "bad", counts_layer="X", **kwargs)
    with pytest.raises(ValueError, match="registered_physical_frame"):
        stage_spatialdata(
            path, tmp_path / "bad", **{**kwargs, "coordinate_frame": "absent"}
        )


@pytest.mark.parametrize("mode", ["delaunay", "radius"])
def test_real_squidpy_candidate_parity(layout, mode):
    pytest.importorskip("squidpy", minversion="1.8")
    spots, masks = layout
    primary, dist, diag = build_tissue_graph(
        spots, masks, graph_mode=mode, backend="squidpy"
    )
    reference, lengths, _ = build_tissue_graph(
        spots, masks, graph_mode=mode, backend="scipy"
    )
    assert diag["sections"][0]["backend"] == "squidpy"
    assert (primary != reference).nnz == 0 and (dist != lengths).nnz == 0


@pytest.mark.parametrize(
    "location,endian,checksums",
    [
        ("end", "little", ("6729498b", "60d4c8ed")),
        ("start", "big", ("5d95507e", "4112a8ee")),
    ],
)
def test_locked_zarr_reader_projects_multiple_inner_chunks_and_checks_custody(
    tmp_path, location, endian, checksums
):
    import zarr

    if not zarr.__version__.startswith("2."):
        pytest.skip("Target is the locked Zarr v2 control-plane runtime")
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp._sources import DirectoryInventory, deadline
    from devbench.mcp.intake import _LocalArrayStore
    from devbench.mcp.intake_zarr import inspected_store

    # Real Zarr 3.4.2 golden vectors: two partial shards in a 2x5 array of int32.
    physical = tmp_path.resolve() / "X" / "c" / "0"
    physical.mkdir(parents=True)
    root = physical.parents[2]
    (root / "zarr.json").write_text(
        json.dumps({"zarr_format": 3, "node_type": "group"})
    )
    config = {
        "chunk_shape": [1, 2],
        "codecs": [{"name": "bytes"}],
        "index_codecs": [
            {"name": "bytes", "configuration": {"endian": endian}},
            {"name": "crc32c"},
        ],
        "index_location": location,
    }
    meta = {
        "zarr_format": 3,
        "node_type": "array",
        "shape": [2, 5],
        "data_type": "int32",
        "fill_value": 0,
        "chunk_key_encoding": {"name": "default"},
        "chunk_grid": {"name": "regular", "configuration": {"chunk_shape": [2, 4]}},
        "codecs": [{"name": "sharding_indexed", "configuration": config}],
    }
    (root / "X" / "zarr.json").write_text(json.dumps(meta))
    missing = (2**64 - 1, 2**64 - 1)
    start = 68 if location == "start" else 0
    for i, data in enumerate(([1, 2, 3, 4], [5, 0])):
        last = (start + 8, 8) if i == 0 else missing
        index = [(start, 8), missing, missing, last]
        raw = b"".join(x.to_bytes(8, endian) for pair in index for x in pair)
        index_bytes = raw + bytes.fromhex(checksums[i])
        payload = np.array(data, dtype="<i4").tobytes()
        (physical / str(i)).write_bytes(
            index_bytes + payload if location == "start" else payload + index_bytes
        )
    view = inspected_store(DirectoryInventory(root, deadline()))
    store = _LocalArrayStore(view)
    matrix = zarr.open_array(zarr.storage.KVStore(store), path="X", mode="r")
    assert np.array_equal(matrix[:], [[1, 2, 0, 0, 5], [0, 0, 3, 4, 0]])
    assert "X/0.1" not in store and "X/1.2" not in store
    file = physical / "0"
    corrupt = bytearray(file.read_bytes())
    corrupt[67 if location == "start" else -1] ^= 1
    file.write_bytes(corrupt)
    with pytest.raises(OperationBlocked, match="plan_identity_mismatch"):
        store["X/0.0"]
    with pytest.raises(ValueError, match="CRC32C mismatch"):
        inspected_store(DirectoryInventory(root, deadline()))


def _register_native_store(source):
    """Exercise MCP intake in its locked Zarr v2 process on native writer bytes."""
    import shutil
    from types import SimpleNamespace

    from devbench.mcp.context import ControlPlane
    from devbench.platform.plugin_jobs import JobStore
    from tests.test_mcp_13_tool_control_plane import _ok
    from tests.test_out_of_core_vault import _workspace
    from tests.test_research_daemon import _admission

    with _workspace() as directory:
        root = Path(directory)
        inputs = root / "inputs"
        inputs.mkdir(mode=0o700)
        path = inputs / "atlas.zarr"
        shutil.copytree(source, path)
        ctx = ControlPlane(
            SimpleNamespace(
                jobs=JobStore(root / "workspace"),
                input_root=inputs,
                mounted_image_id=None,
            ),
            config={"offline_only": True},
        )
        args = _admission(path)
        profile = _ok(
            ctx,
            "inspect_inputs",
            {
                "inputs": [
                    {
                        k: v
                        for k, v in args["input"].items()
                        if k != "investigation_role"
                    }
                ]
            },
        )["inputs"][0]
        assert profile["count_1_forensics"]["integer_valued"] is False
        args["provenance_declaration"].update(
            biological_unit="donor_id",
            spatial_count_slot={"table": "measurements", "counts_layer": "counts"},
        )
        admission = _ok(ctx, "register_investigation_input", args)
        artifact = admission["artifact"]
        detail = ctx.artifact(admission["session_id"], artifact["artifact_id"])[
            "detail"
        ]
        info = detail["spatialdata"]
        assert artifact["shape"] == [4, 3] and detail["count_1_verified"] is True
        assert info["n_donors"] == info["n_sections"] == 1
        assert info["arms"] == ["control"] and info["counts_layer"] == "counts"
        assert info["masks"][0]["frames"] == ["atlas"] and info["images"][0]["lazy"]


if __name__ == "__main__":
    _register_native_store(Path(sys.argv[1]))
