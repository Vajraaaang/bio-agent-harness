"""Bio integrity tests: COUNT-1 ancestry, design rank/cond, BH/OFDR, probes, and critic."""

from __future__ import annotations

import tempfile
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import scipy.sparse as sp

from devharness.bio.critic import (
    corroborate_external_cohort,
    redact_pii_preserve_genes,
    validate_claim_scope,
)
from devharness.bio.design import (
    alias_proof,
    check_answerability,
    design_matrix_diagnostics,
    donor_forensics,
    extract_biological_units,
)
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import (
    adjust_probabilities,
    adjust_stage_r_ofdr,
    validate_result_table,
)
from devharness.bio.probes import (
    run_ambient_probe,
    run_composition_probe,
    run_depth_probe,
    run_lodo_probe,
    run_null_probe,
)
from devharness.custody.trust import TrustedSigner, generate_ed25519_keypair, sign_detached


def test_count_1_ancestry_and_h5ad_layer_discovery() -> None:
    rng = np.random.default_rng(42)
    with tempfile.TemporaryDirectory(prefix="dh_m1_") as tmpdir:
        tmp = Path(tmpdir)
        # 1) H5AD where X is normalized floats, but layers['counts'] holds raw integer counts
        raw_x = sp.csr_matrix(rng.poisson(4.0, size=(30, 25)).astype(np.float32))
        norm_x = sp.csr_matrix(np.log1p(raw_x.toarray()))
        adata = ad.AnnData(X=norm_x)
        adata.layers["counts"] = raw_x
        adata.obs["donor_id"] = [f"D{i % 6}" for i in range(30)]
        h5_path = tmp / "pbmc.h5ad"
        adata.write_h5ad(h5_path)

        insp = inspect_expression_artifact(h5_path)
        assert insp.measurement_class == "raw_integer_counts"
        assert insp.count_1_verified is True
        assert insp.selected_layer == "counts"

        # 2) Transformed descendant relabeled in H5AD uns cannot recover count eligibility
        adata_t = ad.AnnData(X=rng.poisson(3.0, size=(20, 20)).astype(np.float32))
        adata_t.uns["transformation"] = "log1p"
        t_path = tmp / "relabelled.h5ad"
        adata_t.write_h5ad(t_path)
        insp_t = inspect_expression_artifact(t_path, declared_class="raw_integer_counts")
        assert insp_t.measurement_class == "continuous_normalized"
        assert insp_t.count_1_verified is False

        # 3) Class 2: length_scaled_expected_counts (tximport) requires effective_lengths_path
        tx_counts = rng.uniform(10.0, 200.0, size=(10, 6))
        tx_h5 = tmp / "tximport.h5ad"
        ad.AnnData(X=tx_counts.astype(np.float32)).write_h5ad(tx_h5)
        with pytest.raises(ValueError, match="effective_lengths"):
            inspect_expression_artifact(tx_h5, declared_class="length_scaled_expected_counts")
        eff_csv = tmp / "effective_lengths.csv"
        pd.DataFrame(rng.uniform(500.0, 2000.0, size=(10, 6))).to_csv(eff_csv, index=False)
        insp_tx = inspect_expression_artifact(
            tx_h5,
            declared_class="length_scaled_expected_counts",
            effective_lengths_path=eff_csv,
        )
        assert insp_tx.measurement_class == "length_scaled_expected_counts"
        assert insp_tx.count_1_verified is True
        assert insp_tx.requires_effective_lengths is True

        # 4) Class 3: ambient_adjusted_counts (SoupX/CellBender) requires FP-AMBIENT concordance
        amb_counts = rng.uniform(0.5, 50.0, size=(10, 6))
        amb_h5 = tmp / "ambient_adjusted.h5ad"
        ad.AnnData(X=amb_counts.astype(np.float32)).write_h5ad(amb_h5)
        insp_amb = inspect_expression_artifact(amb_h5, declared_class="ambient_adjusted_counts")
        assert insp_amb.measurement_class == "ambient_adjusted_counts"
        assert insp_amb.requires_ambient_concordance is True
        assert insp_amb.count_1_verified is False

        # 5) Class 4: continuous fractional CSV + Ed25519 override attestation on suspected counts
        cont_csv = tmp / "rpkm.csv"
        pd.DataFrame(rng.uniform(0.1, 25.5, size=(10, 6))).to_csv(cont_csv, index=False)
        insp_cont = inspect_expression_artifact(cont_csv)
        assert insp_cont.measurement_class == "continuous_normalized"
        assert insp_cont.count_1_verified is False

        priv, pub = generate_ed25519_keypair()
        raw_sub = rng.poisson(0.6, size=(40, 50))
        scaled_ints = np.where(raw_sub > 0, raw_sub + 2, 0).astype(np.int64)
        scaled_h5 = tmp / "suspected_scaled.h5ad"
        ad.AnnData(X=sp.csr_matrix(scaled_ints)).write_h5ad(scaled_h5)
        insp_sus = inspect_expression_artifact(scaled_h5)
        assert insp_sus.suspected_transform is True
        assert insp_sus.count_1_verified is False
        signer_op = TrustedSigner(
            key_id="op-override",
            subject_id="dr-operator",
            role="operator",
            public_key_pem=pub,
        )
        payload = {
            "key_id": "op-override",
            "artifact_sha256": insp_sus.sha256,
            "layer": insp_sus.selected_layer,
            "reason": "verified integer assay counts",
        }
        sig = sign_detached(payload, priv)
        # Untrusted override without trust store registration is refused
        insp_untrusted = inspect_expression_artifact(
            scaled_h5,
            operator_override_payload=payload,
            operator_override_signature=sig,
        )
        assert insp_untrusted.count_1_verified is False
        # Verified trusted signer override unlocks COUNT-1
        insp_over = inspect_expression_artifact(
            scaled_h5,
            operator_override_payload=payload,
            operator_override_signature=sig,
            trusted_signers={"op-override": signer_op},
        )
        assert insp_over.count_1_verified is True


def test_design_rank_conditioning_alias_and_donor_forensics() -> None:
    # Balanced estimable design passes
    meta_ok = pd.DataFrame(
        {
            "donor_id": [f"D{i}" for i in range(8)],
            "arm": ["ctrl"] * 4 + ["stim"] * 4,
            "batch": ["B1", "B2"] * 4,
        }
    )
    ans_ok = check_answerability(
        meta_ok, formula="~ arm + batch", target_column="arm", batch_columns=["batch"]
    )
    assert ans_ok["answerable"] is True
    assert ans_ok["diagnostics"]["condition_number_validated"] is True

    # Confounded arm & batch returns answerable=False / E_ABSTAIN
    meta_bad = pd.DataFrame(
        {
            "donor_id": [f"D{i}" for i in range(6)],
            "arm": ["ctrl"] * 3 + ["stim"] * 3,
            "batch": ["B1"] * 3 + ["B2"] * 3,
        }
    )
    ans_bad = check_answerability(
        meta_bad, formula="~ arm + batch", target_column="arm", batch_columns=["batch"]
    )
    assert ans_bad["answerable"] is False
    assert ans_bad["epistemic_state"] == "E_ABSTAIN"
    assert len(ans_bad["refusal_codes"]) > 0

    # Rational alias proof detects exact collinearity with intercept + batch
    proof = alias_proof([[1.0, 1.0, 1.0, 1.0], [1.0, 1.0, 0.0, 0.0]], [0.0, 0.0, 1.0, 1.0])
    assert proof is not None and proof["exact"] is True

    # Ill-conditioned design (>1000) rejected
    x_ill = np.array([[1.0, 1.0, 1.0 + 1e-6], [1.0, 2.0, 2.0 + 1e-6], [1.0, 3.0, 3.0 - 1e-6]])
    assert design_matrix_diagnostics(x_ill)["condition_number_validated"] is False

    # Biological unit extraction rejects pure cell_id without donor_id
    df_cells_only = pd.DataFrame({"cell_id": ["c1", "c2", "c3"], "arm": ["a", "a", "b"]})
    with pytest.raises(ValueError, match="pseudoreplication|donor|unit"):
        extract_biological_units(df_cells_only)

    df_dup = pd.DataFrame(
        {
            "donor_id": ["D1", "D1", "D2", "D3"],
            "arm": ["ctrl", "ctrl", "stim", "stim"],
            "batch": ["B1", "B2", "B1", "B2"],
        }
    )
    df_dup_forensics = donor_forensics(df_dup, unit_column="donor_id")
    assert df_dup_forensics["biological_unit_count"] == 3


def test_multiplicity_tables_probes_and_critic() -> None:
    pvals = [0.001, 0.01, 0.2, None, 0.5]
    q_bh = adjust_probabilities(pvals, method="BH")
    assert q_bh[3] is None
    for p, q in zip(pvals, q_bh, strict=True):
        if p is not None and q is not None:
            assert 0.0 <= p <= q <= 1.0

    gene_qs, contrast_qs = adjust_stage_r_ofdr([0.001, 0.5], [[0.001, 0.8], [0.01, 0.9]])
    assert len(gene_qs) == 2
    assert gene_qs[0] is not None and contrast_qs[0][0] is not None
    assert contrast_qs[0][0] >= gene_qs[0]

    with tempfile.TemporaryDirectory(prefix="dh_tbl_") as tmpdir:
        pq_path = Path(tmpdir) / "de.parquet"
        tbl = pa.table(
            {
                "feature_id": ["TP53", "BRCA1", "GAPDH"],
                "effect": [1.5, -0.8, 0.05],
                "p_value": [0.001, 0.02, 0.7],
                "q_value": [0.003, 0.03, 0.7],
            }
        )
        pq.write_table(tbl, pq_path)
        res = validate_result_table(pq_path)
        assert res["finite_verified"] is True and res["rows"] == 3

        bad_pq = Path(tmpdir) / "bad.parquet"
        pq.write_table(
            pa.table(
                {
                    "feature_id": ["G1"],
                    "effect": [float("nan")],
                    "p_value": [0.01],
                    "q_value": [0.005],
                }
            ),
            bad_pq,
        )
        with pytest.raises(ValueError):
            validate_result_table(bad_pq)

    # Falsification probes + L3 corroboration + PII redaction preserving HGNC
    prim = [
        {
            "feature_id": f"GENE{i}",
            "effect": 2.0 if i < 6 else 0.05,
            "q_value": 0.01 if i < 6 else 0.8,
        }
        for i in range(60)
    ]
    lodo = {
        f"D{d}": [
            {
                "feature_id": r["feature_id"],
                "effect": 0.01 if (d == 0 and i < 5) else r["effect"],
                "q_value": 0.9 if (d == 0 and i < 5) else r["q_value"],
            }
            for i, r in enumerate(prim)
        ]
        for d in range(4)
    }
    lodo_res = run_lodo_probe(prim, lodo)
    assert lodo_res["status"] == "failed"

    amb_counts = {f"GENE{i}": (500 if i < 6 else 1) for i in range(60)}
    assert run_ambient_probe(prim, amb_counts)["status"] == "failed"
    assert (
        run_depth_probe(
            prim[:20],
            [float(1000 + 10 * i) for i in range(20)],
            ["ctrl"] * 10 + ["stim"] * 10,
        )["status"]
        == "failed"
    )
    assert (
        run_depth_probe(
            prim[:20],
            [1000.0, 2000.0, 1000.0, 2000.0] * 5,
            ["ctrl", "ctrl", "stim", "stim"] * 5,
        )["status"]
        == "passed"
    )
    assert run_null_probe(list(np.linspace(0.01, 0.99, 100)))["status"] == "passed"
    assert run_null_probe([0.005] * 5 + [0.5] * 95, alpha=0.01)["status"] == "failed"
    comp_res = run_composition_probe(
        {
            "ctrl": {"CD4": [0.7, 0.72, 0.68], "Myeloid": [0.3, 0.28, 0.32]},
            "stim": {"CD4": [0.2, 0.22, 0.18], "Myeloid": [0.8, 0.78, 0.82]},
        }
    )
    assert (
        comp_res["status"] == "failed" and "cell_type_composition_confounding" in comp_res["holds"]
    )

    cleaned = redact_pii_preserve_genes(
        "Patient MRN-99281 (donor D_CANARY_01) upregulates TP53 and CXCR4",
        private_identifiers=["D_CANARY_01"],
    )
    assert "MRN-99281" not in cleaned and "D_CANARY_01" not in cleaned
    assert "TP53" in cleaned and "CXCR4" in cleaned

    holds = validate_claim_scope(
        claim_type="perturbation_causal",
        design_kind="observational",
        calibration_status="calibrated_L2",
        requested_tier="L2",
    )
    assert sorted(holds) == [
        "causal_claim_requires_perturbation_design",
        "v2_prospective_authority_retired",
    ]
    assert validate_claim_scope(
        claim_type="perturbation_causal",
        design_kind="observational",
        calibration_status="operator_acknowledged_L1",
        requested_tier="L1",
    ) == ["causal_claim_requires_perturbation_design"]
    assert (
        validate_claim_scope(
            claim_type="perturbation_causal",
            design_kind="perturbation",
            calibration_status="operator_acknowledged_L1",
            requested_tier="L1",
        )
        == []
    )

    ext_rows = [
        {
            "feature_id": f"GENE{i}",
            "effect": 1.8 if i < 6 else 0.02,
            "p_value": 0.002 if i < 6 else 0.7,
            "q_value": 0.02 if i < 6 else 0.8,
        }
        for i in range(60)
    ]
    l3 = corroborate_external_cohort(
        primary_rows=prim,
        external_rows=ext_rows,
        claim_type="differential_expression",
    )
    assert l3["corroborated"] is True

    # Phase 2 critic & multiplicity regressions
    # 1) operator_acknowledged_L1 CANNOT support L2/L3 claims
    holds_l1 = validate_claim_scope(
        claim_type="differential_expression",
        design_kind="observational",
        calibration_status="operator_acknowledged_L1",
        requested_tier="L2",
    )
    assert "uncalibrated_kernel_cannot_support_L2_or_L3" in holds_l1
    assert "v2_prospective_authority_retired" in holds_l1

    # 2) Positive claim_type with 0 primary hits cannot slip through null equivalence
    null_prim = [
        {"feature_id": f"GENE{i}", "effect": 0.01, "se": 0.1, "p_value": 0.9, "q_value": 0.95}
        for i in range(60)
    ]
    bad_pos = corroborate_external_cohort(
        primary_rows=null_prim, external_rows=null_prim, claim_type="differential_expression"
    )
    assert bad_pos["corroborated"] is False

    # 3) null_finding requires valid positive SE proving TOST equivalence within MDE
    no_se_null = [
        {"feature_id": f"GENE{i}", "effect": 0.01, "p_value": 0.9, "q_value": 0.95}
        for i in range(60)
    ]
    assert (
        corroborate_external_cohort(
            primary_rows=no_se_null, external_rows=no_se_null, claim_type="null_finding"
        )["corroborated"]
        is False
    )
    assert (
        corroborate_external_cohort(
            primary_rows=null_prim, external_rows=null_prim, claim_type="null_finding"
        )["corroborated"]
        is True
    )

    # 4) Primary-dominated noise without external p <= 0.05 fails positive L3 corroboration
    weak_ext = [
        {
            "feature_id": f"GENE{i}",
            "effect": 0.05,
            "se": 0.5,
            "p_value": 0.6 if i < 6 else 0.7,
            "q_value": 0.9,
        }
        for i in range(60)
    ]
    assert (
        corroborate_external_cohort(
            primary_rows=[{**r, "se": 0.01} for r in prim],
            external_rows=weak_ext,
            claim_type="differential_expression",
        )["corroborated"]
        is False
    )

    # 5) Multiplicity validator allows NULL on status='filtered' rows & rejects NaN on 'estimated'
    from devharness.bio.multiplicity import validate_dataframe_integrity

    df_filt = pd.DataFrame(
        {
            "feature_id": ["G1", "G2"],
            "status": ["estimated", "filtered"],
            "effect": [1.2, float("nan")],
            "p_value": [0.01, float("nan")],
            "q_value": [0.02, float("nan")],
        }
    )
    assert validate_dataframe_integrity(df_filt)["finite_verified"] is True

    # 6) Measurement rejects bad effective_lengths & accepts standalone .mtx
    with tempfile.TemporaryDirectory(prefix="dh_mtx_") as td:
        tp = Path(td)
        bad_h5 = tp / "tx.h5ad"
        ad.AnnData(X=np.ones((4, 3), dtype=np.float32)).write_h5ad(bad_h5)
        bad_len = tp / "bad_len.csv"
        pd.DataFrame([[-1.0, 100.0, 200.0]] * 4).to_csv(bad_len, index=False)
        with pytest.raises(ValueError, match="strictly positive"):
            inspect_expression_artifact(
                bad_h5,
                declared_class="length_scaled_expected_counts",
                effective_lengths_path=bad_len,
            )
        mtx_file = tp / "raw.mtx"
        mtx_file.write_text(
            "%%MatrixMarket matrix coordinate integer general\n3 4 2\n1 1 5\n2 3 8\n",
            encoding="utf-8",
        )
        assert inspect_expression_artifact(mtx_file).count_1_verified is True


def test_critic_nan_qvalue_and_pii_regex_regressions() -> None:
    # 1) 60-feature null_finding with NaN / inf / out-of-range / None q_value MUST fail closed
    valid_null = [
        {"feature_id": f"G{i}", "effect": 0.01, "se": 0.05, "p_value": 0.85, "q_value": 0.90}
        for i in range(60)
    ]
    assert (
        corroborate_external_cohort(
            primary_rows=valid_null, external_rows=valid_null, claim_type="null_finding"
        )["corroborated"]
        is True
    )
    all_nan_q = [
        {"feature_id": f"G{i}", "effect": 0.01, "se": 0.05, "q_value": float("nan")}
        for i in range(60)
    ]
    res_all_nan = corroborate_external_cohort(
        primary_rows=all_nan_q, external_rows=all_nan_q, claim_type="null_finding"
    )
    assert res_all_nan["corroborated"] is False
    assert res_all_nan["mode"] == "null_equivalence"
    assert res_all_nan["invalid_q_value"] is True
    assert res_all_nan["reason"] == "invalid_or_missing_q_value"

    for bad_q in (float("nan"), float("inf"), float("-inf"), -0.05, 1.2, None):
        mutated = [dict(r) for r in valid_null]
        mutated[12]["q_value"] = bad_q
        r_p = corroborate_external_cohort(
            primary_rows=mutated, external_rows=valid_null, claim_type="null_finding"
        )
        r_e = corroborate_external_cohort(
            primary_rows=valid_null, external_rows=mutated, claim_type="null_finding"
        )
        assert r_p["corroborated"] is False and r_p["reason"] == "invalid_or_missing_q_value"
        assert r_e["corroborated"] is False and r_e["reason"] == "invalid_or_missing_q_value"

    # Positive discovery also rejects invalid q_value / effect / non-positive se without crashing
    prim_pos = [
        {
            "feature_id": f"G{i}",
            "effect": 2.0 if i < 6 else 0.05,
            "se": float("nan") if i == 0 else 0.2,
            "q_value": 0.01 if i < 6 else 0.8,
        }
        for i in range(60)
    ]
    ext_pos = [
        {
            "feature_id": f"G{i}",
            "effect": 1.8 if i < 6 else 0.02,
            "se": None if i == 0 else 0.2,
            "p_value": 0.002 if i < 6 else 0.7,
            "q_value": 0.02 if i < 6 else 0.8,
        }
        for i in range(60)
    ]
    # Complete-separation se=None/NaN on positive discovery remains allowed
    assert (
        corroborate_external_cohort(
            primary_rows=prim_pos, external_rows=ext_pos, claim_type="differential_expression"
        )["corroborated"]
        is True
    )
    bad_pos_q = [dict(r) for r in prim_pos]
    bad_pos_q[25]["q_value"] = float("nan")
    r_bpq = corroborate_external_cohort(
        primary_rows=bad_pos_q, external_rows=ext_pos, claim_type="differential_expression"
    )
    assert r_bpq["corroborated"] is False and r_bpq["reason"] == "invalid_or_missing_q_value"

    # 2) PII regex redacts JSON-quoted, spaced, [-_]id, URL-encoded, dob, and undelimited IDs
    for payload, canary in (
        ('{"patient_id": "CANARY-9911"}', "CANARY-9911"),
        ('{"mrn_id": "9911-SECRET"}', "9911-SECRET"),
        ('{"subject_id": "SUBJ-9911"}', "SUBJ-9911"),
        ("dob=1985-04-12", "1985-04-12"),
        ("dob: 1985-04-12", "1985-04-12"),
        ("patient-id=CANARY-9911", "CANARY-9911"),
        ("MRN 9911-SECRET", "9911-SECRET"),
        ('patient_id="CANARY 9911"', "CANARY"),
        ("patient_id%3DCANARY-9911", "CANARY-9911"),
        ("MRN12345", "12345"),
        ("patient001", "patient001"),
    ):
        scrubbed = redact_pii_preserve_genes(payload)
        assert canary not in scrubbed, f"Leaked {canary} from {payload!r} -> {scrubbed!r}"

    # Legitimate biological terms strictly preserved
    bio_terms = "Patients with TP53 mRNA, pre-mRNA, MRNIP, and mRNA-seq profiles"
    assert redact_pii_preserve_genes(bio_terms) == bio_terms


def test_count_1_large_matrix_vmr_and_zero_false_positives() -> None:
    rng = np.random.default_rng(2026)
    with tempfile.TemporaryDirectory(prefix="dh_c1_large_") as td:
        tp = Path(td)
        # 1) 5000x300 rounded log1p(CPM) / log1p(CP10K) / log2(1+x) MUST FAIL COUNT-1
        ng, ns = 5000, 300
        mu_g = rng.uniform(5.0, 400.0, size=(ng, 1))
        raw_bulk = rng.negative_binomial(10.0, 10.0 / (10.0 + mu_g), size=(ng, ns)).astype(np.int64)
        lib = raw_bulk.sum(axis=0, keepdims=True)
        transforms = {
            "log1p_cpm": np.rint(np.log1p(raw_bulk / lib * 1e6)).astype(np.int64),
            "log1p_cp10k": np.rint(np.log1p(raw_bulk / lib * 1e4)).astype(np.int64),
            "log2_1p": np.rint(np.log2(1.0 + raw_bulk / lib * 1e4)).astype(np.int64),
        }
        for name, mat in transforms.items():
            h5_p = tp / f"large_{name}.h5ad"
            ad.AnnData(X=mat.T).write_h5ad(h5_p)
            insp_h5 = inspect_expression_artifact(h5_p)
            assert insp_h5.count_1_verified is False and insp_h5.suspected_transform is True

            csv_p = tp / f"large_{name}.csv"
            df_c = pd.DataFrame(mat, columns=[f"S{i}" for i in range(ns)])
            df_c.insert(0, "gene", [f"G{i}" for i in range(ng)])
            df_c.to_csv(csv_p, index=False)
            insp_csv = inspect_expression_artifact(csv_p)
            assert insp_csv.count_1_verified is False and insp_csv.suspected_transform is True

        # 2) Strided feature sampling catches 2000 Poisson(0.5) prefix + 3000 log1p(CPM) tail
        prefix = rng.poisson(0.5, size=(2000, 12)).astype(np.int64)
        tail_raw = rng.negative_binomial(10.0, 10.0 / 80.0, size=(3000, 12)).astype(np.int64)
        tail_log = np.rint(np.log1p(tail_raw / tail_raw.sum(axis=0, keepdims=True) * 1e6)).astype(
            np.int64
        )
        combo_h5 = tp / "prefix_tail.h5ad"
        ad.AnnData(X=np.vstack([prefix, tail_log]).T).write_h5ad(combo_h5)
        insp_combo = inspect_expression_artifact(combo_h5)
        assert insp_combo.count_1_verified is False and insp_combo.suspected_transform is True

        # 3) 0 FPs on raw 5000x300 bulk NB, sparse scRNA UMI, and small-dense Poisson(6..8)
        raw_h5 = tp / "raw_5000x300.h5ad"
        ad.AnnData(X=raw_bulk.T).write_h5ad(raw_h5)
        assert inspect_expression_artifact(raw_h5).count_1_verified is True

        for n_cells, n_genes in ((500, 500), (2000, 1000), (100, 5000)):
            mu_sc = rng.exponential(0.3, size=(1, n_genes))
            lib_sc = rng.lognormal(0.0, 0.5, size=(n_cells, 1))
            sc_mat = sp.csr_matrix(rng.poisson(mu_sc * lib_sc).astype(np.int64))
            sc_h5 = tp / f"sc_{n_cells}x{n_genes}.h5ad"
            ad.AnnData(X=sc_mat).write_h5ad(sc_h5)
            assert inspect_expression_artifact(sc_h5).count_1_verified is True

        for mu_p in (6.0, 7.0, 8.0):
            for sh in ((20, 4), (50, 4), (100, 2)):
                for seed in range(5):
                    rp = np.random.default_rng(900 + int(mu_p * 10) + sh[0] + seed)
                    p_h5 = tp / "pois_small.h5ad"
                    ad.AnnData(X=rp.poisson(mu_p, size=sh).astype(np.int64)).write_h5ad(p_h5)
                    assert inspect_expression_artifact(p_h5).count_1_verified is True


def test_stage2_measurement_outlier_hybrid_int8_and_critic_pii_regressions() -> None:
    rng = np.random.default_rng(202605)
    with tempfile.TemporaryDirectory(prefix="dh_stage2_meas_") as td:
        tp = Path(td)
        ng, ns = 5000, 300
        mu_g = rng.uniform(5.0, 400.0, size=(ng, 1))
        raw_bulk = rng.negative_binomial(10.0, 10.0 / (10.0 + mu_g), size=(ng, ns)).astype(np.int64)
        lib = raw_bulk.sum(axis=0, keepdims=True)
        log_cpm = np.rint(np.log1p(raw_bulk / lib * 1e6)).astype(np.int64)

        # 1) Single-entry mat[0,0]=25 kill-switch bypass on 295x5000 rounded log1p(CPM) -> CAUGHT
        m_spike = log_cpm.T[:295].copy()
        m_spike[0, 0] = 25
        p_spike = tp / "rounded_spike25.h5ad"
        ad.AnnData(X=m_spike).write_h5ad(p_spike)
        insp_spike = inspect_expression_artifact(p_spike)
        assert insp_spike.count_1_verified is False and insp_spike.suspected_transform is True

        # 2) Hybrid 5 raw NB(100) rows + 295 rounded log1p(CPM) rows (both orientations) -> CAUGHT
        raw_5 = rng.negative_binomial(10.0, 10.0 / 110.0, size=(5, ng)).astype(np.int64)
        m_hyb = np.vstack([raw_5, log_cpm.T[:295]])
        for tag, mat_h in (("obs_x_var", m_hyb), ("var_x_obs", m_hyb.T)):
            p_hyb = tp / f"hybrid_{tag}.h5ad"
            ad.AnnData(X=mat_h).write_h5ad(p_hyb)
            insp_h = inspect_expression_artifact(p_hyb)
            assert insp_h.count_1_verified is False and insp_h.suspected_transform is True

        # 3) Sparse scRNA rounded log1p(CP10K) with single outlier mat[0,0]=25 -> CAUGHT
        mu_sc = rng.exponential(0.3, size=(1, 1000))
        lib_sc = rng.lognormal(0.0, 0.5, size=(500, 1))
        sc_raw = rng.poisson(mu_sc * lib_sc).astype(np.int64)
        sc_log = np.rint(
            np.log1p(sc_raw / np.maximum(sc_raw.sum(axis=1, keepdims=True), 1) * 1e4)
        ).astype(np.int64)
        sc_log[0, 0] = 25
        p_sc_log = tp / "sc_log_spike25.h5ad"
        ad.AnnData(X=sp.csr_matrix(sc_log)).write_h5ad(p_sc_log)
        insp_sc_log = inspect_expression_artifact(p_sc_log)
        assert insp_sc_log.count_1_verified is False and insp_sc_log.suspected_transform is True

        # 4) Late-row floats in X (row >= 128) still auto-discover layers/counts
        x_late = np.zeros((200, 20), dtype=np.float32)
        x_late[128:, :] = 1.37
        ad_late = ad.AnnData(X=sp.csr_matrix(x_late))
        ad_late.layers["counts"] = sp.csr_matrix(rng.poisson(5.0, size=(200, 20)).astype(np.int32))
        p_late = tp / "late_float.h5ad"
        ad_late.write_h5ad(p_late)
        insp_late = inspect_expression_artifact(p_late)
        assert insp_late.selected_layer == "counts" and insp_late.count_1_verified is True

        # 5) 0 FPs on int8/uint8 Poisson(6/10), Poisson(4..10), raw bulk NB, and raw scRNA UMI
        for dt, mu_val in ((np.int8, 6.0), (np.uint8, 6.0), (np.uint8, 10.0)):
            for seed in range(10):
                r_dt = np.random.default_rng(3100 + int(mu_val * 10) + seed)
                x_dt = r_dt.poisson(mu_val, size=(200, 200)).astype(dt)
                p_dt = tp / f"pois_{dt.__name__}_{int(mu_val)}_{seed}.h5ad"
                ad.AnnData(X=sp.csr_matrix(x_dt)).write_h5ad(p_dt)
                assert inspect_expression_artifact(p_dt).count_1_verified is True

        p_raw_bulk = tp / "raw_bulk.h5ad"
        ad.AnnData(X=raw_bulk.T).write_h5ad(p_raw_bulk)
        assert inspect_expression_artifact(p_raw_bulk).count_1_verified is True

        p_raw_sc = tp / "raw_sc.h5ad"
        ad.AnnData(X=sp.csr_matrix(sc_raw)).write_h5ad(p_raw_sc)
        assert inspect_expression_artifact(p_raw_sc).count_1_verified is True

    # 6) critic.py case-insensitive token-bounded private IDs, JSON arrays/nested, spaced labels
    for payload, canary, pids in (
        ("TP53 clinic_alpha_9911 response", "clinic_alpha_9911", ("CLINIC_ALPHA_9911",)),
        ("CLINIC%5FALPHA%5F9911", "CLINIC", ("CLINIC_ALPHA_9911",)),
        ('{"patient_id": ["CANARY-9911"]}', "CANARY-9911", ()),
        ('{"mrn_id": ["9911-SECRET"]}', "9911-SECRET", ()),
        ('{"dob": ["1985-04-12"]}', "1985-04-12", ()),
        ('{"patient": {"id": "CANARY-9911"}}', "CANARY-9911", ()),
        ("TP53 donor id=SECRET_X99", "SECRET_X99", ()),
        ("patient id=PT_8821", "PT_8821", ()),
        ("subject id: SUBJ_42", "SUBJ_42", ()),
        ("sample id=SMP_77", "SMP_77", ()),
        ("date_of_birth=1985-04-12", "1985-04-12", ()),
        ("subject 9911-SECRET", "9911-SECRET", ()),
        ("donor 9911-SECRET", "9911-SECRET", ()),
        ('patient_id="\nCANARY-9911"', "CANARY-9911", ()),
    ):
        scrubbed = redact_pii_preserve_genes(payload, private_identifiers=pids)
        assert canary not in scrubbed, f"Leaked {canary!r} from {payload!r} -> {scrubbed!r}"

    # 64-hex SHA-256 containing short hex donor ID 'd00' MUST NOT be corrupted
    for digest in (
        "055c3fd00762a1b2c3d4e5f67890abcdef1234567890abcdef1234567890abcd",
        "d00762a1b2c3d4e5f67890abcdef1234567890abcdef1234567890abcdef0123",
        "055c3f762a1b2c3d4e5f67890abcdef1234567890abcdef1234567890abcdd00",
    ):
        assert redact_pii_preserve_genes(digest, private_identifiers=["d00"]) == digest

    # Benign relative filenames, formulas, and biological terms MUST stay intact
    for benign in (
        "data/sub/sample_counts.csv",
        "formula ~ arm + donor + batch",
        "Patients with TP53 mRNA, pre-mRNA, MRNIP, and mRNA-seq profiles",
    ):
        assert redact_pii_preserve_genes(benign) == benign

    # 7) critic null_finding rejects invalid explicit p_value & duplicate feature_id
    base_null = [
        {"feature_id": f"G{i}", "effect": 0.01, "se": 0.05, "p_value": 0.85, "q_value": 0.90}
        for i in range(60)
    ]
    for bad_p in (float("nan"), float("inf"), -0.5, 2.0, None):
        mut = [dict(r) for r in base_null]
        mut[5]["p_value"] = bad_p
        res_p = corroborate_external_cohort(
            primary_rows=mut, external_rows=base_null, claim_type="null_finding"
        )
        assert res_p["corroborated"] is False and res_p["reason"] == "invalid_or_missing_p_value"

    dup_prim = [dict(base_null[0]), *base_null]
    res_dup = corroborate_external_cohort(
        primary_rows=dup_prim, external_rows=base_null, claim_type="null_finding"
    )
    assert res_dup["corroborated"] is False and res_dup["reason"] == "duplicate_feature_id"


def test_stage2_p1_multiplicity_critic_measurement_and_design_regressions() -> None:
    from devharness.bio.critic import estimate_storey_pi1
    from devharness.bio.design import require_design_condition
    from devharness.bio.kernels.bulk_de import run_bulk_de
    from devharness.bio.multiplicity import validate_dataframe_integrity
    from devharness.interfaces.mcp_query import query_result_table

    rng = np.random.default_rng(202612)

    with tempfile.TemporaryDirectory(prefix="dh_stage2_p1_") as td:
        tp = Path(td)

        # 1) P1-1: Completely separated bulk_de gene -> Parquet -> validate & query succeed;
        #    NaN in core columns (effect/p/q/moran_i/activity_score) & Inf in se still fail!
        counts_sep = rng.negative_binomial(10.0, 10.0 / 110.0, size=(16, 8)).astype(float)
        counts_sep[0, :4] = 0.0
        counts_sep[0, 4:] = [120.0, 140.0, 130.0, 150.0]
        meta_sep = pd.DataFrame(
            {"donor_id": [f"D{i}" for i in range(8)], "arm": [0, 0, 0, 0, 1, 1, 1, 1]}
        )
        res_sep = run_bulk_de(
            counts_sep,
            [f"G{i}" for i in range(16)],
            meta_sep,
            formula="~ arm",
            target_term="arm",
        )
        assert res_sep["rows"][0]["status"] == "estimated" and res_sep["rows"][0]["se"] is None
        sep_pq = tp / "separated.parquet"
        pq.write_table(pa.Table.from_pandas(pd.DataFrame(res_sep["rows"])), sep_pq)
        val_sep = validate_result_table(sep_pq)
        assert val_sep["finite_verified"] is True and val_sep["rows"] == 16
        queried = query_result_table(sep_pq, limit=5)
        assert queried["total_rows"] == 16 and len(queried["rows"]) == 5

        for bad_df in (
            pd.DataFrame(
                {
                    "feature_id": ["G0"],
                    "status": ["estimated"],
                    "effect": [float("nan")],
                    "p_value": [0.01],
                    "q_value": [0.05],
                }
            ),
            pd.DataFrame(
                {
                    "feature_id": ["G0"],
                    "status": ["estimated"],
                    "effect": [1.5],
                    "se": [float("inf")],
                    "p_value": [0.01],
                    "q_value": [0.05],
                }
            ),
            pd.DataFrame(
                {
                    "feature_id": ["G0"],
                    "status": ["estimated"],
                    "moran_i": [float("nan")],
                    "p_value": [0.01],
                    "q_value": [0.05],
                }
            ),
            pd.DataFrame(
                {
                    "feature_id": ["TF1"],
                    "status": ["estimated"],
                    "activity_score": [float("nan")],
                    "p_value": [0.01],
                    "q_value": [0.05],
                }
            ),
        ):
            with pytest.raises(ValueError):
                validate_dataframe_integrity(bad_df)

        # 2) P1-4 + #150 P1 #6.2/#6.3 + P2 #7: critic p <= q, NFKC/Bidi/JSON/YAML PII, Storey pi1
        prim_inv = [
            {
                "feature_id": f"G{i}",
                "effect": 2.0 if i < 6 else 0.05,
                "p_value": 0.90 if i < 6 else 0.7,
                "q_value": 0.001 if i < 6 else 0.8,
            }
            for i in range(60)
        ]
        ext_inv = [
            {
                "feature_id": f"G{i}",
                "effect": 1.8 if i < 6 else 0.02,
                "p_value": 0.02 if i < 6 else 0.7,
                "q_value": 0.001 if i < 6 else 0.8,
            }
            for i in range(60)
        ]
        res_pos_inv = corroborate_external_cohort(
            primary_rows=prim_inv, external_rows=ext_inv, claim_type="differential_expression"
        )
        assert res_pos_inv["corroborated"] is False
        assert res_pos_inv["reason"] == "invalid_or_missing_p_value"

        null_inv = [
            {"feature_id": f"G{i}", "effect": 0.01, "se": 0.05, "p_value": 0.90, "q_value": 0.10}
            for i in range(60)
        ]
        res_null_inv = corroborate_external_cohort(
            primary_rows=null_inv, external_rows=null_inv, claim_type="null_finding"
        )
        assert res_null_inv["corroborated"] is False
        assert res_null_inv["reason"] == "invalid_or_missing_p_value"

        for bad_lam in (0.0, 1.0, -0.2, 1.5, float("nan")):
            with pytest.raises(ValueError, match="lam"):
                estimate_storey_pi1([0.1, 0.2, 0.8], lam=bad_lam)
        for bad_pvals in ([-0.01, 0.5], [0.2, 1.05], [0.1, float("nan")]):
            with pytest.raises(ValueError, match="p-values"):
                estimate_storey_pi1(bad_pvals, lam=0.5)

        for payload, canary, pids in (
            ("\uff4d\uff52\uff4e\uff1d\uff11\uff12\uff13\uff14\uff15\uff16", "123456", ()),
            ("mr\u200bn=123456", "123456", ()),
            ("mr\u202en=123456", "123456", ()),
            ("p\u202eatient_id=PT_LIT99", "PT_LIT99", ()),
            ("123-\u202e45-6789", "45-6789", ()),
            ("mr%00n=998877", "998877", ()),
            ("mr%E2%80%AEn=99887766", "99887766", ()),
            ("pa\u034ftient_id=PT_66666", "PT_66666", ()),
            ("DNR\u202e_SECRET_42", "SECRET_42", ("DNR_SECRET_42",)),
            ('{"donors": ["DNR_X1", "DNR_X2"]}', "DNR_X1", ()),
            ('{"patient_ids": ["PT_ALPHA1", "PT_BETA2"]}', "PT_BETA2", ()),
            ('{"patient": {"a": {"b": {"id": "DEEP_PT_42"}}}}', "DEEP_PT_42", ()),
            ('{"patient": "O\\"Brien, SecretName"}', "SecretName", ()),
            ("patient_id:\n  - PT_YAML_01\n  - PT_YAML_02", "PT_YAML_01", ()),
            ("patient_name: Jane Doe", "Doe", ()),
            ("patient+id=PT_PLUS99", "PT_PLUS99", ()),
            ("patient_id=PT+PLUS88", "PLUS88", ()),
        ):
            scrubbed = redact_pii_preserve_genes(payload, private_identifiers=pids)
            assert canary not in scrubbed, f"Leaked {canary!r} from {payload!r} -> {scrubbed!r}"
        for benign in (
            "Patients with TP53 mRNA, pre-mRNA, MRNIP, and mRNA-seq profiles",
            "plan_sha256",
            "data/sub/sample_counts.csv",
            "formula ~ arm + donor + batch",
        ):
            assert redact_pii_preserve_genes(benign) == benign

        # 3) P1-5: COUNT-1 bypasses closed AND 10/10 sparse Poisson(3) / NB(3, 10) 0-FP
        ng, ns = 500, 24
        mu = rng.uniform(10.0, 400.0, size=(ng, 1))
        lib_m = rng.lognormal(0.0, 0.3, size=(1, ns))
        raw_nb = rng.negative_binomial(10.0, 10.0 / (10.0 + mu * lib_m), size=(ng, ns)).astype(
            np.int64
        )
        lib = raw_nb.sum(axis=0, keepdims=True)

        # 5/5 seeds of sqrt & Anscombe transforms caught
        for seed in range(5):
            rs_tx = np.random.default_rng(7100 + seed)
            mu_s = rs_tx.uniform(10.0, 400.0, size=(400, 1))
            lm_s = rs_tx.lognormal(0.0, 0.3, size=(1, 20))
            rb_s = rs_tx.negative_binomial(10.0, 10.0 / (10.0 + mu_s * lm_s), size=(400, 20))
            for tag, tx_mat in (
                ("sqrt", np.rint(np.sqrt(rb_s)).astype(np.int64)),
                ("anscombe", np.rint(2.0 * np.sqrt(rb_s + 3.0 / 8.0)).astype(np.int64)),
            ):
                p_tx = tp / f"{tag}_{seed}.h5ad"
                ad.AnnData(X=tx_mat.T).write_h5ad(p_tx)
                insp_tx = inspect_expression_artifact(p_tx)
                assert insp_tx.count_1_verified is False and insp_tx.suspected_transform is True

        cpm_int = np.rint(raw_nb / lib * 1e6).astype(np.int64)
        bypass_mats = {
            "3log2": np.rint(3.0 * np.log2(1.0 + raw_nb)).astype(np.int64),
            "10log2": np.rint(10.0 * np.log2(1.0 + raw_nb)).astype(np.int64),
            "10log1p_cp10k": np.rint(10.0 * np.log1p(raw_nb / lib * 1e4)).astype(np.int64),
            "log2_plus25": np.rint(np.log2(1.0 + raw_nb) + 25.0).astype(np.int64),
            "cp500": np.rint(raw_nb / lib * 500.0).astype(np.int64),
            "hvg_cpm": cpm_int[np.argsort(cpm_int.var(axis=1))[-200:]],
        }
        for name, mat_b in bypass_mats.items():
            p_b = tp / f"byp_{name}.h5ad"
            ad.AnnData(X=mat_b.T).write_h5ad(p_b)
            insp_b = inspect_expression_artifact(p_b)
            assert insp_b.count_1_verified is False and insp_b.suspected_transform is True, name

        # CSV path for round(10*log2(1+x))
        p_10log2_csv = tp / "byp_10log2.csv"
        df_10log2 = pd.DataFrame(bypass_mats["10log2"], columns=[f"S{i}" for i in range(ns)])
        df_10log2.insert(0, "gene", [f"G{i}" for i in range(ng)])
        df_10log2.to_csv(p_10log2_csv, index=False)
        insp_10csv = inspect_expression_artifact(p_10log2_csv)
        assert insp_10csv.count_1_verified is False and insp_10csv.suspected_transform is True

        # Sparse hybrid 97% round(log1p(CP10K)) + 3% entries=30
        sc_raw = rng.poisson(
            rng.exponential(0.3, size=(1, 1000)) * rng.lognormal(0.0, 0.5, size=(500, 1))
        ).astype(np.int64)
        sc_log = np.rint(
            np.log1p(sc_raw / np.maximum(sc_raw.sum(axis=1, keepdims=True), 1) * 1e4)
        ).astype(np.int64)
        nz_coords = np.argwhere(sc_log > 0)
        chosen = nz_coords[
            rng.choice(len(nz_coords), size=int(len(nz_coords) * 0.03), replace=False)
        ]
        sc_log[chosen[:, 0], chosen[:, 1]] = 30
        p_sc_hyb = tp / "sc_hyb97.h5ad"
        ad.AnnData(X=sp.csr_matrix(sc_log)).write_h5ad(p_sc_hyb)
        insp_hyb = inspect_expression_artifact(p_sc_hyb)
        assert insp_hyb.count_1_verified is False and insp_hyb.suspected_transform is True

        # Constant-sum float CPM declared length_scaled_expected_counts with constant 1000 lengths
        p_cpm_f = tp / "cpm_float.csv"
        df_cpm_f = pd.DataFrame(
            (raw_nb / lib * 1e6).astype(float), columns=[f"S{i}" for i in range(ns)]
        )
        df_cpm_f.insert(0, "gene", [f"G{i}" for i in range(ng)])
        df_cpm_f.to_csv(p_cpm_f, index=False)
        p_const_len = tp / "const_len.csv"
        pd.DataFrame(np.full((ng, ns), 1000.0)).to_csv(p_const_len, index=False)
        insp_cpm_tx = inspect_expression_artifact(
            p_cpm_f,
            declared_class="length_scaled_expected_counts",
            effective_lengths_path=p_const_len,
        )
        assert insp_cpm_tx.count_1_verified is False and insp_cpm_tx.suspected_transform is True

        # 10/10 seeds of genuine 50%-zero Poisson(3) and 45%-zero NB(3, 10) pass with 0 FPs
        for seed in range(10):
            rs_fp = np.random.default_rng(8200 + seed)
            m_p3 = np.where(rs_fp.random((200, 200)) < 0.50, 0, rs_fp.poisson(3.0, (200, 200)))
            p_p3 = tp / f"raw_z50_p3_{seed}.h5ad"
            ad.AnnData(X=sp.csr_matrix(m_p3.astype(np.int32))).write_h5ad(p_p3)
            assert inspect_expression_artifact(p_p3).count_1_verified is True

            m_nb3 = np.where(
                rs_fp.random((200, 200)) < 0.45,
                0,
                rs_fp.negative_binomial(10.0, 10.0 / 13.0, (200, 200)),
            )
            p_nb3 = tp / f"raw_z45_nb3_{seed}.h5ad"
            ad.AnnData(X=sp.csr_matrix(m_nb3.astype(np.int32))).write_h5ad(p_nb3)
            assert inspect_expression_artifact(p_nb3).count_1_verified is True

    # 4) P2 #1 & #2: require_design_condition rejects saturated I_4; check_answerability rejects
    #    4 donors x 5 tech reps with 4 donor-level params + within-unit lane as pseudoreplicated
    with pytest.raises(ValueError, match="zero_residual_df"):
        require_design_condition(np.eye(4))

    rep_rows = [
        {
            "donor_id": f"D{d_i}",
            "arm": "ctrl" if d_i < 2 else "stim",
            "sex": "F" if d_i % 2 == 0 else "M",
            "age": float([1.0, 2.0, 3.0, 1.0][d_i]),
            "lane": f"L{l_i}",
        }
        for d_i in range(4)
        for l_i in range(5)
    ]
    ans_pseudo = check_answerability(
        pd.DataFrame(rep_rows), formula="~ arm + sex + age + lane", target_column="arm"
    )
    assert ans_pseudo["answerable"] is False
    assert ans_pseudo["epistemic_state"] == "E_ABSTAIN"
    assert "pseudoreplicated_zero_unit_residual_df" in ans_pseudo["refusal_codes"]

    ok_rep_rows = [
        {
            "donor_id": f"D{d_i}",
            "arm": "ctrl" if d_i < 4 else "stim",
            "lane": f"L{l_i}",
        }
        for d_i in range(8)
        for l_i in range(5)
    ]
    ans_rep_ok = check_answerability(
        pd.DataFrame(ok_rep_rows), formula="~ arm + lane", target_column="arm"
    )
    assert ans_rep_ok["answerable"] is True
    assert ans_rep_ok["diagnostics"]["unit_residual_df"] == 6


def test_probes_and_critic_edge_case_regressions() -> None:
    import warnings

    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        # 1) run_composition_probe: constant separated & identical arms (0 warnings)
        comp_sep = run_composition_probe(
            {
                "ctrl": {"A": [0.0, 0.0, 0.0], "B": [1.0, 1.0, 1.0]},
                "stim": {"A": [0.5, 0.5, 0.5], "B": [0.5, 0.5, 0.5]},
            }
        )
        assert comp_sep["status"] == "failed"
        assert comp_sep["min_p_value"] == 0.0

        comp_eq = run_composition_probe(
            {
                "ctrl": {"A": [0.4, 0.4, 0.4], "B": [0.6, 0.6, 0.6]},
                "stim": {"A": [0.4, 0.4, 0.4], "B": [0.6, 0.6, 0.6]},
            }
        )
        assert comp_eq["status"] == "passed"
        assert comp_eq["min_p_value"] == 1.0

        # 2) run_depth_probe: non-finite -> inconclusive; constant finite -> passed, rho=0.0
        prim_hit = [{"feature_id": "G1", "effect": 2.0, "q_value": 0.01}]
        dp_nan = run_depth_probe(
            prim_hit, [1000.0, float("nan"), 5000.0, 6000.0], ["ctrl", "ctrl", "stim", "stim"]
        )
        assert dp_nan["status"] == "inconclusive"

        dp_const = run_depth_probe(
            prim_hit, [2000.0, 2000.0, 2000.0, 2000.0], ["ctrl", "ctrl", "stim", "stim"]
        )
        assert dp_const["status"] == "passed" and dp_const["spearman_rho"] == 0.0

        # 3) run_ambient_probe: empty primary -> inconclusive (no IndexError)
        assert run_ambient_probe([], {})["status"] == "inconclusive"

        assert not [w for w in rec if issubclass(w.category, RuntimeWarning)]

    # Out-of-range proportions in composition probe rejected
    with pytest.raises(ValueError, match="finite and in \\[0, 1\\]"):
        run_composition_probe({"ctrl": {"A": [-0.1, 0.5]}, "stim": {"A": [0.5, 0.5]}})

    # 4) critic.corroborate_external_cohort: extreme SE returns structured failure
    prim_c = [
        {
            "feature_id": f"G{i}",
            "status": "estimated",
            "effect": 2.0 if i < 6 else 0.05,
            "se": 1e-200 if i == 0 else 0.2,
            "p_value": 0.001 if i < 6 else 0.7,
            "q_value": 0.01 if i < 6 else 0.8,
        }
        for i in range(60)
    ]
    ext_c = [
        {
            "feature_id": f"G{i}",
            "status": "estimated",
            "effect": 1.8 if i < 6 else 0.02,
            "se": 0.2,
            "p_value": 0.002 if i < 6 else 0.7,
            "q_value": 0.02 if i < 6 else 0.8,
        }
        for i in range(60)
    ]
    corrob_extreme = corroborate_external_cohort(
        primary_rows=prim_c, external_rows=ext_c, claim_type="differential_expression"
    )
    assert corrob_extreme["corroborated"] is False
    assert corrob_extreme["reason"] == "invalid_or_underflowing_se_in_meta_pooling"


def test_commit_b_count1_storage_design_and_multiplicity_regressions() -> None:
    import json

    from devharness.bio.design import build_design_matrix
    from devharness.bio.kernels.dataset_transform import run_dataset_transform
    from devharness.bio.measurement import declares_count_transform
    from devharness.bio.storage import ChunkedExpressionStore

    rng = np.random.default_rng(202612)
    with tempfile.TemporaryDirectory(prefix="dh_cb_md_") as td:
        tp = Path(td)

        # 1) dataset_transform qc_filter & merge_cohorts preserve non-count taint
        raw_int = rng.poisson(5.0, size=(30, 20)).astype(np.int64)
        ad_t = ad.AnnData(X=sp.csr_matrix(raw_int))
        ad_t.uns["transformation"] = "log1p"
        ad_t.uns["representation"] = "imputed_expression"
        p_tainted = tp / "tainted.h5ad"
        ad_t.write_h5ad(p_tainted)
        p_qc = tp / "after_qc.h5ad"
        res_qc = run_dataset_transform(
            operation="qc_filter", expression_path=p_tainted, output_path=p_qc, min_counts=1
        )
        assert res_qc["count_1_verified"] is False
        assert inspect_expression_artifact(p_qc).count_1_verified is False

        ad_raw = ad.AnnData(X=sp.csr_matrix(rng.poisson(5.0, size=(30, 20)).astype(np.int64)))
        p_raw = tp / "raw.h5ad"
        ad_raw.write_h5ad(p_raw)
        p_merged = tp / "merged.h5ad"
        res_merge = run_dataset_transform(
            operation="merge_cohorts", expression_paths=[p_raw, p_tainted], output_path=p_merged
        )
        assert res_merge["count_1_verified"] is False
        assert inspect_expression_artifact(p_merged).count_1_verified is False

        # 2) Relabeling rounded log1p(CPM) or CP500 as length_scaled_expected_counts fails closed
        ng, ns = 500, 24
        mu = rng.uniform(10.0, 400.0, size=(ng, 1))
        raw_nb = rng.negative_binomial(10.0, 10.0 / (10.0 + mu), size=(ng, ns)).astype(np.int64)
        lib = raw_nb.sum(axis=0, keepdims=True)
        log_cpm = np.rint(np.log1p(raw_nb / lib * 1e6)).astype(np.int64)
        p_lcpm = tp / "lcpm.h5ad"
        ad.AnnData(X=log_cpm.T).write_h5ad(p_lcpm)
        p_len = tp / "eff_len.csv"
        pd.DataFrame(np.full((ns, ng), 1000.0)).to_csv(p_len, index=False)
        insp_tx_lcpm = inspect_expression_artifact(
            p_lcpm, declared_class="length_scaled_expected_counts", effective_lengths_path=p_len
        )
        assert insp_tx_lcpm.count_1_verified is False
        assert insp_tx_lcpm.measurement_class == "continuous_normalized"

        cp500 = np.rint(raw_nb / lib * 500.0).astype(np.int64)
        p_cp500 = tp / "cp500.h5ad"
        ad.AnnData(X=cp500.T).write_h5ad(p_cp500)
        assert (
            inspect_expression_artifact(
                p_cp500,
                declared_class="length_scaled_expected_counts",
                effective_lengths_path=p_len,
            ).count_1_verified
            is False
        )

        # 3) Expanded transform markers + H5AD devharness_transform + Zarr uns + rounded X
        for marker in (
            "continuous_normalized",
            "imputed",
            "rounded",
            "normalized",
            "tmm",
            "rle",
            "combat",
            "harmony",
            "batch_corrected",
            "cp10k",
            "log1p_cpm",
            "log1p_cp10k",
        ):
            assert declares_count_transform(marker, None) is True

        ad_dt = ad.AnnData(X=sp.csr_matrix(raw_int))
        ad_dt.uns["devharness_transform"] = {
            "representation": "normalized_expression",
            "transformation": "log1p",
        }
        p_dt = tp / "dt.h5ad"
        ad_dt.write_h5ad(p_dt)
        assert inspect_expression_artifact(p_dt).count_1_verified is False

        ad_z = ad.AnnData(X=sp.csr_matrix(raw_int))
        ad_z.uns["transformation"] = "log1p"
        p_z = tp / "tainted.zarr"
        ad_z.write_zarr(p_z)
        assert inspect_expression_artifact(p_z).count_1_verified is False

        sc_raw = rng.poisson(
            rng.exponential(0.3, size=(1, 1000)) * rng.lognormal(0.0, 0.5, size=(300, 1))
        ).astype(np.int64)
        sc_log_int = np.rint(
            np.log1p(sc_raw / np.maximum(sc_raw.sum(axis=1, keepdims=True), 1) * 1e4)
        ).astype(np.int64)
        ad_rx = ad.AnnData(X=sp.csr_matrix(sc_log_int))
        ad_rx.layers["counts"] = sp.csr_matrix(sc_raw)
        p_rx = tp / "rounded_x_raw_layer.h5ad"
        ad_rx.write_h5ad(p_rx)
        insp_rx = inspect_expression_artifact(p_rx)
        assert insp_rx.selected_layer == "counts" and insp_rx.count_1_verified is True

        # 4) storage.py: numeric H5AD Categorical, MTX dim mismatch, MTX out-of-bounds
        ad_cat = ad.AnnData(X=sp.csr_matrix(raw_int))
        ad_cat.obs["batch_num"] = pd.Categorical([1, 2] * 15)
        p_cat = tp / "int_cat.h5ad"
        ad_cat.write_h5ad(p_cat)
        st_cat = ChunkedExpressionStore(p_cat)
        assert st_cat.obs_frame["batch_num"].tolist()[:2] == ["1", "2"]

        mtx_dir = tp / "bad_mtx"
        mtx_dir.mkdir()
        (mtx_dir / "matrix.mtx").write_text(
            "%%MatrixMarket matrix coordinate integer general\n5 4 1\n1 1 5\n", encoding="utf-8"
        )
        (mtx_dir / "barcodes.tsv").write_text("B1\nB2\n", encoding="utf-8")
        (mtx_dir / "features.tsv").write_text("G1\nG2\n", encoding="utf-8")
        with pytest.raises(ValueError, match="dimensions"):
            ChunkedExpressionStore(mtx_dir)

        oob_mtx = tp / "oob.mtx"
        oob_mtx.write_text(
            "%%MatrixMarket matrix coordinate integer general\n3 3 1\n4 1 5\n", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="out of bounds"):
            list(ChunkedExpressionStore(oob_mtx).iter_csr_blocks())

        # 5) multiplicity: top-level JSON list & relative q < p check
        list_json = tp / "list_bad.json"
        list_json.write_text(
            json.dumps([{"feature_id": "G1", "p_value": 5.0, "q_value": -1.0}]), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="probability"):
            validate_result_table(list_json)

        from devharness.bio.multiplicity import validate_dataframe_integrity

        with pytest.raises(ValueError, match="Multiplicity invariant"):
            validate_dataframe_integrity(
                pd.DataFrame(
                    {
                        "feature_id": ["G1"],
                        "status": ["estimated"],
                        "effect": [1.0],
                        "p_value": [1e-13],
                        "q_value": [0.0],
                    }
                )
            )

    # 6) design.py: omitted target, C(target, Treatment(...)), NA cat, ~0+bool+cat, 3-level alias,
    #    within-(unit, target) pseudoreplication, and conflicting donor sex
    df_omit = pd.DataFrame(
        {
            "donor_id": [f"D{i}" for i in range(6)],
            "arm": ["c"] * 3 + ["t"] * 3,
            "batch": ["B1", "B2"] * 3,
        }
    )
    ans_omit = check_answerability(df_omit, formula="~ batch", target_column="arm")
    assert ans_omit["answerable"] is False
    assert "target_column_absent_from_formula" in ans_omit["refusal_codes"]

    df_treat = pd.DataFrame(
        {"donor_id": [f"D{i}" for i in range(6)], "age": [10, 10, 20, 20, 30, 40]}
    )
    ans_treat = check_answerability(
        df_treat,
        formula="~ C(age, Treatment(reference='10'))",
        target_column="age",
        min_units_per_arm=2,
    )
    assert ans_treat["answerable"] is False
    assert "insufficient_biological_units_per_arm" in ans_treat["refusal_codes"]

    with pytest.raises(ValueError, match="missing/NA"):
        build_design_matrix(
            "~ arm",
            pd.DataFrame({"donor_id": [f"D{i}" for i in range(4)], "arm": ["c", "c", "t", None]}),
        )

    dm_bool = build_design_matrix(
        "~ 0 + treated + batch",
        pd.DataFrame(
            {
                "donor_id": [f"D{i}" for i in range(6)],
                "treated": [False, False, False, True, True, True],
                "batch": ["B1", "B2"] * 3,
            }
        ),
    )
    assert np.linalg.matrix_rank(dm_bool) == dm_bool.shape[1] == 3

    df_3lvl = pd.DataFrame(
        {
            "donor_id": [f"D{i}" for i in range(6)],
            "arm": ["A", "A", "B", "B", "C", "C"],
            "batch": ["B1", "B2", "B1", "B2", "B3", "B3"],
        }
    )
    ans_3lvl = check_answerability(
        df_3lvl, formula="~ arm + batch", target_column="arm", batch_columns=["batch"]
    )
    assert ans_3lvl["answerable"] is False and ans_3lvl["alias_proof"] is not None

    paired_rep = pd.DataFrame(
        [
            {"donor_id": f"D{d}", "arm": arm, "rep": f"R{r}"}
            for d in range(4)
            for arm in ("ctrl", "stim")
            for r in range(3)
        ]
    )
    ans_paired_rep = check_answerability(
        paired_rep, formula="~ arm + C(donor_id)", target_column="arm"
    )
    assert ans_paired_rep["answerable"] is False
    assert "pseudoreplicated_within_unit_target" in ans_paired_rep["refusal_codes"]

    obs_conflict = pd.DataFrame({"donor_id": ["D1", "D1", "D2", "D2"], "sex": ["F", "M", "F", "F"]})
    forensics_c = donor_forensics(obs_conflict, unit_column="donor_id", sex_column="sex")
    assert "conflicting_sex_declarations" in forensics_c["findings"]
    assert forensics_c["sex_conflicting_donors"] == ["D1"]
