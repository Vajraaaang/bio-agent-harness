"""Run immutable DTU R workers on one or more independent donor-level matrices."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import numpy as np

from devbench.core._rna_solver_inputs import adjust_probabilities
from devbench.core.design import require_design_condition

R_ENGINES = ("satuRn", "DRIMSeq", "edgeR_diffSplice")
ENGINES = ("python_beta_binomial_ql", *R_ENGINES)
SCRIPT = Path(__file__).with_name("r") / "bulk_dtu_engines.R"
THREADS = {
    name: "1"
    for name in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "BLIS_NUM_THREADS",
    )
}


def pinned_image(image_id):
    if not isinstance(image_id, str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", image_id
    ):
        raise ValueError("immutable_oci_image_id_required")
    return image_id


def run_r_studies(engine, jobs, image_id, *, mounted=False):
    """Mounted mode is called by the already-isolated, image-verified worker."""
    if engine not in R_ENGINES:
        raise ValueError("unknown_dtu_engine")
    pinned_image(image_id)
    script_sha = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()
    if mounted:
        cmd = ["Rscript", "--vanilla", str(SCRIPT), engine]
    else:
        cmd = [
            "docker",
            "run",
            "--rm",
            "-i",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            "65532:65532",
            "--tmpfs",
            "/tmp:rw,size=512m",
            "--workdir",
            "/tmp",
            "--mount",
            f"type=bind,source={SCRIPT.resolve()},target=/fit.R,readonly",
            *[item for key in THREADS for item in ("-e", f"{key}=1")],
            "--entrypoint",
            "Rscript",
            image_id,
            "--vanilla",
            "/fit.R",
            engine,
        ]
    process = subprocess.run(
        cmd,
        input=json.dumps(jobs, allow_nan=False),
        text=True,
        capture_output=True,
        env={**os.environ, **THREADS},
        timeout=1800,
        check=False,
    )
    if process.returncode:
        raise RuntimeError(f"{engine}_runtime_unavailable: {process.stderr[-1000:]}")
    observed = json.loads(process.stdout)
    if len(observed["results"]) != len(jobs):
        raise ValueError("dtu_worker_incomplete_response")
    return observed["results"], {
        "engine": engine,
        "image_id": image_id,
        "r_script_sha256": script_sha,
        "architecture": observed["arch"][0],
        "r_version": observed["r_version"][0],
        "packages": {k: v[0] for k, v in observed["package_versions"].items()},
        "blas_threads": 1,
        "confirmation": "stageR_dtu",
    }


def _unsupported_parents(pooled, groups, columns, design, genes):
    failed = set()
    for idx, gene in enumerate(genes):
        expressed = pooled[:, columns.get_indexer(groups[gene])].sum(axis=1) > 0
        model = design[expressed]
        if min(np.count_nonzero(model[:, 1] == arm) for arm in (0, 1)) < 2:
            failed.add(idx)
            continue
        try:
            if require_design_condition(model)["residual_df"] <= 0:
                failed.add(idx)
        except ValueError:
            failed.add(idx)
    return failed


def _mask_unsupported(raw, parents, failed, alpha):
    """Keep failed parents in G and conservatively rescale stageR when R falls."""
    old_r = sum(q is not None and q <= alpha for q in raw["gene_q"])
    for i in failed:
        raw["gene_p"][i] = None
    raw["gene_q"] = adjust_probabilities(raw["gene_p"])
    new_r = sum(q is not None and q <= alpha for q in raw["gene_q"])
    for i, parent in enumerate(parents):
        parent_q = raw["gene_q"][parent]
        if parent in failed:
            raw["tx_p"][i] = None
        if parent_q is None or parent_q > alpha or not new_r:
            raw["tx_q"][i] = None
        elif raw["tx_q"][i] is not None:
            raw["tx_q"][i] = min(1.0, max(parent_q, raw["tx_q"][i] * old_r / new_r))


def r_gene_statistics(
    engine, image_id, mounted, pooled, groups, columns, design, alpha
):
    """Retain multi-feature hypotheses even when individual fits cannot be estimated."""
    genes = [str(g) for g, feats in groups.items() if len(feats) > 1]
    features = [f for g in genes for f in groups[g]]
    job = {
        "counts": pooled[:, columns.get_indexer(features)].tolist(),
        "design": design.tolist(),
        "alpha": alpha,
        "parents": [i for i, g in enumerate(genes) for _ in groups[g]],
    }
    result, runtime = run_r_studies(engine, [job], image_id, mounted=mounted)
    raw = result[0]
    if "error" in raw:
        raise ValueError(f"{engine}_fit_failed: {raw['error'][0]}")
    if any(
        len(raw[k]) != n
        for k, n in (
            ("gene_p", len(genes)),
            ("gene_q", len(genes)),
            ("tx_p", len(features)),
            ("tx_q", len(features)),
        )
    ):
        raise ValueError("dtu_worker_misaligned_statistics")
    failed = _unsupported_parents(pooled, groups, columns, design, genes)
    if failed:
        _mask_unsupported(raw, job["parents"], failed, alpha)
        runtime["masked_parents_lacking_donor_support"] = [
            genes[i] for i in sorted(failed)
        ]
    rows, offset = [], 0
    gi = 0
    for gene, feats in groups.items():
        eligible = len(feats) > 1
        p, q = (raw["gene_p"][gi], raw["gene_q"][gi]) if eligible else (None, None)
        hits = []
        if eligible:
            for f in feats:
                tp, tq = raw["tx_p"][offset], raw["tx_q"][offset]
                status = (
                    "unestimable"
                    if tp is None
                    else "not_screened"
                    if tq is None
                    else "confirmed"
                    if tq <= alpha
                    else "not_confirmed"
                )
                hits.append({"feature_id": f, "tx_p": tp, "tx_q": tq, "status": status})
                offset += 1
            gi += 1
        rows.append(
            {
                "gene_id": str(gene),
                "gene_p": p,
                "gene_q": q,
                "status": (
                    "single_isoform_gene"
                    if not eligible
                    else "unestimable"
                    if q is None
                    else "screened"
                    if q <= alpha
                    else "not_screened"
                ),
                "screening_eligible": eligible,
                "transcript_statistics": hits,
            }
        )
    return rows, runtime
