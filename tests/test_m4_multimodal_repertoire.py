"""Synthetic MuData tests exercise measured ancestry and donor-level Scirpy."""

import hashlib
import json
import shutil

import h5py
import numpy as np
import pandas as pd
import pytest
from anndata import AnnData
from scipy import sparse

from rna_kernels import multimodal_repertoire as mm


def fixture(tmp, names, fmt="h5mu", n_donors=8):
    mu = pytest.importorskip("mudata")
    rng = np.random.default_rng(40)
    n_obs = n_donors * 8
    cells = pd.Index([f"c{i}" for i in range(n_obs)])
    mods = {}
    sources = {}
    records = {}
    for name in names:
        features = pd.Index([f"{name}{i}" for i in range(12)])
        values = sparse.csr_matrix(rng.poisson(2, (n_obs, 12)).astype("int64"))
        data = AnnData(
            values, obs=pd.DataFrame(index=cells), var=pd.DataFrame(index=features)
        )
        if name == "airr":
            data.obs["donor_id"] = [f"d{i // 8}" for i in range(n_obs)]
            data.obs["arm"] = ["A" if i < n_obs // 2 else "B" for i in range(n_obs)]
            data.obs["clone_id"] = [
                f"clone{i % 8}" if i < n_obs // 2 else "clone0" for i in range(n_obs)
            ]
        else:
            nodes = {}
            for slot in ("first", "second"):
                measured = sparse.csr_matrix(rng.poisson(2, (n_obs, 12)))
                acquired = AnnData(
                    measured,
                    obs=pd.DataFrame(index=cells),
                    var=pd.DataFrame(index=features),
                )
                port = f"raw_{name}_{slot}"
                path = tmp / (port + ".h5ad")
                acquired.write_h5ad(path)
                sources[port] = path
                nodes[slot] = {
                    "kind": "raw",
                    "source_port": port,
                    "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "sha256": mm.count_slot_sha256(name, cells, features, measured),
                }
                data.layers[slot] = measured
            data.X = data.layers["first"] + data.layers["second"]
            nodes["X"] = {"kind": "sum", "parents": ["first", "second"]}
            records[name] = {"root": "X", "nodes": nodes}
        mods[name] = data
    data = mu.MuData(mods)
    data.obs["capture_id"] = "capture"
    path = tmp / ("input." + fmt)
    if fmt == "h5mu":
        data.write_h5mu(path)
    else:
        data.write_zarr(path)
    ancestry = tmp / "ancestry.json"
    ancestry.write_text(json.dumps({"modalities": records}))
    return {"mudata": path, "ancestry": ancestry, **sources}


@pytest.mark.parametrize("fmt", ["h5mu", "zarr"])
def test_separate_offsets(tmp_path, fmt):
    inputs = fixture(tmp_path, ("rna", "prot"), fmt)
    out = tmp_path / "out"
    result = mm.execute("multimodal_integration", inputs, {}, out)
    assert result["status"] == "deferred"
    assert result["deferred_reason"] == "cuda_unavailable_cpu_not_enabled"
    offsets = pd.read_csv(out / "modality-offsets.tsv", sep="\t")
    assert set(offsets) == {"cell_id", "rna", "prot"}
    for modality in ("rna", "prot"):
        depth = np.zeros(len(offsets))
        for slot in ("first", "second"):
            with h5py.File(inputs[f"raw_{modality}_{slot}"]) as acquired:
                depth += np.asarray(mm.read_elem(acquired["X"]).sum(axis=1)).ravel()
        np.testing.assert_allclose(offsets[modality], np.log(depth))
    assert not np.allclose(offsets.rna, offsets.prot)
    assert not (out / "latent.tsv").exists()


@pytest.mark.parametrize("bad", ["ancestor", "missing", "hash", "cycle", "sum"])
def test_count_ancestry_refusals(tmp_path, bad):
    inputs = fixture(tmp_path, ("rna", "prot"))
    manifest = json.loads(inputs["ancestry"].read_bytes())
    nodes = manifest["modalities"]["prot"]["nodes"]
    if bad == "ancestor":
        nodes["second"]["kind"] = "rounded"
    elif bad == "missing":
        del manifest["modalities"]["rna"]
    elif bad == "hash":
        nodes["first"]["sha256"] = "0" * 64
    elif bad == "cycle":
        nodes["X"]["parents"] = ["X"]
    else:
        nodes["X"]["parents"] = ["first"]
        del nodes["second"]
    inputs["ancestry"].write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="COUNT-1"):
        mm.execute("multimodal_integration", inputs, {}, tmp_path / "out")


@pytest.mark.parametrize("model,other", [("totalVI", "prot"), ("MultiVI", "atac")])
def test_real_bounded_cpu_model(tmp_path, model, other):
    pytest.importorskip("scvi")
    inputs = fixture(tmp_path, ("rna", other))
    out = tmp_path / "out"
    result = mm.execute(
        "multimodal_integration",
        inputs,
        {"model": model, "allow_cpu": True, "max_epochs": 1},
        out,
    )
    assert result["representation"] == "R4" and not result["count_inference_allowed"]
    assert result["clinical_release_allowed"] is False
    table = pd.read_csv(out / "latent.tsv", sep="\t", index_col="cell_id")
    assert len(table) == 64 and np.isfinite(table).all().all()


@pytest.mark.parametrize("n,lodo", [(2, 0), (6, 0), (8, 8)])
def test_real_scirpy_donor_replication(tmp_path, n, lodo):
    pytest.importorskip("scirpy")
    inputs = fixture(tmp_path, ("airr",), n_donors=n)
    result = mm.execute(
        "repertoire_expansion",
        {"mudata": inputs["mudata"]},
        {"contrast": ["A", "B"], "lodo": True},
        tmp_path / "out",
    )
    assert result["donors_per_arm"] == {"A": n // 2, "B": n // 2}
    assert len(result["lodo"]) == lodo
    if n == 2:
        assert "p_value" not in result and result["claim_ceiling"] == "E2"
    else:
        assert result["target_minus_reference"] == 1
        assert 0 < result["p_value"] == result["q_value"] <= 1


@pytest.mark.parametrize("fmt", ["h5mu", "zarr"])
def test_requires_physical_raw_acquisitions(tmp_path, fmt):
    inputs = fixture(tmp_path, ("rna", "prot"), fmt)
    inputs.pop("raw_rna_first")
    with pytest.raises(ValueError, match="COUNT-1 acquisition port"):
        mm.execute("multimodal_integration", inputs, {}, tmp_path / "out")
    assert not (tmp_path / "out" / "modality-offsets.tsv").exists()


@pytest.mark.parametrize(
    "problem",
    [
        "source_sha",
        "swapped_values",
        "axes",
        "log1p",
        "rounded",
        "unknown",
        "unknown_provenance",
        "uns_normalized",
        "reused",
    ],
)
def test_independent_raw_source_evidence(tmp_path, problem):
    inputs = fixture(tmp_path, ("rna", "prot"))
    manifest = json.loads(inputs["ancestry"].read_bytes())
    nodes = manifest["modalities"]["rna"]["nodes"]
    first = inputs["raw_rna_first"]
    if problem == "source_sha":
        nodes["first"]["source_sha256"] = "0" * 64
    elif problem == "swapped_values":
        shutil.copyfile(inputs["raw_rna_second"], first)
    elif problem == "reused":
        nodes["second"]["source_port"] = "raw_rna_first"
    else:
        with h5py.File(first, "r+") as acquired:
            if problem == "axes":
                index = acquired["obs"]["_index"]
                index[0], index[1] = index[1], index[0]
            elif problem == "log1p":
                acquired["uns"].create_group("log1p")
            elif problem == "unknown_provenance":
                acquired["uns"]["count_provenance"] = "none"
            elif problem == "uns_normalized":
                acquired["uns"]["normalized"] = True
            else:
                acquired["X"].attrs["transformation"] = problem
    if problem != "source_sha":
        nodes["first"]["source_sha256"] = hashlib.sha256(first.read_bytes()).hexdigest()
    inputs["ancestry"].write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="COUNT-1"):
        mm.execute("multimodal_integration", inputs, {}, tmp_path / "out")


def test_count_preserving_sum_rejects_overlapping_ancestry(tmp_path):
    inputs = fixture(tmp_path, ("rna", "prot"))
    manifest = json.loads(inputs["ancestry"].read_bytes())
    nodes = manifest["modalities"]["rna"]["nodes"]
    nodes["intermediate"] = {"kind": "sum", "parents": ["first", "second"]}
    nodes["X"]["parents"] = ["intermediate", "first"]
    inputs["ancestry"].write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="overlapping COUNT-1"):
        mm.execute("multimodal_integration", inputs, {}, tmp_path / "out")


def test_distinct_files_cannot_repeat_one_acquired_matrix(tmp_path):
    inputs = fixture(tmp_path, ("rna", "prot"))
    manifest = json.loads(inputs["ancestry"].read_bytes())
    nodes = manifest["modalities"]["rna"]["nodes"]
    first = inputs["raw_rna_first"]
    second = inputs["raw_rna_second"]
    shutil.copyfile(first, second)
    with h5py.File(second, "r+") as acquired:
        acquired.attrs["description"] = "same counts repackaged"
    nodes["second"]["source_sha256"] = hashlib.sha256(second.read_bytes()).hexdigest()
    nodes["second"]["sha256"] = nodes["first"]["sha256"]
    inputs["ancestry"].write_text(json.dumps(manifest))
    with h5py.File(inputs["mudata"], "r+") as store:
        layers = store["mod/rna/layers"]
        del layers["second"]
        layers.copy("first", "second")
    with pytest.raises(ValueError, match="duplicated COUNT-1"):
        mm.execute("multimodal_integration", inputs, {}, tmp_path / "out")


@pytest.mark.parametrize("fmt", ["h5mu", "zarr"])
def test_transformed_derived_layer_metadata_is_refused(tmp_path, fmt):
    inputs = fixture(tmp_path, ("rna", "atac"), fmt)
    if fmt == "h5mu":
        with h5py.File(inputs["mudata"], "r+") as f:
            f["mod/atac/layers/first"].attrs["representation"] = "normalized_expression"
    else:
        import zarr

        z = zarr.open_group(str(inputs["mudata"]), mode="r+")
        z["mod/atac/layers/first"].attrs["representation"] = "normalized_expression"
    with pytest.raises(ValueError, match="COUNT-1 processing history"):
        mm.execute(
            "multimodal_integration", inputs, {"model": "MultiVI"}, tmp_path / "out"
        )
