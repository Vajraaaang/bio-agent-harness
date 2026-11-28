"""SCENIC+ package-only worker, launched by the mounted pathway adapter."""

import json
import sys
from importlib.metadata import version
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
from scenicplus.enhancer_to_gene import calculate_regions_to_genes_relationships
from scenicplus.grn_builder.gsea_approach import build_grn
from scenicplus.TF_to_gene import calculate_TFs_to_genes_relationships


def run(directory):
    request = json.loads((directory / "request.json").read_text())
    params = request["parameters"]
    expr = pd.DataFrame(
        np.load(directory / "rna.npy", allow_pickle=False), columns=request["genes"]
    )
    peaks = pd.DataFrame(
        np.load(directory / "atac.npy", allow_pickle=False), columns=request["regions"]
    )
    motif = pd.DataFrame(request["motifs"])
    presence = (
        motif.assign(hit=1).pivot(index="region", columns="tf", values="hit").eq(1)
    )
    cistrome = ad.AnnData(presence)
    tf2g = calculate_TFs_to_genes_relationships(
        df_exp_mtx=expr,
        tf_names=list(cistrome.var_names),
        temp_dir=directory,
        method="GBM",
        n_cpu=1,
        seed=params["seed"],
    )
    r2g = calculate_regions_to_genes_relationships(
        df_exp_mtx=expr,
        df_acc_mtx=peaks,
        search_space=pd.DataFrame(request["space"]),
        temp_dir=directory,
        n_cpu=1,
        add_distance=False,
    )
    modules = build_grn(
        tf_to_gene=tf2g,
        region_to_gene=r2g,
        cistromes=cistrome,
        is_extended=False,
        temp_dir=str(directory),
        gsea_n_perm=params["permutations"],
        min_target_genes=params["min_target_genes"],
        n_cpu=1,
        seed=params["seed"],
    )
    rows = sorted(
        (
            {
                "tf": m.transcription_factor,
                "region": str(link[0]),
                "gene": str(link[1]),
                "score": float(link[2]),
                "region_gene_rho": float(link[3]),
                "context": ",".join(sorted(m.context)),
            }
            for m in modules
            for link in m.regions2genes
        ),
        key=lambda r: (r["tf"], r["region"], r["gene"], r["context"]),
    )
    (directory / "fit.json").write_text(
        json.dumps(
            {"package_version": version("scenicplus"), "rows": rows}, allow_nan=False
        )
    )


if __name__ == "__main__":
    run(Path(sys.argv[1]))
