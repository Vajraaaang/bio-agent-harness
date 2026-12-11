"""Signed CI-verified kernel calibration manifests unblocking real confirmatory E5/L2."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Literal

import anndata as ad
import numpy as np
import pandas as pd
import scipy.sparse as sp

from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.snapshot import collect_bio_source_snapshot
from devharness.custody.canonical import (
    Digest,
    FrozenContract,
    NonemptyText,
    parse_strict_json,
    utc_now_iso,
)
from devharness.custody.trust import sign_detached, verify_detached

MANIFEST_PATH = Path(__file__).resolve().parent / "calibration" / "manifests.json"
PINNED_CALIBRATOR_PUBLIC_KEYS: dict[str, str] = {
    "devharness-ci-calibrator-v2": (
        "-----BEGIN PUBLIC KEY-----\n"
        "MCowBQYDK2VwAyEA7pkr4FoJmN0vEcbY86w0wG7z6UIe2XzFf8U2lGJLVBY=\n"
        "-----END PUBLIC KEY-----\n"
    ),
}


class CalibrationEntry(FrozenContract):
    """Verified calibration packet binding (kernel_id, runtime_digest, design_regime) -> L2."""

    kernel_id: NonemptyText
    runtime_digest: Digest
    design_regime: NonemptyText
    calibration_status: Literal["calibrated_L2"] = "calibrated_L2"
    null_fpr: float
    empirical_fdr: float
    empirical_power: float
    n_genes: int
    n_donors: int
    seed: int
    evaluated_at: NonemptyText


class CalibrationManifest(FrozenContract):
    """Ed25519-signed collection of calibrated kernel regime packets."""

    schema_version: Literal["devharness.calibration/2"] = "devharness.calibration/2"
    calibrator_key_id: NonemptyText
    calibrator_public_key_pem: NonemptyText
    entries: tuple[CalibrationEntry, ...]
    signature: NonemptyText


def sign_calibration_manifest(
    *,
    entries: list[CalibrationEntry],
    key_id: str,
    private_key_pem: str,
    public_key_pem: str,
) -> CalibrationManifest:
    """Create and sign a CalibrationManifest with an Ed25519 calibrator key."""
    payload = {
        "schema_version": "devharness.calibration/2",
        "calibrator_key_id": key_id,
        "entries": [e.model_dump(mode="json") for e in entries],
    }
    sig = sign_detached(payload, private_key_pem)
    return CalibrationManifest(
        calibrator_key_id=key_id,
        calibrator_public_key_pem=public_key_pem,
        entries=tuple(entries),
        signature=sig,
    )


def verify_calibration_manifest(
    manifest: CalibrationManifest,
    *,
    pinned_keys: dict[str, str] | None = None,
) -> str:
    """Verify Ed25519 signature against pinned calibrator keys and return key fingerprint."""
    trusted = PINNED_CALIBRATOR_PUBLIC_KEYS if pinned_keys is None else pinned_keys
    pinned_pem = trusted.get(manifest.calibrator_key_id)
    if pinned_pem is None or pinned_pem.strip() != manifest.calibrator_public_key_pem.strip():
        raise PermissionError(
            f"Calibrator key {manifest.calibrator_key_id!r} is not pinned in trusted registry"
        )
    payload = {
        "schema_version": manifest.schema_version,
        "calibrator_key_id": manifest.calibrator_key_id,
        "entries": [e.model_dump(mode="json") for e in manifest.entries],
    }
    return verify_detached(payload, manifest.signature, pinned_pem)


def load_calibration_manifest(path: Path = MANIFEST_PATH) -> CalibrationManifest | None:
    """Load and cryptographically verify the committed calibration manifest if present."""
    if not path.exists():
        return None
    data = parse_strict_json(path.read_bytes())
    manifest = CalibrationManifest.model_validate(data)
    verify_calibration_manifest(manifest)
    return manifest


def lookup_calibration_status(
    *,
    kernel_id: str,
    design_regime: str,
    manifest: CalibrationManifest | None = None,
    runtime_digest: str | None = None,
    operator_acknowledged_l1: bool = False,
) -> Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"]:
    """Resolve verified calibration status for (kernel_id, runtime_digest, design_regime)."""
    digest = runtime_digest or str(collect_bio_source_snapshot()["snapshot_sha256"])
    loaded = manifest if manifest is not None else load_calibration_manifest()
    if loaded is not None:
        verify_calibration_manifest(loaded)
        for entry in loaded.entries:
            if (
                entry.kernel_id == kernel_id
                and entry.runtime_digest == digest
                and entry.design_regime == design_regime
            ):
                return entry.calibration_status
    if operator_acknowledged_l1:
        return "operator_acknowledged_L1"
    return "uncalibrated_L1"


def _simulate_nb_cohort(
    *, n_genes: int, n_donors: int, seed: int, with_signal: bool
) -> tuple[np.ndarray, pd.DataFrame, np.ndarray]:
    rng = np.random.default_rng(seed)
    half = n_donors // 2
    arms = np.array([0] * half + [1] * (n_donors - half), dtype=int)
    donors = [f"donor_{i:02d}" for i in range(n_donors)]
    meta = pd.DataFrame({"donor_id": donors, "arm": arms})
    base_mu = rng.uniform(40.0, 400.0, size=n_genes)
    theta = rng.uniform(8.0, 25.0, size=n_genes)
    is_de = np.zeros(n_genes, dtype=bool)
    if with_signal:
        is_de[: max(10, n_genes // 10)] = True
    counts = np.zeros((n_genes, n_donors), dtype=np.int64)
    lib_mult = rng.uniform(0.85, 1.15, size=n_donors)
    for g in range(n_genes):
        for j in range(n_donors):
            fc = 3.0 if (is_de[g] and arms[j] == 1) else 1.0
            mean = base_mu[g] * lib_mult[j] * fc
            p = theta[g] / (theta[g] + mean)
            counts[g, j] = int(rng.negative_binomial(theta[g], p))
    return counts, meta, is_de


def _simulate_scrna_h5ad(
    path: Path, *, n_cells: int, n_genes: int, n_donors: int, seed: int, with_signal: bool
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    donor_ids = [f"DONOR_{i % n_donors:02d}" for i in range(n_cells)]
    arms = ["ctrl" if (i % n_donors) < (n_donors // 2) else "stim" for i in range(n_cells)]
    base_mu = rng.uniform(1.5, 8.0, size=n_genes)
    is_de = np.zeros(n_genes, dtype=bool)
    if with_signal:
        is_de[: max(8, n_genes // 10)] = True
    donor_shift = {f"DONOR_{d:02d}": float(rng.uniform(0.85, 1.15)) for d in range(n_donors)}
    mat = np.zeros((n_cells, n_genes), dtype=np.int64)
    for row_i, (d_id, arm) in enumerate(zip(donor_ids, arms, strict=True)):
        fc = np.where(is_de & (arm == "stim"), 3.2, 1.0)
        lam = base_mu * donor_shift[d_id] * fc
        mat[row_i] = rng.poisson(lam)
    adata = ad.AnnData(X=sp.csr_matrix(mat.astype(np.float32)))
    adata.var_names = [f"GENE_{i:04d}" for i in range(n_genes)]
    adata.obs = pd.DataFrame(
        {"donor_id": donor_ids, "arm": arms, "cell_type": ["PBMC"] * n_cells},
        index=[f"c_{i}" for i in range(n_cells)],
    )
    adata.write_h5ad(path)
    return is_de


def run_nb_calibration_suite(
    *,
    key_id: str,
    private_key_pem: str,
    public_key_pem: str,
    runtime_digest: str | None = None,
    seed: int = 2026,
) -> CalibrationManifest:
    """Execute independent multi-seed NB & scRNA pseudobulk calibration suites -> L2 manifest."""
    digest = runtime_digest or str(collect_bio_source_snapshot()["snapshot_sha256"])

    # 1) Multi-seed bulk NB-IRLS calibration suite
    n_genes_bulk, n_donors_bulk = 160, 10
    bulk_genes = [f"GENE_{i:04d}" for i in range(n_genes_bulk)]
    bulk_null_fprs: list[float] = []
    bulk_fdrs: list[float] = []
    bulk_powers: list[float] = []
    for offset in (0, 10, 20):
        null_counts, null_meta, _ = _simulate_nb_cohort(
            n_genes=n_genes_bulk, n_donors=n_donors_bulk, seed=seed + offset, with_signal=False
        )
        null_res = run_bulk_de(
            null_counts,
            bulk_genes,
            null_meta,
            formula="~ arm",
            target_term="arm",
            measurement_class="raw_integer_counts",
        )
        null_ps = [float(r["p_value"]) for r in null_res["rows"] if r["p_value"] is not None]
        bulk_null_fprs.append(float(np.mean(np.asarray(null_ps) <= 0.05)))

        sig_counts, sig_meta, is_de = _simulate_nb_cohort(
            n_genes=n_genes_bulk, n_donors=n_donors_bulk, seed=seed + offset + 1, with_signal=True
        )
        sig_res = run_bulk_de(
            sig_counts,
            bulk_genes,
            sig_meta,
            formula="~ arm",
            target_term="arm",
            measurement_class="raw_integer_counts",
        )
        called = np.array(
            [r["q_value"] is not None and float(r["q_value"]) <= 0.05 for r in sig_res["rows"]],
            dtype=bool,
        )
        bulk_fdrs.append(float(np.sum(called & ~is_de) / max(1, int(called.sum()))))
        bulk_powers.append(float(np.sum(called & is_de) / max(1, int(is_de.sum()))))

    null_fpr = float(np.mean(bulk_null_fprs))
    emp_fdr = float(np.mean(bulk_fdrs))
    emp_power = float(np.mean(bulk_powers))
    if null_fpr > 0.08 or emp_fdr > 0.12 or emp_power < 0.70:
        raise RuntimeError(
            f"Bulk NB calibration failed: FPR={null_fpr:.3f}, FDR={emp_fdr:.3f}, P={emp_power:.3f}"
        )

    # 2) Independent multi-seed single-cell donor pseudobulk calibration suite
    n_cells_pb, n_genes_pb, n_donors_pb = 400, 120, 10
    pb_null_fprs: list[float] = []
    pb_fdrs: list[float] = []
    pb_powers: list[float] = []
    with tempfile.TemporaryDirectory(prefix="dh_cal_pb_") as tmpdir:
        tmp = Path(tmpdir)
        for offset in (100, 110):
            null_h5 = tmp / f"null_{offset}.h5ad"
            _simulate_scrna_h5ad(
                null_h5,
                n_cells=n_cells_pb,
                n_genes=n_genes_pb,
                n_donors=n_donors_pb,
                seed=seed + offset,
                with_signal=False,
            )
            pb_null_res = run_scrna_pseudobulk_dreamlet(
                null_h5,
                condition_column="arm",
                numerator="stim",
                denominator="ctrl",
                unit_column="donor_id",
                compute_lodo=False,
            )
            pb_ps = [float(r["p_value"]) for r in pb_null_res["rows"] if r["p_value"] is not None]
            pb_null_fprs.append(float(np.mean(np.asarray(pb_ps) <= 0.05)))

            sig_h5 = tmp / f"sig_{offset}.h5ad"
            is_de_pb = _simulate_scrna_h5ad(
                sig_h5,
                n_cells=n_cells_pb,
                n_genes=n_genes_pb,
                n_donors=n_donors_pb,
                seed=seed + offset + 1,
                with_signal=True,
            )
            pb_sig_res = run_scrna_pseudobulk_dreamlet(
                sig_h5,
                condition_column="arm",
                numerator="stim",
                denominator="ctrl",
                unit_column="donor_id",
                compute_lodo=False,
            )
            called_pb = np.array(
                [
                    r["q_value"] is not None and float(r["q_value"]) <= 0.05
                    for r in pb_sig_res["rows"]
                ],
                dtype=bool,
            )
            pb_fdrs.append(float(np.sum(called_pb & ~is_de_pb) / max(1, int(called_pb.sum()))))
            pb_powers.append(float(np.sum(called_pb & is_de_pb) / max(1, int(is_de_pb.sum()))))

    pb_null_fpr = float(np.mean(pb_null_fprs))
    pb_emp_fdr = float(np.mean(pb_fdrs))
    pb_emp_power = float(np.mean(pb_powers))
    if pb_null_fpr > 0.08 or pb_emp_fdr > 0.12 or pb_emp_power < 0.70:
        raise RuntimeError(
            f"scRNA pseudobulk calibration failed: "
            f"FPR={pb_null_fpr:.3f}, FDR={pb_emp_fdr:.3f}, P={pb_emp_power:.3f}"
        )

    now = utc_now_iso()
    entries = [
        CalibrationEntry(
            kernel_id="bulk_de",
            runtime_digest=digest,
            design_regime="two_arm_independent_counts",
            null_fpr=null_fpr,
            empirical_fdr=emp_fdr,
            empirical_power=emp_power,
            n_genes=n_genes_bulk,
            n_donors=n_donors_bulk,
            seed=seed,
            evaluated_at=now,
        ),
        CalibrationEntry(
            kernel_id="scrna_pseudobulk_dreamlet",
            runtime_digest=digest,
            design_regime="two_arm_donor_pseudobulk",
            null_fpr=pb_null_fpr,
            empirical_fdr=pb_emp_fdr,
            empirical_power=pb_emp_power,
            n_genes=n_genes_pb,
            n_donors=n_donors_pb,
            seed=seed + 100,
            evaluated_at=now,
        ),
    ]
    return sign_calibration_manifest(
        entries=entries,
        key_id=key_id,
        private_key_pem=private_key_pem,
        public_key_pem=public_key_pem,
    )
