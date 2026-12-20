"""Biological kernel, scaling, statistical validity, and PlotSpecV2 contract tests."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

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
from devharness.custody.canonical import sha256_file


def _assert_retired_export_refused(spec: PlotSpecV2, data: Path, output: Path) -> None:
    for change in (
        {"evidence_level": "L2"},
        {"evidence_level": "L3"},
        {"epistemic_status": "confirmatory"},
    ):
        historical = spec.epistemic_header.model_copy(update=change)
        retired = spec.model_copy(update={"epistemic_header": historical})
        before = set(output.parent.iterdir())
        with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
            export_publication_figure(
                retired,
                output_path=output,
                fmt="png" if output.suffix == ".png" else "svg",
                data=data,
            )
        assert set(output.parent.iterdir()) == before


def test_calibration_manifest_loaded_and_verified() -> None:
    import base64
    import json
    from hashlib import sha256

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    from devharness.bio.calibration import MANIFEST_PATH, verify_calibration_manifest

    raw = MANIFEST_PATH.read_bytes()
    assert (
        sha256(raw).hexdigest()
        == "94b97b54ce7ccecffa73a285a195199d2018828e23669b73677923f96c2dfc38"
    )
    packet = json.loads(raw)
    key = load_pem_public_key(packet.pop("calibrator_public_key_pem").encode())
    assert isinstance(key, Ed25519PublicKey)
    signature = base64.b64decode(packet.pop("signature"), validate=True)
    key.verify(signature, json.dumps(packet, sort_keys=True, separators=(",", ":")).encode())

    manifest = load_calibration_manifest()
    assert manifest is not None
    assert [
        (e.kernel_id, e.design_regime, e.seed, e.n_genes, e.n_donors) for e in manifest.entries
    ] == [
        ("bulk_de", "two_arm_independent_counts", 2026, 160, 10),
        ("scrna_pseudobulk_dreamlet", "two_arm_donor_pseudobulk", 2126, 120, 10),
    ]
    for index, entry in enumerate(manifest.entries):
        assert (
            entry.runtime_digest
            == "1df6181b8f80b083d93160dc4722658e5104f9282bea0724f9540d05a388a627"
        )
        assert entry.calibration_status == "calibrated_L2"
        for source in (None, manifest):
            for digest in (None, entry.runtime_digest, "0" * 64):
                for ack, expected in (
                    (False, "uncalibrated_L1"),
                    (True, "operator_acknowledged_L1"),
                ):
                    assert (
                        lookup_calibration_status(
                            kernel_id=entry.kernel_id,
                            design_regime=entry.design_regime,
                            manifest=source,
                            runtime_digest=digest,
                            operator_acknowledged_l1=ack,
                        )
                        == expected
                    )

        altered = list(manifest.entries)
        altered[index] = entry.model_copy(update={"seed": entry.seed + 1})
        tampered = manifest.model_copy(update={"entries": tuple(altered)})
        with pytest.raises(ValueError, match="Invalid detached Ed25519 signature"):
            verify_calibration_manifest(tampered)
        with pytest.raises(ValueError, match="Invalid detached Ed25519 signature"):
            lookup_calibration_status(
                kernel_id=entry.kernel_id,
                design_regime=entry.design_regime,
                manifest=tampered,
                runtime_digest=entry.runtime_digest,
                operator_acknowledged_l1=True,
            )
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
    f_train, f_test, summary = run_nb_countsplit(
        [csr], theta, fraction=0.5, seed=9, max_abs_cross_fold_corr=None
    )
    assert f_train.shape == (n_cells, n_genes)
    assert f_test.shape == (n_cells, n_genes)
    assert summary["conservation_verified"] is True
    diag = FoldDiagnostics(expected_fraction=0.5)
    diag.observe_block(csr, f_train, f_test, theta)
    fold_check = diag.verify(max_abs_cross_fold_corr=None)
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
    assert res_deseq["fit_type"] in {"parametric", "mean"}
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
            data_artifact_sha256=sha256_file(pq_file),
            x_field="effect",
            y_field="q_value",
            feature_field="feature_id",
            epistemic_header=EpistemicPlotHeader(
                evidence_level="L1",
                epistemic_status="exploratory",
                biological_unit_count=8,
                observation_count=8,
                tested_universe_size=3,
            ),
        )
        _assert_retired_export_refused(spec, pq_file, tmp / "retired.png")
        svg_out = tmp / "volcano.svg"
        png_out = tmp / "volcano.png"
        exp = export_publication_figure(spec, output_path=png_out, fmt="png", data=pq_file, dpi=300)
        exp_svg = export_publication_figure(spec, output_path=svg_out, fmt="svg", data=pq_file)
        import struct

        png_bytes = png_out.read_bytes()
        assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
        width_px, height_px = struct.unpack(">II", png_bytes[16:24])
        assert png_out.exists() and width_px >= 640 and height_px >= 480
        assert svg_out.exists() and Path(exp["sidecar_path"]).exists()
        assert Path(exp_svg["sidecar_path"]).exists()

        # Verify ChunkedExpressionStore reads the parquet cleanly
        store = ChunkedExpressionStore(pq_file)
        assert store.format == "parquet"


def test_phase2_kernel_and_calibration_regressions() -> None:
    import warnings

    from devharness.bio.calibration import CalibrationManifest, verify_calibration_manifest
    from devharness.bio.kernels.rank_sensitivity import (
        prepare_rank_sensitivity,
        run_rank_sensitivity,
    )
    from devharness.bio.kernels.registry import KERNEL_CATALOG
    from devharness.custody.trust import generate_ed25519_keypair, sign_detached

    # 1) Unpinned self-signed calibration manifest MUST be rejected
    priv, pub = generate_ed25519_keypair()
    fake_payload = {
        "schema_version": "devharness.calibration/2",
        "calibrator_key_id": "rogue",
        "entries": [],
    }
    fake_manifest = CalibrationManifest(
        calibrator_key_id="rogue",
        calibrator_public_key_pem=pub,
        entries=(),
        signature=sign_detached(fake_payload, priv),
    )
    with pytest.raises(PermissionError, match="not pinned"):
        verify_calibration_manifest(fake_manifest)

    # 2) bulk_de: strict COUNT-1 integrality refusal, control_genes RLE, and 0 RuntimeWarnings
    rng = np.random.default_rng(7)
    counts = rng.negative_binomial(10.0, 10.0 / 110.0, size=(30, 6)).astype(float)
    counts[0, :4] = 0.0
    counts[0, 4:] = 40.0
    genes = [f"G{i}" for i in range(30)]
    meta = pd.DataFrame(
        {
            "donor_id": [f"D{i}" for i in range(6)],
            "arm": [0, 0, 0, 0, 1, 1],
            "batch": ["B1", "B2"] * 3,
        }
    )
    with pytest.raises(ValueError, match="COUNT-1"):
        run_bulk_de(counts + 0.3, genes, meta, formula="~ arm + batch", target_term="arm")
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        res_ctrl = run_bulk_de(
            counts,
            genes,
            meta,
            formula="~ arm + batch",
            target_term="arm",
            control_genes=genes[20:],
        )
        rt_warns = [w for w in rec if issubclass(w.category, RuntimeWarning)]
        assert not rt_warns
    assert res_ctrl["normalization"] == "spike_in_control_rle"

    # 3) countsplit catches misspecified theta via cross-fold residual correlation by default
    sparse_pois = sp.csr_matrix(rng.poisson(12.0, size=(300, 40)).astype(np.int64))
    wrong_theta = np.full(40, 0.05, dtype=float)
    with pytest.raises(ValueError, match="Misspecified count-split theta"):
        run_nb_countsplit([sparse_pois], wrong_theta, fraction=0.5, seed=3)

    # 4) rank_sensitivity Freedman-Lane re-residualization under covariates & strata
    conds = ["ctrl", "stim"] * 4
    uids = [f"U{i}" for i in range(8)]
    plan = prepare_rank_sensitivity(
        conds,
        uids,
        numerator="stim",
        denominator="ctrl",
        strata=["S1", "S1", "S1", "S1", "S2", "S2", "S2", "S2"],
        covariates=np.array([0.1, 0.2, 0.3, 0.4, 0.1, 0.2, 0.3, 0.4]),
        permutations=49,
        seed=5,
    )
    fl_rows = run_rank_sensitivity(
        plan, rng.normal(0, 1, size=(10, 8)), [f"F{i}" for i in range(10)]
    )
    assert len(fl_rows) == 10 and all(r["status"] == "estimated" for r in fl_rows)

    # 5) spatial alpha-shape concave hull + scrna_ccc dual expression gate & double-norm refusal
    from devharness.bio.kernels.spatial import alpha_shape_polygon

    ring_pts = np.vstack([rng.uniform(0, 10, (40, 2)), rng.uniform(20, 30, (40, 2))])
    poly = alpha_shape_polygon(ring_pts, alpha=0.35)
    assert poly.area > 0.0

    with tempfile.TemporaryDirectory(prefix="dh_ccc2_") as td:
        tdir = Path(td)
        # Receptor missing (all zero REC1) -> filtered by dual expression gate
        obs = pd.DataFrame(
            {
                "donor_id": [f"D{i % 4}" for i in range(40)],
                "cell_type": ["A", "B"] * 20,
                "arm": ["ctrl", "ctrl", "stim", "stim"] * 10,
            },
            index=[f"c{i}" for i in range(40)],
        )
        x_zero_rec = rng.poisson(1.2, size=(40, 10)).astype(np.float32)
        x_zero_rec[:, 1] = 0.0
        p_ccc = tdir / "ccc_zero.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(x_zero_rec),
            obs=obs,
            var=pd.DataFrame(index=["LIG1", "REC1"] + [f"G{i}" for i in range(3, 11)]),
        ).write_h5ad(p_ccc)
        ccc_empty = run_scrna_ccc(
            p_ccc,
            [("LIG1", "REC1")],
            cell_type_column="cell_type",
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            min_cells_per_donor_type=2,
        )
        assert ccc_empty["rows"] == []

        # Log-transformed matrix passed with library_size_log1p -> refused (double-norm guard)
        p_log = tdir / "ccc_log.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(np.log1p(x_zero_rec + 1.0)),
            obs=obs,
            var=pd.DataFrame(index=["LIG1", "REC1"] + [f"G{i}" for i in range(3, 11)]),
        ).write_h5ad(p_log)
        with pytest.raises(ValueError, match="double|already-transformed|COUNT-1"):
            run_scrna_ccc(
                p_log,
                [("LIG1", "REC1")],
                cell_type_column="cell_type",
                condition_column="arm",
                numerator="stim",
                denominator="ctrl",
                unit_column="donor_id",
            )

    # 6) registry has pathways_ulm
    assert "pathways_ulm" in KERNEL_CATALOG


def test_phase3_exporter_all_chart_types_arrow_and_determinism() -> None:
    import json

    import pyarrow as pa
    import pyarrow.ipc as pa_ipc

    from devharness.bio.viz import EpistemicPlotHeader, PlotSpecV2, export_publication_figure
    from devharness.custody.canonical import sha256_file

    with tempfile.TemporaryDirectory(prefix="dh_exp_all_") as tmpdir:
        tmp = Path(tmpdir)
        hdr = EpistemicPlotHeader(
            evidence_level="L1",
            epistemic_status="exploratory",
            biological_unit_count=8,
            observation_count=6,
            tested_universe_size=6,
            n_failed=2,
            subsampling_disclosure="top 50k rows",
            clipping_disclosure="clipped [-4, +4]",
        )
        df_base = pd.DataFrame(
            {
                "feature_id": ["G1", "G2", "G3", "G4"],
                "effect": [2.1, -1.5, 0.3, -0.4],
                "p_value": [1e-4, 2e-3, 0.4, 0.7],
                "q_value": [4e-4, 4e-3, 0.6, 0.8],
                "base_mean": [120.0, 80.0, 45.0, 20.0],
                "se": [0.3, 0.4, 0.5, 0.4],
                "umap_1": [0.1, -1.2, 0.9, -0.3],
                "umap_2": [1.0, -0.5, 0.2, 0.8],
                "x": [10.0, 20.0, 30.0, 40.0],
                "y": [15.0, 25.0, 12.0, 35.0],
                "cluster": ["C1", "C2", "C1", "C2"],
                "group": ["C1", "C2", "C1", "C2"],
                "value": [1.2, 3.4, 1.8, 2.9],
                "mean_expr": [2.0, -1.0, 0.5, 1.5],
                "pct_expressed": [80.0, 40.0, 60.0, 25.0],
            }
        )
        arrow_path = tmp / "plot_data.arrow"
        with pa_ipc.new_file(arrow_path, pa.Table.from_pandas(df_base).schema) as writer:
            writer.write_table(pa.Table.from_pandas(df_base))
        arrow_sha = sha256_file(arrow_path)

        charts: list[Any] = [
            "volcano",
            "ma",
            "violin_kde",
            "umap_scatter",
            "spatial_scatter",
            "dotplot",
            "heatmap",
            "forest_ci",
        ]
        for chart in charts:
            spec = PlotSpecV2(
                plot_id=f"plt-{chart}",
                chart_type=chart,
                title=f"Chart {chart}",
                data_artifact_sha256=arrow_sha,
                data_format="arrow",
                group_field="group",
                feature_field="feature_id",
                y_field="value" if chart == "violin_kde" else None,
                epistemic_header=hdr,
            )
            _assert_retired_export_refused(spec, arrow_path, tmp / f"retired-{chart}.svg")
            out_svg = tmp / f"{chart}.svg"
            res = export_publication_figure(
                spec,
                output_path=out_svg,
                fmt="svg",
                data=arrow_path,
                verify_data_sha256=True,
            )
            assert out_svg.exists()
            sidecar = json.loads(Path(res["sidecar_path"]).read_text(encoding="utf-8"))
            assert sidecar["provenance_sha256"] == res["provenance_sha256"]
            assert sidecar["epistemic_header"]["evidence_level"] == "L1"
            assert sidecar["epistemic_header"]["n_failed"] == 2
            assert sidecar["clinical_release_allowed"] is False

        # Byte-identical deterministic SVG and PNG across repeated runs
        det_spec = PlotSpecV2(
            plot_id="plt-det-check",
            chart_type="volcano",
            title="Determinism Check",
            data_artifact_sha256=arrow_sha,
            data_format="arrow",
            epistemic_header=hdr,
        )
        svg1 = export_publication_figure(
            det_spec, output_path=tmp / "d1.svg", fmt="svg", data=arrow_path
        )
        svg2 = export_publication_figure(
            det_spec, output_path=tmp / "d2.svg", fmt="svg", data=arrow_path
        )
        assert svg1["figure_sha256"] == svg2["figure_sha256"]

        png1 = export_publication_figure(
            det_spec, output_path=tmp / "d1.png", fmt="png", data=arrow_path
        )
        png2 = export_publication_figure(
            det_spec, output_path=tmp / "d2.png", fmt="png", data=arrow_path
        )
        assert png1["figure_sha256"] == png2["figure_sha256"]

        bad_spec = PlotSpecV2(
            plot_id="plt-bad-sha",
            chart_type="volcano",
            title="Bad SHA",
            data_artifact_sha256="0" * 64,
            data_format="arrow",
            epistemic_header=hdr,
        )
        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            export_publication_figure(
                bad_spec,
                output_path=tmp / "bad.svg",
                fmt="svg",
                data=arrow_path,
                verify_data_sha256=True,
            )


def test_calibration_suite_reproducible_in_memory() -> None:
    from devharness.bio.calibration import (
        run_nb_calibration_suite,
        verify_calibration_manifest,
    )
    from devharness.bio.snapshot import collect_bio_source_snapshot
    from devharness.custody.trust import generate_ed25519_keypair

    priv, pub = generate_ed25519_keypair()
    manifest = run_nb_calibration_suite(
        key_id="ephemeral-test-calibrator",
        private_key_pem=priv,
        public_key_pem=pub,
        seed=2026,
    )
    fp = verify_calibration_manifest(manifest, pinned_keys={"ephemeral-test-calibrator": pub})
    assert len(fp) == 64
    snap_digest = str(collect_bio_source_snapshot()["snapshot_sha256"])
    assert {e.kernel_id for e in manifest.entries} == {"bulk_de", "scrna_pseudobulk_dreamlet"}
    for entry in manifest.entries:
        assert entry.runtime_digest == snap_digest
        assert entry.null_fpr <= 0.08
        assert entry.empirical_fdr <= 0.12
        assert entry.empirical_power >= 0.70


def test_countsplit_rare_cluster_and_small_n_vars_regressions() -> None:
    rng = np.random.default_rng(314)
    # 1) Rare 4-cell cluster alongside 496-cell cluster MUST NOT disable mean|r| cancellation check
    n_cells = 500
    x_over = rng.negative_binomial(0.2, 0.2 / (0.2 + 25.0), size=(n_cells, 20))
    x_under = rng.poisson(25.0, size=(n_cells, 20))
    mat_mix = sp.csr_matrix(np.hstack([x_over, x_under]).astype(float))
    wrong_theta = np.concatenate([np.full(20, 100.0), np.full(20, 0.1)])
    labels_rare = ["BIG"] * 496 + ["TINY"] * 4
    with pytest.raises(ValueError, match="Misspecified count-split theta"):
        run_nb_countsplit([mat_mix], wrong_theta, fraction=0.5, seed=7, cluster_labels=labels_rare)

    # Valid true-theta NB with the same ["BIG"]*496 + ["TINY"]*4 split passes cleanly
    true_nb = sp.csr_matrix(
        rng.negative_binomial(8.0, 8.0 / (8.0 + 20.0), size=(n_cells, 40)).astype(float)
    )
    _, _, diag_ok = run_nb_countsplit(
        [true_nb], np.full(40, 8.0), fraction=0.5, seed=11, cluster_labels=labels_rare
    )
    assert diag_ok["conservation_verified"] is True

    # 2) Tiny n_vars in {2, 3} with exact true theta MUST NOT trigger spurious lo_depth rejections
    for nv, theta_val in ((2, 8.0), (3, 2.0)):
        for seed in range(5):
            r_sm = np.random.default_rng(500 + nv * 10 + seed)
            mat_sm = sp.csr_matrix(
                r_sm.negative_binomial(
                    theta_val, theta_val / (theta_val + 25.0), size=(120, nv)
                ).astype(float)
            )
            _, _, diag_sm = run_nb_countsplit(
                [mat_sm], np.full(nv, theta_val), fraction=0.5, seed=seed
            )
            assert diag_sm["conservation_verified"] is True


def test_spatial_underlay_orientation_and_exporter_edge_cases() -> None:
    import warnings

    from matplotlib.image import imread, imsave

    from devharness.bio.viz.plot_spec import SpatialImageRegistration

    with tempfile.TemporaryDirectory(prefix="dh_viz_reg_") as td:
        tp = Path(td)
        hdr = EpistemicPlotHeader(
            evidence_level="L1",
            epistemic_status="exploratory",
            biological_unit_count=1,
            observation_count=2,
            tested_universe_size=2,
        )
        # 1) RGB pixel-color spatial underlay check (top=RED py=0..4, bottom=BLUE py=15..19)
        tissue = np.ones((20, 20, 3), dtype=np.float32)
        tissue[0:5, :, :] = [1.0, 0.0, 0.0]
        tissue[15:20, :, :] = [0.0, 0.0, 1.0]
        img_p = tp / "tissue.png"
        imsave(img_p, tissue)
        img_sha = sha256_file(img_p)
        spot_rgb = np.array([0.0, 0x72 / 255.0, 0xB2 / 255.0])  # Okabe-Ito[0] = #0072B2

        def _nearby_tissue_rgb(
            spot_x: float,
            spot_y: float,
            affine: tuple[float, float, float, float, float, float],
            tag: str,
        ) -> np.ndarray:
            pq_p = tp / f"sp_{tag}.parquet"
            pq.write_table(pa.Table.from_pandas(pd.DataFrame({"x": [spot_x], "y": [spot_y]})), pq_p)
            spec = PlotSpecV2(
                plot_id=f"plt-sp-{tag}",
                chart_type="spatial_scatter",
                title=f"Spatial {tag}",
                data_artifact_sha256=sha256_file(pq_p),
                x_field="x",
                y_field="y",
                spatial_image=SpatialImageRegistration(
                    image_sha256=img_sha,
                    width=20,
                    height=20,
                    pixel_to_data=affine,
                    coordinate_unit="pixel",
                ),
                epistemic_header=hdr,
            )
            out_png = tp / f"sp_{tag}.png"
            export_publication_figure(
                spec, output_path=out_png, fmt="png", data=pq_p, dpi=100, spatial_image_path=img_p
            )
            rendered = imread(str(out_png))[..., :3]
            dist = np.linalg.norm(rendered - spot_rgb, axis=-1)
            sy, sx = np.unravel_index(int(np.argmin(dist)), dist.shape)
            return np.asarray(rendered[sy, sx + 12], dtype=float)

        # Identity transform: py=2 lands on RED, py=17 lands on BLUE
        rgb_top_id = _nearby_tissue_rgb(10.0, 2.0, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0), "id_top")
        rgb_bot_id = _nearby_tissue_rgb(10.0, 17.0, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0), "id_bot")
        assert rgb_top_id[0] > 0.8 and rgb_top_id[2] < 0.5
        assert rgb_bot_id[2] > 0.8 and rgb_bot_id[0] < 0.5

        # Scale + translate + Y-flip: tx(10, 2)=(30, 96) -> RED; tx(10, 17)=(30, 66) -> BLUE
        aff = (2.0, 0.0, 10.0, 0.0, -2.0, 100.0)
        rgb_top_aff = _nearby_tissue_rgb(30.0, 96.0, aff, "aff_top")
        rgb_bot_aff = _nearby_tissue_rgb(30.0, 66.0, aff, "aff_bot")
        assert rgb_top_aff[0] > 0.8 and rgb_top_aff[2] < 0.5
        assert rgb_bot_aff[2] > 0.8 and rgb_bot_aff[0] < 0.5

        # Non-square (width=30, height=20) dimension validation rejects swapped (20, 30)
        rect_p = tp / "rect.png"
        imsave(rect_p, np.ones((20, 30, 3), dtype=np.float32))
        pq_pt = tp / "pt.parquet"
        pq.write_table(pa.Table.from_pandas(pd.DataFrame({"x": [5.0], "y": [5.0]})), pq_pt)
        bad_dim_spec = PlotSpecV2(
            plot_id="plt-bad-dim",
            chart_type="spatial_scatter",
            title="Bad Dim",
            data_artifact_sha256=sha256_file(pq_pt),
            x_field="x",
            y_field="y",
            spatial_image=SpatialImageRegistration(
                image_sha256=sha256_file(rect_p),
                width=20,
                height=30,
                pixel_to_data=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
                coordinate_unit="pixel",
            ),
            epistemic_header=hdr,
        )
        with pytest.raises(ValueError, match="dimensions"):
            export_publication_figure(
                bad_dim_spec,
                output_path=tp / "bad_dim.png",
                fmt="png",
                data=pq_pt,
                spatial_image_path=rect_p,
            )

        # 2) okabe_ito alias, TeX-like $...$ titles, negative/zero p_value guard, and bool heatmap
        df_edge = pd.DataFrame(
            {
                "feature_id": ["G1", "G2", "G3", "G4", "G5"],
                "effect": [2.0, -1.5, 0.5, 3.0, -2.5],
                "p_value": [1e-4, 0.05, -5.0, 0.0, 1.5],
                "score": [1.0, 2.0, 3.0, 4.0, 5.0],
                "group": ["A", "B", "A", "B", "A"],
                "flag": [True, False, True, False, True],
            }
        )
        pq_edge = tp / "edge.parquet"
        pq.write_table(pa.Table.from_pandas(df_edge), pq_edge)
        edge_sha = sha256_file(pq_edge)

        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            for pal in ("okabe_ito", "okabeito"):
                edge_specs = (
                    PlotSpecV2(
                        plot_id=f"plt-edge-volcano-{pal}",
                        chart_type="volcano",
                        title=r"Bad $\invalidcmd$ $100 title",
                        x_label=r"$x_\broken$",
                        y_label=r"$y_\broken$",
                        data_artifact_sha256=edge_sha,
                        palette=pal,
                        y_field="p_value",
                        color_field="score",
                        epistemic_header=hdr,
                    ),
                    PlotSpecV2(
                        plot_id=f"plt-edge-dotplot-{pal}",
                        chart_type="dotplot",
                        title=r"Bad $\invalidcmd$ $100 title",
                        x_label=r"$x_\broken$",
                        y_label=r"$y_\broken$",
                        data_artifact_sha256=edge_sha,
                        palette=pal,
                        feature_field="feature_id",
                        group_field="group",
                        color_field="score",
                        epistemic_header=hdr,
                    ),
                    PlotSpecV2(
                        plot_id=f"plt-edge-heatmap-{pal}",
                        chart_type="heatmap",
                        title=r"Bad $\invalidcmd$ $100 title",
                        x_label=r"$x_\broken$",
                        y_label=r"$y_\broken$",
                        data_artifact_sha256=edge_sha,
                        palette=pal,
                        epistemic_header=hdr,
                    ),
                )
                for spec_e in edge_specs:
                    out_svg = tp / f"edge_{spec_e.chart_type}_{pal}.svg"
                    export_publication_figure(spec_e, output_path=out_svg, fmt="svg", data=pq_edge)
                    svg_txt = out_svg.read_text(encoding="utf-8")
                    if spec_e.chart_type == "volcano":
                        assert "300" not in svg_txt
                    if spec_e.chart_type == "heatmap":
                        assert ">flag<" not in svg_txt
            assert not [w for w in rec if issubclass(w.category, RuntimeWarning)]


def test_stage2_bulk_de_ambient_count1_and_countsplit_tiny_cluster_regressions() -> None:
    rng = np.random.default_rng(202604)

    # 1) bulk_de MUST refuse fractional / non-COUNT-1 ambient_adjusted_counts
    counts = rng.negative_binomial(10.0, 10.0 / 110.0, size=(30, 8)).astype(float)
    genes = [f"G{i:03d}" for i in range(30)]
    meta = pd.DataFrame(
        {
            "donor_id": [f"D{i}" for i in range(8)],
            "arm": [0, 0, 0, 0, 1, 1, 1, 1],
            "batch": ["B1", "B2"] * 4,
        }
    )
    for bad_mat, c1_flag in (
        (counts + 0.37, None),
        (counts + 0.37, True),
        (counts, None),
        (counts, False),
    ):
        with pytest.raises(ValueError, match="COUNT-1"):
            run_bulk_de(
                bad_mat,
                genes,
                meta,
                formula="~ arm + batch",
                target_term="arm",
                measurement_class="ambient_adjusted_counts",
                count_1_verified=c1_flag,
            )
    with pytest.raises(ValueError, match="effective_lengths"):
        run_bulk_de(
            counts,
            genes,
            meta,
            formula="~ arm + batch",
            target_term="arm",
            measurement_class="length_scaled_expected_counts",
            effective_lengths=None,
        )

    # 2) countsplit MUST reject all-tiny-cluster misspecification (100x3, 80x5, 50x9, 50x10, 300x1)
    for n_clusters, cl_size in ((100, 3), (80, 5), (50, 9), (50, 10), (150, 2), (300, 1)):
        n_cells = n_clusters * cl_size
        lbls = [f"c{i // cl_size}" for i in range(n_cells)]
        x_over = rng.negative_binomial(0.3, 0.3 / 25.3, size=(n_cells, 20))
        x_under = rng.poisson(25.0, size=(n_cells, 20))
        mat_mix = sp.csr_matrix(np.hstack([x_over, x_under]).astype(float))
        th_mix = np.concatenate([np.full(20, 100.0), np.full(20, 0.1)])
        with pytest.raises(ValueError, match="Misspecified count-split theta"):
            run_nb_countsplit([mat_mix], th_mix, fraction=0.5, seed=7, cluster_labels=lbls)
        # Single-sign extreme misspecification on 100x3 also rejected
        if cl_size == 3:
            with pytest.raises(ValueError, match="Misspecified count-split theta"):
                run_nb_countsplit(
                    [sp.csr_matrix(x_over.astype(float))],
                    np.full(20, 100.0),
                    fraction=0.5,
                    seed=9,
                    cluster_labels=lbls,
                )

    # 3) 0 FPs on genuine true-theta NB across tiny clusters (100x3, 80x5, 50x10) & small n (10x2)
    for n_clusters, cl_size in ((100, 3), (80, 5), (50, 10)):
        n_cells = n_clusters * cl_size
        lbls = [f"c{i // cl_size}" for i in range(n_cells)]
        for seed in range(5):
            r_t = np.random.default_rng(8100 + cl_size * 10 + seed)
            lib = r_t.lognormal(0.0, 0.5, size=(n_cells, 1))
            mat_ok = sp.csr_matrix(
                r_t.negative_binomial(8.0, 8.0 / (8.0 + 20.0 * lib), size=(n_cells, 40)).astype(
                    float
                )
            )
            _, _, diag_ok = run_nb_countsplit(
                [mat_ok], np.full(40, 8.0), fraction=0.5, seed=seed, cluster_labels=lbls
            )
            assert diag_ok["conservation_verified"] is True
            assert diag_ok["per_gene_residual_corr_genes"] > 0

    for n_cells, n_vars in ((10, 2), (15, 2), (120, 2), (120, 5)):
        for seed in range(20):
            r_sm = np.random.default_rng(9200 + n_cells * 10 + n_vars + seed)
            lib_sm = r_sm.lognormal(0.0, 0.5, size=(n_cells, 1))
            mat_sm = sp.csr_matrix(
                r_sm.negative_binomial(
                    8.0, 8.0 / (8.0 + 25.0 * lib_sm), size=(n_cells, n_vars)
                ).astype(float)
            )
            _, _, diag_sm = run_nb_countsplit(
                [mat_sm], np.full(n_vars, 8.0), fraction=0.5, seed=seed
            )
            assert diag_sm["conservation_verified"] is True


def test_stage2_p1_and_p2_kernel_viz_snapshot_regressions() -> None:
    import warnings

    from devharness.bio.kernels.perturbation_multimodal import run_scrna_propeller
    from devharness.bio.kernels.rank_sensitivity import (
        prepare_rank_sensitivity,
        run_rank_sensitivity,
    )
    from devharness.bio.snapshot import collect_bio_source_snapshot
    from devharness.custody.canonical import canonical_json_bytes

    rng = np.random.default_rng(202613)

    # 1) P1-2: rank_sensitivity Freedman-Lane & Wilcoxon mark NaN, Inf, and constant rows failed
    plan_fl = prepare_rank_sensitivity(
        ["ctrl", "stim"] * 5,
        [f"U{i}" for i in range(10)],
        numerator="stim",
        denominator="ctrl",
        covariates=np.arange(10, dtype=float),
        permutations=99,
        seed=7,
    )
    mat_rs = np.array(
        [
            [1.0, 2.0, np.nan, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
            [1.0, 2.0, np.inf, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
            [7.0] * 10,
            [1.0, 5.0, 2.0, 6.0, 1.5, 5.5, 2.5, 6.5, 1.2, 5.8],
        ]
    )
    rows_fl = run_rank_sensitivity(plan_fl, mat_rs, ["HAS_NAN", "HAS_INF", "CONST", "GOOD"])
    for r_bad in rows_fl[:3]:
        assert r_bad["status"] == "failed"
        assert r_bad["effect"] is None and r_bad["p_value"] is None and r_bad["q_value"] is None
    assert rows_fl[3]["status"] == "estimated" and rows_fl[3]["p_value"] is not None

    plan_w = prepare_rank_sensitivity(
        ["ctrl", "stim"] * 5, [f"U{i}" for i in range(10)], numerator="stim", denominator="ctrl"
    )
    rows_w = run_rank_sensitivity(plan_w, mat_rs, ["HAS_NAN", "HAS_INF", "CONST", "GOOD"])
    assert all(r["status"] == "failed" and r["p_value"] is None for r in rows_w[:3])
    assert rows_w[3]["status"] == "estimated"

    # 2) P1-3: spatial constant gene with isolated spot and section_ids NEVER gets moran_i=1.0
    coords_iso = np.array(
        [[0.0, 0.0], [1.0, 0.0], [2.0, 0.0], [0.0, 1.0], [1.0, 1.0], [2.0, 1.0], [100.0, 100.0]]
    )
    secs_iso = ["S1"] * 7
    graph_iso = build_tissue_graph(coords_iso, secs_iso, mode="radius", radius=1.5)
    counts_iso = sp.csr_matrix(
        np.array([[10, 10], [10, 10], [10, 10], [10, 10], [10, 10], [10, 10], [0, 0]], dtype=float)
    )
    svg_iso = run_sparse_spatial_svg(
        counts_iso, graph_iso, ["G_CONST", "G_OTHER"], section_ids=secs_iso
    )
    g_const = svg_iso["rows"][0]
    assert g_const["status"] != "estimated"
    assert g_const["moran_i"] is None and g_const["p_value"] is None and g_const["q_value"] is None

    # 3) P2 #1: bulk_de rejects saturated df_resid == 0
    sat_meta = pd.DataFrame(
        {
            "donor_id": ["D0", "D1", "D2", "D3"],
            "arm": [0, 0, 1, 1],
            "sex": [0, 1, 0, 1],
            "age": [1.0, 2.0, 3.0, 1.0],
        }
    )
    sat_cnt = rng.negative_binomial(10.0, 10.0 / 110.0, size=(20, 4)).astype(float)
    with pytest.raises(ValueError, match="zero_residual_df|residual"):
        run_bulk_de(
            sat_cnt,
            [f"G{i}" for i in range(20)],
            sat_meta,
            formula="~ arm + sex + age",
            target_term="arm",
        )

    # 4) P2 #3..#9 inside temporary workspace
    with tempfile.TemporaryDirectory(prefix="dh_stage2_p2_") as td:
        tp = Path(td)

        # P2 #3: scrna_pseudobulk LODO drops constant numeric covariate cleanly
        n_cells = 60
        donors = [f"D{i % 6}" for i in range(n_cells)]
        arms = ["ctrl" if (i % 6) < 3 else "stim" for i in range(n_cells)]
        num_cov = [1.0 if d == "D0" else 0.0 for d in donors]
        pb_h5 = tp / "lodo_num_cov.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(rng.poisson(15.0, size=(n_cells, 20)).astype(np.float32)),
            obs=pd.DataFrame(
                {"donor_id": donors, "arm": arms, "num_cov": num_cov},
                index=[f"c{i}" for i in range(n_cells)],
            ),
            var=pd.DataFrame(index=[f"G{i}" for i in range(20)]),
        ).write_h5ad(pb_h5)
        pb_lodo = run_scrna_pseudobulk_dreamlet(
            pb_h5,
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            covariates=["num_cov"],
            compute_lodo=True,
        )
        assert "D0" in pb_lodo["lodo_fits"]

        # P2 #4: propeller & compositional domains reject negative counts, handle NaN & const arms
        with pytest.raises(ValueError, match="nonnegative"):
            run_scrna_propeller(
                np.array([[-1.0, 10.0], [5.0, 10.0], [5.0, 10.0], [5.0, 10.0]]),
                ["A", "B"],
                ["c", "c", "t", "t"],
                numerator="t",
                denominator="c",
            )
        with warnings.catch_warnings(record=True) as rec_prop:
            warnings.simplefilter("always")
            prop_const = run_scrna_propeller(
                np.array([[10.0, 10.0], [10.0, 10.0], [20.0, 20.0], [20.0, 20.0]]),
                ["A", "B"],
                ["c", "c", "t", "t"],
                numerator="t",
                denominator="c",
            )
            prop_nan = run_scrna_propeller(
                np.array([[np.nan, 10.0], [5.0, 10.0], [5.0, 10.0], [8.0, 12.0]]),
                ["A", "B"],
                ["c", "c", "t", "t"],
                numerator="t",
                denominator="c",
            )
            assert not [w for w in rec_prop if issubclass(w.category, RuntimeWarning)]
        assert all(r["status"] == "failed" and r["p_value"] is None for r in prop_const["rows"])
        assert all(r["status"] == "failed" and r["effect"] is None for r in prop_nan["rows"])
        _ = canonical_json_bytes(prop_const)
        _ = canonical_json_bytes(prop_nan)

        dom_neg = pd.DataFrame(
            {"A": [-1.0, 5.0, 5.0, 5.0], "B": [10.0, 10.0, 10.0, 10.0]},
            index=["D0", "D1", "D2", "D3"],
        )
        dom_arms = pd.Series(["c", "c", "t", "t"], index=dom_neg.index)
        with pytest.raises(ValueError, match="nonnegative"):
            analyze_compositional_domains(dom_neg, dom_arms, numerator="t", denominator="c")
        dom_nan = pd.DataFrame(
            {"A": [np.nan, 5.0, 5.0, 8.0], "B": [10.0, 10.0, 10.0, 12.0]},
            index=["D0", "D1", "D2", "D3"],
        )
        dom_res = analyze_compositional_domains(dom_nan, dom_arms, numerator="t", denominator="c")
        assert all(r["status"] == "failed" and r["clr_effect"] is None for r in dom_res["rows"])
        _ = canonical_json_bytes(dom_res)

        # P2 #5: scrna_ccc never coerces NaN donor means to 0.0 under already_normalized
        obs_ccc = pd.DataFrame(
            {
                "donor_id": [f"D{i % 4}" for i in range(40)],
                "cell_type": ["S", "R"] * 20,
                "arm": ["ctrl", "ctrl", "stim", "stim"] * 10,
            },
            index=[f"c{i}" for i in range(40)],
        )
        x_ccc = np.full((40, 4), 2.0, dtype=np.float32)
        x_ccc[0, 0] = np.nan
        p_ccc = tp / "ccc_nan.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(x_ccc),
            obs=obs_ccc,
            var=pd.DataFrame(index=["LIG1", "REC1", "G3", "G4"]),
        ).write_h5ad(p_ccc)
        ccc_nan = run_scrna_ccc(
            p_ccc,
            [("LIG1", "REC1")],
            cell_type_column="cell_type",
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            normalization="already_normalized",
            min_cells_per_donor_type=2,
        )
        assert all(not (r["sender"] == "S" and r["ligand"] == "LIG1") for r in ccc_nan["rows"])

        # P2 #6: meta_analysis guards underflowing/overflowing se cleanly
        with warnings.catch_warnings(record=True) as rec_ma:
            warnings.simplefilter("always")
            for bad_se in ([1e-170, 1e-170], [1e-170, 0.2, 0.2], [1e200, 1e200]):
                with pytest.raises(ValueError):
                    pool_effects([1.0] * len(bad_se), bad_se)
            ma_rows = meta_analyze_genes(
                [{"G1": (1.0, 1e-170)}, {"G1": (2.0, 1e-170)}], gene_universe=["G1"]
            )
            assert not [w for w in rec_ma if issubclass(w.category, RuntimeWarning)]
        assert ma_rows[0]["status"] == "failed" and ma_rows[0]["p_value"] is None

        # P2 #7: pathways_network scale invariance & NaN rejection + countsplit len & 15% guard
        y_ulm = np.array([1.2, -0.5, 0.8, 0.1, -0.3, 0.4, 0.9, -0.2])
        g_ulm = [f"G{i}" for i in range(8)]
        w_base = {"TF1": {"G0": 1.0, "G1": -0.5, "G2": 0.8, "G3": 0.2}}
        w_big = {"TF1": {k: v * 1e9 for k, v in w_base["TF1"].items()}}
        ulm1 = pathway_ulm_activity(y_ulm, g_ulm, w_base)[0]
        ulm2 = pathway_ulm_activity(y_ulm, g_ulm, w_big)[0]
        assert abs(ulm1["activity_score"] - ulm2["activity_score"]) < 1e-12
        assert abs(ulm1["p_value"] - ulm2["p_value"]) < 1e-12
        with pytest.raises(ValueError, match="non-finite"):
            pathway_ulm_activity(y_ulm, g_ulm, {"TF1": {"G0": float("nan"), "G1": 1.0, "G2": 1.0}})

        mat_cs = sp.csr_matrix(rng.negative_binomial(8.0, 8.0 / 28.0, size=(100, 20)).astype(float))
        with pytest.raises(ValueError, match="cluster_labels length"):
            run_nb_countsplit([mat_cs], np.full(20, 8.0), cluster_labels=["A"] * 120)

        x_bad15 = rng.negative_binomial(0.2, 0.2 / 25.2, size=(300, 6))
        x_ok85 = rng.negative_binomial(8.0, 8.0 / 28.0, size=(300, 34))
        mat_15 = sp.csr_matrix(np.hstack([x_bad15, x_ok85]).astype(float))
        with pytest.raises(ValueError, match="Misspecified count-split theta"):
            run_nb_countsplit(
                [mat_15],
                np.concatenate([np.full(6, 100.0), np.full(34, 8.0)]),
                fraction=0.5,
                seed=3,
            )

        # P2 #8 & #9: exporter all-NaN KDE fallback & empty categorical scatter legend (0 warnings)
        hdr = EpistemicPlotHeader(
            evidence_level="L1",
            epistemic_status="exploratory",
            biological_unit_count=1,
            observation_count=2,
            tested_universe_size=2,
        )
        df_nan = pd.DataFrame(
            {
                "group": ["A", "B"],
                "value": [float("nan"), float("nan")],
                "effect": [float("nan"), float("nan")],
                "p_value": [float("nan"), float("nan")],
            }
        )
        pq_nan = tp / "all_nan.parquet"
        pq.write_table(pa.Table.from_pandas(df_nan), pq_nan)
        nan_sha = sha256_file(pq_nan)
        with warnings.catch_warnings(record=True) as rec_viz:
            warnings.simplefilter("always")
            spec_kde = PlotSpecV2(
                plot_id="plt-kde-nan",
                chart_type="violin_kde",
                title="All NaN KDE",
                data_artifact_sha256=nan_sha,
                group_field="group",
                y_field="value",
                epistemic_header=hdr,
            )
            out_kde = tp / "kde_nan.svg"
            export_publication_figure(spec_kde, output_path=out_kde, fmt="svg", data=pq_nan)
            assert "No KDE violin profiles available" in out_kde.read_text(encoding="utf-8")

            spec_empty_cat = PlotSpecV2(
                plot_id="plt-empty-cat",
                chart_type="volcano",
                title="Empty Cat Scatter",
                data_artifact_sha256=nan_sha,
                x_field="effect",
                y_field="p_value",
                color_field="group",
                epistemic_header=hdr,
            )
            out_cat = tp / "empty_cat.svg"
            export_publication_figure(spec_empty_cat, output_path=out_cat, fmt="svg", data=pq_nan)
            assert not [w for w in rec_viz if issubclass(w.category, UserWarning)]

    # 5) P2 #10: snapshot includes core bio helpers and excludes calibration.py
    snap = collect_bio_source_snapshot()
    for core_mod in ("design.py", "measurement.py", "multiplicity.py", "storage.py"):
        assert core_mod in snap["files"]
    assert "calibration.py" not in snap["files"]
    assert snap["file_count"] >= 19


def test_viz_security_html_rejection_benign_titles_sort_as_is_and_forest_fields() -> None:
    from devharness.bio.viz.plotly_builder import (
        build_plotly_figure,
        synthesize_plotly_from_table,
        validate_plotly_figure,
    )

    # 1) Benign scientific titles containing 'data:', 'donor=', 'monocyte=' MUST succeed
    df_syn = pd.DataFrame({"gene": ["TP53", "BRCA1"], "val": [1.0, 2.0]})
    for title in (
        "Expression data: 12 donors",
        "Cell state: monocyte=high",
        "Cohort comparison: donor=D1",
    ):
        fig = synthesize_plotly_from_table(df_syn, title=title)
        assert title in fig["layout"]["title"]["text"]

    # 2) Disallowed HTML tags & unsafe URIs MUST be rejected across all string fields
    for bad_fig in (
        {
            "data": [{"type": "scatter", "x": [1], "y": [2]}],
            "layout": {"title": {"text": "<script>alert(1)</script>"}},
        },
        {"data": [{"type": "scatter", "x": ["<img src=x>"], "y": [1.0]}], "layout": {}},
        {
            "data": [
                {
                    "type": "scatter",
                    "x": [1],
                    "y": [2],
                    "text": ["<a href='https://evil.test'>click</a>"],
                }
            ],
            "layout": {},
        },
        {
            "data": [{"type": "scatter", "x": [1], "y": [2], "name": "<svg onload=alert(1)>"}],
            "layout": {},
        },
        {
            "data": [{"type": "scatter", "x": [1], "y": [2], "text": ["javascript:alert(1)"]}],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "scatter",
                    "x": [1],
                    "y": [2],
                    "text": ["data:text/html,<script>1</script>"],
                }
            ],
            "layout": {},
        },
    ):
        with pytest.raises(ValueError, match="HTML|unsafe"):
            validate_plotly_figure(bad_fig)

    # Benign comparison symbols in labels remain permitted
    ok_cmp = validate_plotly_figure(
        {
            "data": [{"type": "scatter", "x": ["E9->E11"], "y": [1.0], "name": "Up (q <= 0.05)"}],
            "layout": {"title": {"text": "FDR < 0.05 check"}},
        }
    )
    assert ok_cmp["data"][0]["name"] == "Up (q <= 0.05)"

    # 3) build_plotly_figure escapes categorical HTML labels in hover/axis fields cleanly
    hdr = EpistemicPlotHeader(
        evidence_level="L1",
        epistemic_status="exploratory",
        biological_unit_count=2,
        observation_count=2,
        tested_universe_size=2,
    )
    df_xss_cat = pd.DataFrame({"stage": ["<img src=x>", "B"], "val": [1.0, 2.0]})
    spec_bar = PlotSpecV2(
        plot_id="plt-bar-esc",
        chart_type="bar",
        title="Escaped Cat",
        data_artifact_sha256="0" * 64,
        x_field="stage",
        y_field="val",
        epistemic_header=hdr,
    )
    fig_bar = build_plotly_figure(spec_bar, df_xss_cat)
    assert "&lt;img src=x&gt;" in fig_bar["data"][0]["x"]

    # 4) sort_x='as_is' preserves line x-order instead of natural sorting
    df_line = pd.DataFrame({"stage": ["E10", "E2", "E1"], "val": [1.0, 2.0, 3.0]})
    spec_line = PlotSpecV2(
        plot_id="plt-line-asis",
        chart_type="line",
        title="Line as_is",
        data_artifact_sha256="0" * 64,
        x_field="stage",
        y_field="val",
        sort_x="as_is",
        epistemic_header=hdr,
    )
    fig_line = build_plotly_figure(spec_line, df_line)
    assert fig_line["data"][0]["x"] == ["E10", "E2", "E1"]
    assert fig_line["layout"]["xaxis"]["categoryarray"] == ["E10", "E2", "E1"]

    # 5) exporter._render_forest_ci honors error_low_field / error_high_field
    df_forest = pd.DataFrame(
        {
            "feature_id": ["G1", "G2"],
            "effect": [2.0, -1.5],
            "lower": [1.0, -2.5],
            "upper": [3.0, -0.5],
        }
    )
    spec_f1 = PlotSpecV2(
        plot_id="plt-forest-custom",
        chart_type="forest_ci",
        title="Forest Custom",
        data_artifact_sha256="0" * 64,
        x_field="effect",
        y_field="feature_id",
        error_low_field="lower",
        error_high_field="upper",
        epistemic_header=hdr,
    )
    spec_f2 = PlotSpecV2(
        plot_id="plt-forest-custom",
        chart_type="forest_ci",
        title="Forest Custom",
        data_artifact_sha256="0" * 64,
        x_field="effect",
        y_field="feature_id",
        epistemic_header=hdr,
    )
    with tempfile.TemporaryDirectory(prefix="dh_forest_") as td:
        tp = Path(td)
        p1 = tp / "f1.svg"
        p2 = tp / "f2.svg"
        export_publication_figure(
            spec_f1, output_path=p1, fmt="svg", data=df_forest, verify_data_sha256=False
        )
        export_publication_figure(
            spec_f2,
            output_path=p2,
            fmt="svg",
            data=df_forest.rename(columns={"lower": "ci_low", "upper": "ci_high"}),
            verify_data_sha256=False,
        )
        assert p1.read_text(encoding="utf-8") == p2.read_text(encoding="utf-8")


def test_commit_b_dataset_transform_bulk_spatial_propeller_ccc_pseudobulk_norm_regressions() -> (
    None
):
    import warnings

    from devharness.bio.design import build_design_matrix
    from devharness.bio.kernels.dataset_transform import run_dataset_transform
    from devharness.bio.kernels.normalization import calibrate_dispersions
    from devharness.bio.kernels.perturbation_multimodal import run_scrna_propeller
    from devharness.bio.kernels.scrna_pseudobulk import aggregate_donor_pseudobulk

    rng = np.random.default_rng(202614)

    with tempfile.TemporaryDirectory(prefix="dh_cb_k_") as td:
        tp = Path(td)

        # 1) qc_filter preserves snRNA-seq nuclei with pct_counts_mt in [0.1, 0.8] and drops NaN
        ad_mito = ad.AnnData(X=sp.csr_matrix(rng.poisson(5.0, size=(12, 8)).astype(np.int64)))
        pcts = [0.1, 0.2, 0.4, 0.8, 0.5, 0.3, 0.6, 0.7, 0.9, 0.2, 8.0, float("nan")]
        ad_mito.obs["pct_counts_mt"] = pcts
        p_mito = tp / "snrna_mito.h5ad"
        p_mito_out = tp / "snrna_mito_out.h5ad"
        ad_mito.write_h5ad(p_mito)
        res_mito = run_dataset_transform(
            operation="qc_filter",
            expression_path=p_mito,
            output_path=p_mito_out,
            max_pct_mito=5.0,
        )
        assert res_mito["n_obs_after"] == 10

        # 2) bulk_de refuses pseudoreplication & fixes zero-variance Gaussian OLS
        meta_rep = pd.DataFrame(
            {"donor_id": [f"D{i // 3}" for i in range(12)], "arm": [0] * 6 + [1] * 6}
        )
        cnt_rep = rng.poisson(10.0, size=(8, 12)).astype(float)
        with pytest.raises(ValueError, match="Pseudoreplication"):
            run_bulk_de(
                cnt_rep, [f"G{i}" for i in range(8)], meta_rep, formula="~ arm", target_term="arm"
            )

        meta_pair_rep = pd.DataFrame(
            [
                {"donor_id": f"D{d}", "arm": arm}
                for d in range(4)
                for arm in ("ctrl", "stim")
                for _ in range(2)
            ]
        )
        cnt_pair_rep = rng.poisson(10.0, size=(8, 16)).astype(float)
        with pytest.raises(ValueError, match="Pseudoreplication"):
            run_bulk_de(
                cnt_pair_rep,
                [f"G{i}" for i in range(8)],
                meta_pair_rep,
                formula="~ arm + C(donor_id)",
                target_term="arm",
            )

        meta_pair_ok = pd.DataFrame(
            [{"donor_id": f"D{d}", "arm": arm} for d in range(4) for arm in ("ctrl", "stim")]
        )
        cnt_pair_ok = rng.negative_binomial(10.0, 10.0 / 60.0, size=(8, 8)).astype(float)
        res_pair_ok = run_bulk_de(
            cnt_pair_ok,
            [f"G{i}" for i in range(8)],
            meta_pair_ok,
            formula="~ arm + C(donor_id)",
            target_term="arm",
        )
        assert res_pair_ok["df_resid"] == 3

        meta_8 = pd.DataFrame(
            {"donor_id": [f"D{i}" for i in range(8)], "arm": ["c"] * 4 + ["t"] * 4}
        )
        vals_ols = np.array(
            [
                [0.0, 0.0, 0.0, 0.0, 4.0, 4.0, 4.0, 4.0],
                [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
                [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
                [1.0, 2.0, 1.5, 2.5, 5.0, 6.0, 5.5, 6.5],
            ]
        )
        with warnings.catch_warnings(record=True) as rec_ols:
            warnings.simplefilter("always")
            res_ols = run_bulk_de(
                vals_ols,
                ["STEP", "ZERO", "CONST", "NOISY"],
                meta_8,
                formula="~ 0 + arm",
                target_term="arm[t]",
                measurement_class="continuous_normalized",
            )
            res_ols_int = run_bulk_de(
                vals_ols,
                ["STEP", "ZERO", "CONST", "NOISY"],
                meta_8,
                formula="~ arm",
                target_term="arm",
                measurement_class="continuous_normalized",
            )
            assert not [w for w in rec_ols if issubclass(w.category, RuntimeWarning)]
        assert res_ols["rows"][0]["status"] == "failed" and res_ols["rows"][0]["p_value"] is None
        assert (
            res_ols_int["rows"][1]["status"] == "estimated"
            and res_ols_int["rows"][1]["p_value"] == 1.0
        )
        assert res_ols_int["rows"][2]["status"] == "estimated"

        # 3) spatial, propeller, ccc: unique donor, zero-total, distinct arms, already_normalized
        dom_dup = pd.DataFrame(
            {"N1": [50, 52, 10, 12], "N2": [10, 8, 50, 48]}, index=["D1", "D1", "D2", "D2"]
        )
        with pytest.raises(ValueError, match="unique"):
            analyze_compositional_domains(
                dom_dup,
                pd.Series(["c", "c", "t", "t"], index=dom_dup.index),
                numerator="t",
                denominator="c",
            )
        with pytest.raises(ValueError, match="distinct"):
            analyze_compositional_domains(
                pd.DataFrame(
                    {"N1": [10, 20, 30, 40], "N2": [40, 30, 20, 10]}, index=["D1", "D2", "D3", "D4"]
                ),
                pd.Series(["c", "c", "t", "t"], index=["D1", "D2", "D3", "D4"]),
                numerator="c",
                denominator="c",
            )

        with pytest.raises(ValueError, match="unique"):
            run_scrna_propeller(
                np.array([[10.0, 20.0], [15.0, 25.0], [30.0, 10.0], [35.0, 15.0]]),
                ["A", "B"],
                ["c", "c", "t", "t"],
                numerator="t",
                denominator="c",
                donor_ids=["D1", "D1", "D2", "D2"],
            )
        prop_zero_res = run_scrna_propeller(
            np.array([[0.0, 0.0], [10.0, 20.0], [15.0, 25.0], [30.0, 10.0], [35.0, 15.0]]),
            ["A", "B"],
            ["c", "c", "c", "t", "t"],
            numerator="t",
            denominator="c",
        )
        prop_no_zero = run_scrna_propeller(
            np.array([[10.0, 20.0], [15.0, 25.0], [30.0, 10.0], [35.0, 15.0]]),
            ["A", "B"],
            ["c", "c", "t", "t"],
            numerator="t",
            denominator="c",
        )
        assert prop_zero_res["rows"] == prop_no_zero["rows"]
        with pytest.raises(ValueError, match="distinct"):
            run_scrna_propeller(
                np.array([[10.0, 20.0], [15.0, 25.0], [30.0, 10.0], [35.0, 15.0]]),
                ["A", "B"],
                ["c", "c", "t", "t"],
                numerator="c",
                denominator="c",
            )

        coords = np.array([[float(i % 5), float(i // 5)] for i in range(25)])
        graph = build_tissue_graph(coords, ["S1"] * 25, mode="knn", k_neighbors=4)
        z_mat = sp.csr_matrix(rng.normal(0.0, 1.0, size=(25, 6)))
        with pytest.raises(ValueError, match="nonnegative"):
            run_sparse_spatial_svg(z_mat, graph, [f"G{i}" for i in range(6)])
        svg_norm = run_sparse_spatial_svg(
            z_mat, graph, [f"G{i}" for i in range(6)], normalization="already_normalized"
        )
        assert svg_norm["n_spots"] == 25

        # 4) scrna_pseudobulk: bool covariate conflict raises; unestimable LODO fold skips cleanly
        h5_bool = tp / "pb_bool.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(rng.poisson(5.0, size=(20, 8)).astype(np.float32)),
            obs=pd.DataFrame(
                {
                    "donor_id": ["D0"] * 10 + ["D1"] * 10,
                    "arm": ["ctrl"] * 10 + ["stim"] * 10,
                    "is_male": [True, False] * 10,
                },
                index=[f"c{i}" for i in range(20)],
            ),
            var=pd.DataFrame(index=[f"G{i}" for i in range(8)]),
        ).write_h5ad(h5_bool)
        with pytest.raises(ValueError, match="spans multiple values"):
            aggregate_donor_pseudobulk(
                ChunkedExpressionStore(h5_bool), condition_column="arm", covariates=["is_male"]
            )

        h5_lodo = tp / "pb_lodo_skip.h5ad"
        n_c = 50
        donors_l = [f"D{i % 5}" for i in range(n_c)]
        arms_l = ["ctrl" if (i % 5) < 2 else "stim" for i in range(n_c)]
        c1_l = [float((i % 5) % 2) for i in range(n_c)]
        c2_l = [float([1, 2, 1, 3, 2][i % 5]) for i in range(n_c)]
        ad.AnnData(
            X=sp.csr_matrix(rng.poisson(10.0, size=(n_c, 12)).astype(np.float32)),
            obs=pd.DataFrame(
                {"donor_id": donors_l, "arm": arms_l, "c1": c1_l, "c2": c2_l},
                index=[f"c{i}" for i in range(n_c)],
            ),
            var=pd.DataFrame(index=[f"G{i}" for i in range(12)]),
        ).write_h5ad(h5_lodo)
        pb_skip = run_scrna_pseudobulk_dreamlet(
            h5_lodo,
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            covariates=["c1", "c2"],
            compute_lodo=True,
        )
        assert len(pb_skip["skipped_lodo_donors"]) > 0

        # 5) scrna_ccc rejects numerator == denominator
        ccc_h5 = tp / "ccc_same.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(rng.poisson(4.0, size=(20, 4)).astype(np.float32)),
            obs=pd.DataFrame(
                {
                    "donor_id": [f"D{i % 4}" for i in range(20)],
                    "cell_type": ["A" if (i // 4) % 2 == 0 else "B" for i in range(20)],
                    "arm": ["ctrl", "ctrl", "stim", "stim"] * 5,
                },
                index=[f"c{i}" for i in range(20)],
            ),
            var=pd.DataFrame(index=["L1", "R1", "G3", "G4"]),
        ).write_h5ad(ccc_h5)
        with pytest.raises(ValueError, match="distinct"):
            run_scrna_ccc(
                ccc_h5,
                [("L1", "R1")],
                cell_type_column="cell_type",
                condition_column="arm",
                numerator="ctrl",
                denominator="ctrl",
            )

    # 6) normalization.py: NaN dispersion logged in diagnostics & strict=True raises
    cnt_n = rng.negative_binomial(10.0, 10.0 / 110.0, size=(10, 6)).astype(np.int64)
    cnt_n[0, :] = 0
    meta_n = pd.DataFrame({"donor_id": [f"D{i}" for i in range(6)], "arm": [0, 0, 0, 1, 1, 1]})
    dm_n = build_design_matrix("~ arm", meta_n)
    cal = calibrate_dispersions(cnt_n, [f"G{i}" for i in range(10)], meta_n, dm_n)
    assert any(d["code"] == "dispersion_nan_imputed" for d in cal["diagnostics"])
    assert "mean_converged" in cal
    with pytest.raises(ValueError, match="dispersion_nan_imputed"):
        calibrate_dispersions(cnt_n, [f"G{i}" for i in range(10)], meta_n, dm_n, strict=True)
