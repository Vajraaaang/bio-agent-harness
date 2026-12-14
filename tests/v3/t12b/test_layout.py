"""Contradictory H5AD layout declarations on either scientifically consumed matrix."""

from io import BytesIO
from pathlib import Path

import h5py
import pytest

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.methods.spatial import analyze
from devharness.bio.methods.spatial.measurement import matrix_layout
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import RejectedIntake, experiment

INVALID_ENCODINGS = (
    {"encoding-type": "csc_matrix", "shape": (51, 72)},
    {"encoding-type": "csr_matrix"},
    {"encoding-type": ["array"]},
)
PATHS = (("counts", "layers/counts"), ("X", "layers/counts"), ("X", "X"))


@pytest.mark.parametrize("layer,path", PATHS)
@pytest.mark.parametrize(
    "attrs",
    [
        *INVALID_ENCODINGS[:2],
        {"shape": (2, 4)},
        {"shape": (4.0, 2.0)},
        {"shape": (4, 2, 1)},
        {"encoding-version": "0.1.0"},
        INVALID_ENCODINGS[2],
    ],
)
def test_inconsistent_dense(
    tmp_path: Path, layer: str, path: str, attrs: dict[str, object]
) -> None:
    def invalid(root: h5py.File) -> None:
        root[path].attrs.update(attrs)

    if path == "layers/counts" and "encoding-type" in attrs:
        # Both layer choices require an accepted raw root. No spatial analysis can start.
        with pytest.raises(RejectedIntake, match="^INVALID_SCHEMA$") as refusal:
            experiment(tmp_path, layer=layer, mutate=invalid)
        host = refusal.value.host
        ((revision, receipt),) = host.api.history()
        plan, proof = host.api.historical(revision)
        assert revision == 1 and receipt.refusal == proof.refusal == "INVALID_SCHEMA"
        assert proof.version == "measurement.proof/4" and receipt.proof == proof.digest()
        assert not proof.signed_sources and not proof.audits
        assert host.store.eligibility is None and not list(host.api.incidents())
        before = host.store.prefix()
        with (
            pytest.raises(Refusal, match="^INPUT_MISMATCH$"),
            host.api.pages(revision, plan.encode()),
        ):
            pytest.fail("refused inventory exposed computational pages")
        with (
            pytest.raises(Refusal, match="^COUNT_ANCESTRY$"),
            host.api.session(revision, plan.digest(), expected_proof=receipt.proof),
        ):
            pytest.fail("refused proof authorized a computation")
        assert host.store.prefix() == before
        return

    live = experiment(tmp_path, layer=layer, mutate=invalid)
    with pytest.raises(DesignRefusal, match="^INPUT_MISMATCH$"):
        analyze(CODEC, live, live.key)


@pytest.mark.parametrize("attrs", INVALID_ENCODINGS)
def test_spatial_layout_rejects_invalid_dense_encoding(attrs: dict[str, object]) -> None:
    # Exercise the spatial check in isolation without fabricating an admission.
    with h5py.File(BytesIO(), "w") as root:
        counts = root.create_dataset("layers/counts", shape=(4, 2), dtype="u8")
        matrix_layout(counts, (4, 2))
        counts.attrs.update(attrs)
        with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
            matrix_layout(counts, (4, 2))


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
