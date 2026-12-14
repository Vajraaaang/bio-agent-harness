"""Contradictory H5AD layout declarations on either scientifically consumed matrix."""

from pathlib import Path

import h5py
import pytest

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.methods.spatial import analyze

from ..custody.fixtures import CODEC
from .fixtures import experiment

PATHS = (("counts", "layers/counts"), ("X", "layers/counts"), ("X", "X"))


@pytest.mark.parametrize("layer,path", PATHS)
@pytest.mark.parametrize(
    "attrs",
    [
        {"encoding-type": "csc_matrix", "shape": (51, 72)},
        {"encoding-type": "csr_matrix"},
        {"shape": (2, 4)},
        {"shape": (4.0, 2.0)},
        {"shape": (4, 2, 1)},
        {"encoding-version": "0.1.0"},
        {"encoding-type": ["array"]},
    ],
)
def test_inconsistent_dense(
    tmp_path: Path, layer: str, path: str, attrs: dict[str, object]
) -> None:
    def invalid(root: h5py.File) -> None:
        root[path].attrs.update(attrs)

    live = experiment(tmp_path, layer=layer, mutate=invalid)
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        analyze(CODEC, live, live.key)


@pytest.mark.parametrize("layer,path", PATHS)
@pytest.mark.parametrize("child", ["", "/data", "/indices", "/indptr"])
def test_inconsistent_csr(tmp_path: Path, layer: str, path: str, child: str) -> None:
    def invalid(root: h5py.File) -> None:
        root[path + child].attrs["encoding-version"] = "12.0.0"

    live = experiment(tmp_path, layer=layer, sparse=True, mutate=invalid)
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        analyze(CODEC, live, live.key)


@pytest.mark.parametrize("layer", ["X", "counts"])
@pytest.mark.parametrize("sparse", [True, False])
@pytest.mark.parametrize("explicit", [True, False])
def test_matching_or_optional_metadata(
    tmp_path: Path, layer: str, sparse: bool, explicit: bool
) -> None:
    def declarations(root: h5py.File) -> None:
        if not explicit:
            return
        for path in ("X", "layers/counts"):
            obj = root[path]
            if sparse:
                obj.attrs["encoding-version"] = "0.1.0"
                arrays = tuple(obj[k] for k in ("data", "indices", "indptr"))
            else:
                arrays = (obj,)
            for item in arrays:
                item.attrs.update(
                    {"encoding-type": "array", "encoding-version": "0.2.0", "shape": item.shape}
                )

    live = experiment(tmp_path, layer=layer, sparse=sparse, mutate=declarations)
    result = analyze(CODEC, live, live.key).report
    assert result.layer == layer and result.frames[0].included == 4


@pytest.mark.parametrize("path", ["obsm/spatial", "obs/donor", "obs/coordinate_frame"])
def test_spatial_axis_declarations(tmp_path: Path, path: str) -> None:
    def inconsistent(root: h5py.File) -> None:
        root[path].attrs["shape"] = (7,)

    live = experiment(tmp_path, mutate=inconsistent)
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        analyze(CODEC, live, live.key)


@pytest.mark.parametrize("name", ["encoding-type", "shape", "encoding-version"])
def test_single_correct_dense_attribute(tmp_path: Path, name: str) -> None:
    def matching(root: h5py.File) -> None:
        for path in ("layers/counts", "X"):
            root[path].attrs[name] = {
                "encoding-type": "array",
                "shape": (4, 2),
                "encoding-version": "0.2.0",
            }[name]

    live = experiment(tmp_path, layer="X", mutate=matching)
    assert analyze(CODEC, live, live.key).report.spot_count == 4


@pytest.mark.parametrize("layer", ["counts", "X"])
@pytest.mark.parametrize("axis", ["obs", "var"])
@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("trap", ["shape", "type", "version", "absent", "matching"])
def test_identity_index_layout(
    tmp_path: Path, layer: str, axis: str, custom: bool, trap: str
) -> None:
    def index(root: h5py.File) -> None:
        group = root[axis]
        name = "_index"
        if custom:
            name = "spot_key" if axis == "obs" else "gene_key"
            group.move("_index", name)
            group.attrs["_index"] = name
            # An unused conventional column cannot substitute for the named axis.
            group.create_dataset("_index", data=["decoy"])
        column = group[name]
        if trap == "matching":
            column.attrs.update(
                {
                    "encoding-type": "string-array",
                    "encoding-version": "0.2.0",
                    "shape": column.shape,
                }
            )
        elif trap == "shape":
            column.attrs["shape"] = (7,)
        elif trap == "type":
            column.attrs["encoding-type"] = "array"
        elif trap == "version":
            column.attrs["encoding-version"] = "0.1.0"

    live = experiment(tmp_path, layer=layer, mutate=index)
    if trap in ("matching", "absent"):
        report = analyze(CODEC, live, live.key).report
        assert report.features == ("a", "b") and report.feature_columns == (1, 0)
        assert [s.key for s in report.frames[0].spots] == [f"L0:{j}" for j in range(4)]
    else:
        with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
            analyze(CODEC, live, live.key)
