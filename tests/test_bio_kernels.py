"""Milestone 1 biological kernel, scaling, statistical validity, and PlotSpecV2 tests."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import scipy.sparse as sp
from shapely.geometry import Polygon

from devharness.bio.calibration import load_calibration_manifest, lookup_calibration_status
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.countsplit import FoldDiagnostics, run_nb_countsplit
from devharness.bio.kernels.meta_analysis import meta_analyze_genes, pool_effects
from devharness.bio.kernels.nb_irls import DenseDesign, fit_statsmodels_nb
from devharness.bio.kernels.pathways_network import (
    network_design_diagnostics,
    ora_enrichment,
    pathway_ulm_activity,
)
from devharness.bio.kernels.scrna_annotation import fit_reference_classifier
from devharness.bio.kernels.scrna_ccc import run_scrna_ccc
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.kernels.spatial import (
    analyze_compositional_domains,
    build_tissue_graph,
    require_cell2location_available,
    run_sparse_spatial_svg,
)
from devharness.bio.storage import ChunkedExpressionStore
from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import (
    EpistemicPlotHeader,
    PlotSpecV2,
    compute_kde_violin_profiles,
)


def test_calibration_manifest_loaded_and_verified() -> None:
    manifest = load_calibration_manifest()
    assert manifest is not None
    assert (
        lookup_calibration_status(
            kernel_id="bulk_de",
            design_regime="two_arm_independent_counts",
        )
        == "calibrated_L2"
    )
    assert (
        lookup_calibration_status(
            kernel_id="scrna_pseudobulk_dreamlet",
            design_regime="two_arm_donor_pseudobulk",
        )
        == "calibrated_L2"
    )
    for entry in manifest.entries:
        assert entry.null_fpr <= 0.08
        assert entry.empirical_fdr <= 0.12
        assert entry.empirical_power >= 0.70


def test_10k_by_20k_scrna_countsplit_and_pseudobulk_complete_separation() -> None:
    rng = np.random.default_rng(101)
    n_cells, n_genes = 10_000, 20_000
    # Construct ultra-sparse 10k x 20k CSR integer matrix (~30 nonzeros/cell) cleanly in RAM
    indptr = np.arange(0, (n_cells + 1) * 30, 30, dtype=np.int32)
    indices = rng.integers(0, n_genes, size=n_cells * 30, dtype=np.int32)
    data = rng.poisson(2.5, size=n_cells * 30).astype(np.float32) + 1.0
    csr = sp.csr_matrix((data, indices, indptr), shape=(n_cells, n_genes))
    csr.sum_duplicates()

    theta = np.full(n_genes, 12.0, dtype=float)
    f_train, f_test, summary = run_nb_countsplit([csr], theta, fraction=0.5, seed=9)
    assert f_train.shape == (n_cells, n_genes)
    assert f_test.shape == (n_cells, n_genes)
    assert summary["conservation_verified"] is True
    diag = FoldDiagnostics(expected_fraction=0.5)
    diag.observe_block(csr, f_train, f_test, theta)
    fold_check = diag.verify()
    assert fold_check["conservation_verified"] is True

    # Multi-cell-type donor pseudobulk with complete-separation marker (zero in ctrl, high in stim)
    with tempfile.TemporaryDirectory(prefix="dh_pb_") as tmpdir:
        h5_path = Path(tmpdir) / "pb_sep.h5ad"
        n_pb_cells = 120
        n_pb_genes = 24
        donors = [f"D{i % 6}" for i in range(n_pb_cells)]
        arms = ["ctrl" if (i % 6) < 3 else "stim" for i in range(n_pb_cells)]
        ctypes = ["Myeloid" if (i // 6) % 2 == 0 else "Tcell" for i in range(n_pb_cells)]
        mat = rng.poisson(15.0, size=(n_pb_cells, n_pb_genes)).astype(np.int64)
        for row_idx, (arm, ctype) in enumerate(zip(arms, ctypes, strict=True)):
            if ctype == "Myeloid":
                mat[row_idx, 0] = 0 if arm == "ctrl" else 40
        adata = ad.AnnData(X=sp.csr_matrix(mat.astype(np.float32)))
        adata.var_names = [f"GENE{g:03d}" for g in range(n_pb_genes)]
        adata.obs = pd.DataFrame(
            {"donor_id": donors, "arm": arms, "cell_type": ctypes},
            index=[f"c{i}" for i in range(n_pb_cells)],
        )
        adata.write_h5ad(h5_path)

        pb_res = run_scrna_pseudobulk_dreamlet(
            h5_path,
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            cell_type_column="cell_type",
            target_cell_type="Myeloid",
            compute_lodo=True,
        )
        gene0 = next(r for r in pb_res["rows"] if r["feature_id"] == "GENE000")
        assert gene0["status"] == "estimated" and gene0["se"] is None
        assert math.isfinite(float(gene0["effect"])) and float(gene0["effect"]) > 5.0
        assert math.isfinite(float(gene0["p_value"]))
        assert float(gene0["p_value"]) < 0.01
        assert len(pb_res["lodo_fits"]) == 6


def test_4k_by_20k_spatial_svg_concave_mask_clr_and_cell2location() -> None:
    rng = np.random.default_rng(77)
    n_spots, n_genes = 4_000, 20_000
    # Two spatial tissue sections with concave polygon notches
    coords_a = rng.uniform(0.0, 10.0, size=(2000, 2))
    coords_b = rng.uniform(50.0, 60.0, size=(2000, 2))
    coords = np.vstack([coords_a, coords_b])
    sections = ["S1"] * 2000 + ["S2"] * 2000

    concave_s1 = Polygon([(0, 0), (10, 0), (10, 10), (6, 10), (6, 4), (4, 4), (4, 10), (0, 10)])
    graph = build_tissue_graph(
        coords,
        sections,
        polygons_by_section={"S1": concave_s1},
        mode="knn",
        k_neighbors=4,
    )
    assert graph.shape == (n_spots, n_spots)
    # Zero cross-section edges
    assert graph[:2000, 2000:].nnz == 0

    # Sparse 4k x 20k spots matrix with one strongly spatially patterned gene (gene 0)
    indptr = np.arange(0, (n_spots + 1) * 14, 14, dtype=np.int32)
    indices = rng.integers(0, n_genes - 1, size=n_spots * 14, dtype=np.int32)
    data = rng.poisson(2.0, size=n_spots * 14).astype(np.float32) + 1.0
    rest_csr = sp.csr_matrix((data, indices, indptr), shape=(n_spots, n_genes - 1))
    g0_vals = ((coords[:, 0] > 5.0) & (coords[:, 0] <= 10.0)).astype(np.float32) * 8.0
    csr = sp.hstack([sp.csr_matrix(g0_vals[:, None]), rest_csr], format="csr")

    svg_res = run_sparse_spatial_svg(csr, graph, [f"G{i}" for i in range(n_genes)])
    assert svg_res["n_spots"] == 4_000
    assert any(r["status"] == "estimated" and r["q_value"] is not None for r in svg_res["rows"])

    # CLR domain composition test
    dom_counts = pd.DataFrame(
        {
            "NicheA": [50, 48, 52, 10, 12, 8],
            "NicheB": [10, 12, 8, 50, 48, 52],
            "NicheC": [20, 20, 20, 20, 20, 20],
        },
        index=[f"D{i}" for i in range(6)],
    )
    arms = pd.Series(["ctrl"] * 3 + ["stim"] * 3, index=dom_counts.index)
    clr = analyze_compositional_domains(dom_counts, arms, numerator="stim", denominator="ctrl")
    assert clr["method"] == "donor_clr_welch"
    assert len(clr["rows"]) == 3

    with pytest.raises(RuntimeError, match="cell2location|missing"):
        require_cell2location_available()


def test_meta_analysis_k3_hksj_and_nb_irls_edge_cases() -> None:
    # k=3 modified HKSJ (Röver-Knapp-Friede) keeps SE >= FE unscaled SE (scale = max(1, scale))
    pooled = pool_effects([0.5, 0.52, 0.51], [0.4, 0.4, 0.4], method="REML")
    assert pooled["interval_method"] == "modified_HKSJ"
    fe_se = math.sqrt(1.0 / (3.0 / (0.4**2)))
    assert pooled["se"] >= fe_se - 1e-9
    assert math.isfinite(float(pooled["p_value"]))

    # Failed genes still included in BH m denominator
    studies = [
        {"G1": (1.5, 0.2), "G2": (0.2, 0.4)},
        {"G1": (1.4, 0.2), "G2": (0.1, 0.4)},
        {"G1": (1.6, 0.2)},  # G2 missing -> insufficient studies if min=3, or present only in 2
    ]
    rows = meta_analyze_genes(studies, gene_universe=["G1", "G2", "G_FAIL"])
    by_id = {r["feature_id"]: r for r in rows}
    assert by_id["G_FAIL"]["status"] == "failed" and by_id["G_FAIL"]["q_value"] is None
    g1_p = float(by_id["G1"]["p_value"])
    g1_q = float(by_id["G1"]["q_value"])
    assert g1_q >= g1_p

    # nb_irls edge cases: alpha=1e-8 and df_num==0
    design = DenseDesign(np.array([[1.0, 0.0], [1.0, 0.0], [1.0, 1.0], [1.0, 1.0]]))
    counts = np.array([[10.0, 12.0, 40.0, 45.0]])
    batch = fit_statsmodels_nb(design, counts, np.array([1e-8]), np.zeros(4))
    assert bool(batch.converged[0]) is True
    zero_contrast = batch[0].f_test(np.array([0.0, 0.0]))
    assert zero_contrast.df_num == 0 and zero_contrast.pvalue == 1.0


def test_bulk_de_modes_ccc_annotation_pathways_and_plotspec2() -> None:
    rng = np.random.default_rng(123)
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(60, 8))
    counts[:8, 4:] *= 3
    genes = [f"GENE{i:03d}" for i in range(60)]
    meta = pd.DataFrame({"donor_id": [f"D{i}" for i in range(8)], "arm": [0, 0, 0, 0, 1, 1, 1, 1]})

    # 1) Standard NB-IRLS + PyDESeq2 + tximport 2D offsets + Gaussian continuous OLS
    res_nb = run_bulk_de(counts, genes, meta, formula="~ arm", target_term="arm")
    res_deseq = run_bulk_de(
        counts, genes, meta, formula="~ arm", target_term="arm", use_pydeseq2=True
    )
    eff_len = rng.uniform(500.0, 2000.0, size=counts.shape)
    res_tx = run_bulk_de(
        counts,
        genes,
        meta,
        formula="~ arm",
        target_term="arm",
        measurement_class="length_scaled_expected_counts",
        effective_lengths=eff_len,
    )
    res_cont = run_bulk_de(
        np.log2(counts + 1.0),
        genes,
        meta,
        formula="~ arm",
        target_term="arm",
        measurement_class="continuous_normalized",
    )
    assert res_nb["model"] == "negative_binomial_irls_lrt"
    assert res_deseq["fit_type"] in {"parametric", "mean_fallback"}
    assert res_tx["normalization"] == "tximport_2d_rle_offset"
    assert res_cont["model"] == "gaussian_ols"

    # 2) scRNA CCC + single-fit annotation
    with tempfile.TemporaryDirectory(prefix="dh_ccc_") as tmpdir:
        tmp = Path(tmpdir)
        ccc_path = tmp / "ccc.h5ad"
        obs_df = pd.DataFrame(
            {
                "donor_id": [f"D{i % 6}" for i in range(60)],
                "cell_type": ["Sender" if (i // 6) % 2 == 0 else "Receiver" for i in range(60)],
                "arm": ["ctrl" if (i % 6) < 3 else "stim" for i in range(60)],
            },
            index=[f"cell{i}" for i in range(60)],
        )
        expr = rng.poisson(4.0, size=(60, 6)).astype(np.float32)
        ad_ccc = ad.AnnData(X=sp.csr_matrix(expr), obs=obs_df)
        ad_ccc.var_names = ["LIG1", "REC1", "LIG2", "REC2", "G5", "G6"]
        ad_ccc.write_h5ad(ccc_path)
        ccc = run_scrna_ccc(
            ccc_path,
            [("LIG1", "REC1"), ("LIG2", "REC2")],
            cell_type_column="cell_type",
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            min_cells_per_donor_type=2,
        )
        assert ccc["normalization_applied"] == "library_size_log1p"
        assert len(ccc["rows"]) >= 2

        # Reference classifier fits once outside donor loop
        ref_x = np.vstack([rng.normal(-2.0, 0.5, size=(30, 8)), rng.normal(2.0, 0.5, size=(30, 8))])
        clf = fit_reference_classifier(ref_x, ["TypeA"] * 30 + ["TypeB"] * 30)
        assert clf.fit_count == 1
        pred = clf.predict_query(ref_x[:10], [f"D{i % 3}" for i in range(10)])
        assert clf.fit_count == 1 and len(pred["predictions"]) == 10

        # Pathways ORA + QR/SVD ULM
        ora = ora_enrichment(
            {"G0", "G1", "G2"},
            {f"G{i}" for i in range(50)},
            {"PathA": {"G0", "G1", "G2", "G3"}},
        )
        assert len(ora) == 1 and ora[0]["p_value"] < 0.01
        ulm = pathway_ulm_activity(
            np.array([3.5, 3.2, 2.8, -0.1, 0.0, 0.1]),
            ["G0", "G1", "G2", "G3", "G4", "G5"],
            {"TF1": {"G0": 1.0, "G1": 1.0, "G2": 1.0}},
        )
        assert ulm[0]["activity_score"] > 0
        net_diag = network_design_diagnostics(np.eye(4))
        assert net_diag["rank"] == 4

        # PlotSpecV2 KDE violins + deterministic PNG/SVG export
        df_plot = pd.DataFrame(
            {
                "group": ["ctrl"] * 25 + ["stim"] * 25,
                "expr": np.concatenate([rng.normal(1.0, 0.4, 25), rng.normal(3.0, 0.5, 25)]),
            }
        )
        profiles = compute_kde_violin_profiles(df_plot, group_col="group", value_col="expr")
        assert len(profiles) == 2 and all(len(p.density) == 64 for p in profiles)

        pq_file = tmp / "volcano.parquet"
        vol_df = pd.DataFrame(
            {
                "feature_id": ["TP53", "BRCA1", "GAPDH"],
                "effect": [2.2, -1.8, 0.1],
                "q_value": [0.001, 0.004, 0.8],
            }
        )
        pq.write_table(pa.Table.from_pandas(vol_df), pq_file)
        spec = PlotSpecV2(
            plot_id="plt-volcano",
            chart_type="volcano",
            title="Test Volcano",
            data_artifact_sha256="c" * 64,
            x_field="effect",
            y_field="q_value",
            feature_field="feature_id",
            epistemic_header=EpistemicPlotHeader(
                evidence_level="L2",
                epistemic_status="confirmatory",
                biological_unit_count=8,
                observation_count=8,
                tested_universe_size=3,
            ),
        )
        svg_out = tmp / "volcano.svg"
        png_out = tmp / "volcano.png"
        exp = export_publication_figure(spec, output_path=png_out, fmt="png", data=pq_file, dpi=300)
        exp_svg = export_publication_figure(spec, output_path=svg_out, fmt="svg", data=pq_file)
        from PIL import Image

        with Image.open(png_out) as img:
            width_px, height_px = img.size
        assert png_out.exists() and width_px >= 640 and height_px >= 480
        assert svg_out.exists() and Path(exp["sidecar_path"]).exists()
        assert Path(exp_svg["sidecar_path"]).exists()

        # Verify ChunkedExpressionStore reads the parquet cleanly
        store = ChunkedExpressionStore(pq_file)
        assert store.format == "parquet"
