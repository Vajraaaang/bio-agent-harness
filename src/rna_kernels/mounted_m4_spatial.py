"""Isolated B8 worker. Only the frozen table and shape projection are mounted."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
from scipy import sparse
from scipy.io import mmwrite

from rna_kernels.spatial_domains_deconv import (
    run_spatial_domains_deconv,
    spatial_replication,
)
from rna_kernels.spatial_graphs import build_tissue_graph
from rna_kernels.spatial_io import (
    _mounted_count_admission,
    read_spatial_inputs,
    stage_spatialdata,
)
from rna_kernels.spatial_svg import run_spatial_svg


def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _reference(source, dest):
    import anndata

    data = anndata.read_h5ad(source, backed="r")
    try:
        if data.n_obs > 500_000 or data.n_vars > 100_000:
            raise ValueError("reference dimensions exceed worker limits")
        dest.mkdir()
        matrix = data.X
        if hasattr(matrix, "to_memory"):
            if matrix.group["data"].size > 25_000_000:
                raise ValueError("reference sparse matrix exceeds worker limits")
            counts = matrix.to_memory()
        else:
            if data.n_obs * data.n_vars > 25_000_000:
                raise ValueError("dense reference exceeds worker limits")
            counts = sparse.csr_matrix(matrix[:])
        pq.write_table(
            pa.table(
                {
                    "cell_id": data.obs_names.tolist(),
                    "cell_type": data.obs["cell_type"].tolist(),
                }
            ),
            dest / "cells.parquet",
        )
        pq.write_table(
            pa.table({"gene_id": data.var_names.tolist()}), dest / "genes.parquet"
        )
        from rna_kernels.spatial_io import _counts

        mmwrite(dest / "counts.mtx", _counts(counts, data.shape).T, symmetry="general")
    finally:
        data.file.close()


def run_mounted_spatial(inputs, outputs, request_sha):
    request_path = inputs / "request.json"
    if _sha(request_path) != request_sha or any(outputs.iterdir()):
        raise ValueError("spatial request identity mismatch")
    req = json.loads(request_path.read_bytes())
    files = {
        p.relative_to(inputs).as_posix(): _sha(p)
        for p in inputs.rglob("*")
        if p.is_file() and p != request_path
    }
    if files != req["files"]:
        raise ValueError("spatial input projection mismatch")
    params = dict(req["parameters"])
    selection = {
        k: params.pop(k)
        for k in ("table", "mask_element", "coordinate_frame", "coordinate_units")
    }
    selection["counts_layer"] = params.pop("counts_layer", "X")
    comparative = params.pop("comparative", False)
    name = req["operation"]
    with TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        stage = stage_spatialdata(inputs / "store", scratch / "stage", **selection)
        spots, _, _, masks = read_spatial_inputs(stage)
        replication = spatial_replication(spots)
        if comparative and not replication["group_comparison_eligible"]:
            raise ValueError("insufficient independent donors per arm")
        if name == "spatial_tissue_graph":
            adjacency, distances, diag = build_tissue_graph(
                spots, masks, backend="squidpy", **params
            )
            edges = sparse.triu(adjacency, k=1).tocoo()
            lengths = distances[edges.row, edges.col]
            import numpy as np

            pq.write_table(
                pa.table(
                    {
                        "source": [spots[i]["spot_id"] for i in edges.row],
                        "target": [spots[j]["spot_id"] for j in edges.col],
                        "distance": np.asarray(lengths).reshape(-1)
                        if edges.nnz
                        else [],
                    }
                ),
                outputs / "edges.parquet",
            )
            pq.write_table(
                pa.table({"spot_id": [s["spot_id"] for s in spots]}),
                outputs / "spots.parquet",
            )
            result = {"status": "completed", "diagnostics": diag}
        elif name == "spatial_svg":
            result = run_spatial_svg(
                stage,
                admission=_mounted_count_admission(stage, req["count_ancestry"], None),
                **params,
            )
        else:
            method = {
                "spatial_banksy": "banksy",
                "spatial_deconvolution": "auto",
                "spatial_giotto": "giotto",
            }[name]
            reference = None
            if name == "spatial_deconvolution":
                method = params.pop("method", method)
                reference = scratch / "reference"
                _reference(inputs / "reference.h5ad", reference)
            result = run_spatial_domains_deconv(
                stage,
                method=method,
                reference=reference,
                output_dir=outputs if method == "giotto" else None,
                admission=_mounted_count_admission(
                    stage, req["count_ancestry"], reference
                ),
                comparative=comparative,
                run_lodo=replication["n_donors"] >= 4,
                **params,
            )
        if name == "spatial_giotto" and result.get("section_rds"):
            shutil.copyfile(stage / "masks.parquet", outputs / "masks.parquet")
            result["section_rds"] = {
                section: Path(member).name
                for section, member in result["section_rds"].items()
            }
            result["polygon_geometry"] = "masks.parquet"
        result.update(
            replication=replication,
            claim_scope=result.get("claim_scope", "within_section_spatial_pattern"),
            clinical_release_allowed=False,
            count_1_verified=True,
            image_id=req["image_id"],
            source_sha256=req["source_sha256"],
            request_sha256=request_sha,
        )
        (outputs / "result.json").write_text(
            json.dumps(result, allow_nan=False, sort_keys=True)
        )
    hashes = {p.name: _sha(p) for p in outputs.iterdir()}
    (outputs / "summary.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "request_sha256": request_sha,
                "output_sha256": hashes,
            }
        )
    )


if __name__ == "__main__":
    run_mounted_spatial(Path("/inputs"), Path("/outputs"), sys.argv[1])
