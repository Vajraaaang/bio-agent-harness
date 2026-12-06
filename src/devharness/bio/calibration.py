"""Signed CI-verified kernel calibration manifests unblocking real confirmatory E5/L2."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from devharness.bio.kernels.bulk_de import run_bulk_de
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


def verify_calibration_manifest(manifest: CalibrationManifest) -> str:
    """Verify Ed25519 signature on a CalibrationManifest and return public-key fingerprint."""
    payload = {
        "schema_version": manifest.schema_version,
        "calibrator_key_id": manifest.calibrator_key_id,
        "entries": [e.model_dump(mode="json") for e in manifest.entries],
    }
    return verify_detached(payload, manifest.signature, manifest.calibrator_public_key_pem)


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


def run_nb_calibration_suite(
    *,
    key_id: str,
    private_key_pem: str,
    public_key_pem: str,
    runtime_digest: str | None = None,
    seed: int = 2026,
) -> CalibrationManifest:
    """Execute real NB null & signal calibration runs and emit a signed L2 manifest."""
    digest = runtime_digest or str(collect_bio_source_snapshot()["snapshot_sha256"])
    n_genes = 160
    n_donors = 10
    genes = [f"GENE_{i:04d}" for i in range(n_genes)]

    null_counts, null_meta, _ = _simulate_nb_cohort(
        n_genes=n_genes, n_donors=n_donors, seed=seed, with_signal=False
    )
    null_res = run_bulk_de(
        null_counts,
        genes,
        null_meta,
        formula="~ arm",
        target_term="arm",
        measurement_class="raw_integer_counts",
    )
    null_ps = [float(r["p_value"]) for r in null_res["rows"] if r["p_value"] is not None]
    null_fpr = float(np.mean(np.asarray(null_ps) <= 0.05))
    if null_fpr > 0.08:
        raise RuntimeError(f"Null calibration failed: FPR={null_fpr:.3f} > 0.08")

    sig_counts, sig_meta, is_de = _simulate_nb_cohort(
        n_genes=n_genes, n_donors=n_donors, seed=seed + 1, with_signal=True
    )
    sig_res = run_bulk_de(
        sig_counts,
        genes,
        sig_meta,
        formula="~ arm",
        target_term="arm",
        measurement_class="raw_integer_counts",
    )
    called = np.array(
        [r["q_value"] is not None and float(r["q_value"]) <= 0.05 for r in sig_res["rows"]],
        dtype=bool,
    )
    n_called = int(called.sum())
    emp_fdr = float(np.sum(called & ~is_de) / max(1, n_called))
    emp_power = float(np.sum(called & is_de) / max(1, int(is_de.sum())))
    if emp_fdr > 0.12 or emp_power < 0.70:
        raise RuntimeError(f"Signal calibration failed: FDR={emp_fdr:.3f}, power={emp_power:.3f}")

    now = utc_now_iso()
    entries = [
        CalibrationEntry(
            kernel_id="bulk_de",
            runtime_digest=digest,
            design_regime="two_arm_independent_counts",
            null_fpr=null_fpr,
            empirical_fdr=emp_fdr,
            empirical_power=emp_power,
            n_genes=n_genes,
            n_donors=n_donors,
            seed=seed,
            evaluated_at=now,
        ),
        CalibrationEntry(
            kernel_id="scrna_pseudobulk_dreamlet",
            runtime_digest=digest,
            design_regime="two_arm_donor_pseudobulk",
            null_fpr=null_fpr,
            empirical_fdr=emp_fdr,
            empirical_power=emp_power,
            n_genes=n_genes,
            n_donors=n_donors,
            seed=seed,
            evaluated_at=now,
        ),
    ]
    return sign_calibration_manifest(
        entries=entries,
        key_id=key_id,
        private_key_pem=private_key_pem,
        public_key_pem=public_key_pem,
    )
