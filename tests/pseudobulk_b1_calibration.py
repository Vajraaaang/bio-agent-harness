"""M2-3 B1 synthetic campaign and ADR-16 replay comparison."""

import argparse
import hashlib
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from devbench.analysis.rna_release_evaluation import exact_global_null_upper
from rna_kernels import scrna_pseudobulk_de as kernel
from rna_kernels.canonical import canonical_json
from rna_kernels.numerical_equivalence import (
    CROSS_ARCH,
    SAME_ARCH,
    ReplayRuntime,
    verify_numerical_equivalence,
)

REGIMES = ("S-I", "S-P", "P-P", "unbalanced")
EFFECTS = {"null": 0.0, "small": 0.35, "moderate": 1.0}
DELTA = 0.025 / (len(REGIMES) * len(EFFECTS))


def cohort(path, regime="S-I", seed=63829, effect=1.0, genes=48):
    rng = np.random.default_rng(seed)
    rows, counts = [], []
    baseline = rng.uniform(4, 10, genes)
    shift = np.zeros(genes)
    shift[:4] = effect
    shift[4:8] = -effect
    for donor in range(12 if regime == "S-I" else 6):
        arms = [donor // 6] if regime == "S-I" else [0, 1]
        latent = rng.normal(0, 0.3, genes)
        if regime == "unbalanced" and donor == 0:
            arms = [0, 1, 1]
        for j, arm in enumerate(arms):
            mu = (
                baseline
                * np.exp(latent)
                * 2 ** (arm * shift)
                * np.exp(rng.normal(0, 0.14, genes))
            )
            cells = rng.negative_binomial(3, 3 / (mu + 3), (16, genes))
            counts.extend(cells)
            rows.extend(
                [
                    dict(
                        donor=f"D{donor}",
                        condition="fixed" if regime == "P-P" else ["A", "B"][arm],
                        population=["A", "B"][arm] if regime == "P-P" else "T",
                        specimen=f"D{donor}" if regime == "P-P" else f"D{donor}_{j}",
                    )
                ]
                * len(cells)
            )
    frame = pd.DataFrame(rows)
    frame.index = [f"c{i}" for i in range(len(rows))]
    ad.AnnData(
        X=np.asarray(counts),
        obs=frame,
        var=pd.DataFrame(index=[f"g{k}" for k in range(genes)]),
    ).write_h5ad(path)
    return dict(
        numerator="B",
        denominator="A",
        contrast_axis="population" if regime == "P-P" else "condition",
        population_key="population" if regime == "P-P" else None,
        sample_key="specimen",
    )


def run_docker(driver, root, *args):
    image = os.environ["M23_B1_R_IMAGE"]
    scripts = Path(kernel.__file__).parent / "r"
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-e",
            "OPENBLAS_NUM_THREADS=1",
            "-e",
            "OMP_NUM_THREADS=1",
            "-v",
            f"{scripts}:/drivers:ro",
            "-v",
            f"{root}:/work",
            "--entrypoint",
            "Rscript",
            image,
            "--vanilla",
            f"/drivers/{driver}",
            "/work",
        ],
        check=True,
        timeout=900,
    )


def planted_upper(fdp):
    """One-sided predictable plug-in empirical Bernstein bound on mean study FDP.

    Apply the lower confidence sequence to 1-FDP. Each step's prediction and
    betting fraction use only earlier observations (Waudby-Smith & Ramdas).
    """
    log_error = math.log(1 / DELTA)
    sum_x = variance = penalty = weighted = total_weight = 0.0
    n = len(fdp)
    for i, observed in enumerate(fdp):
        x = 1 - observed
        prediction = (0.5 + sum_x) / (i + 1)
        variance_est = (0.25 + variance) / (i + 1)
        weight = min(0.5, math.sqrt(2 * log_error / (n * variance_est)))
        weighted += weight * x
        total_weight += weight
        penalty += (x - prediction) ** 2 * (-math.log1p(-weight) - weight)
        sum_x += x
        variance += (x - prediction) ** 2
    return min(1.0, 1 - (weighted - log_error - penalty) / total_weight)


def study_result(result, effect):
    def parse(row):
        return int(row["gene_id"][1:])

    truth = {
        r["gene_id"]: effect if parse(r) < 4 else (-effect if parse(r) < 8 else 0.0)
        for r in result["rows"]
    }
    tested = [r for r in result["rows"] if r["estimate_status"] == "estimated"]
    if not tested:
        raise ValueError(
            "No fitted tests; this study cannot count as a successful null"
        )
    hits = [r for r in tested if r["q_value"] <= 0.05]
    false = sum(truth[r["gene_id"]] == 0 for r in hits)
    return dict(
        any_discovery=bool(hits),
        fdp=false / max(len(hits), 1),
        directional_power=sum(
            np.sign(r["effect"]) == np.sign(truth[r["gene_id"]])
            and truth[r["gene_id"]] != 0
            for r in hits
        )
        / 8
        if effect
        else None,
        coverage=np.mean(
            [r["ci_low"] <= truth[r["gene_id"]] <= r["ci_high"] for r in tested]
        ),
        lodo_complete_fraction=np.mean(
            [r["lodo_refits"] == r["lodo_expected"] for r in tested]
        ),
        lodo_sign_flip_fraction=np.mean(
            [bool(r["lodo_sign_flip_donors"]) for r in tested]
        ),
        tested=len(tested),
        discoveries=len(hits),
    )


def family_table(result):
    rows = []
    for r in result["rows"]:
        status = r["estimate_status"]
        rows.append(
            dict(
                gene_id=r["gene_id"],
                estimate_status=status,
                missing_reason=None if status == "estimated" else status,
                effect=r["effect"],
                p_value=r["p_value"],
                q_value=r["q_value"],
                lower=r["ci_low"],
                upper=r["ci_high"],
                # The mounted verifier treats fields called "values" as continuous.
                values=[r["standard_error"], r["max_abs_effect_change"]],
                lodo_refits=r["lodo_refits"],
                sign_flip=r["lodo_sign_flip_donors"],
                significance_change=r["lodo_significance_change_donors"],
                influence_flags=r["influence_flags"],
            )
        )
    return pa.Table.from_pylist(rows)


def run_panel(out, image, null_n, planted_n):
    if min(null_n, planted_n) < 1:
        raise ValueError("Each frozen stratum needs a positive study count")
    out.mkdir(parents=True, exist_ok=False)
    raw = subprocess.check_output(["docker", "image", "inspect", image])
    facts = json.loads(raw)[0]
    os.environ["M23_B1_R_IMAGE"] = facts["Id"]
    kernel.run_r = run_docker
    campaign = dict(
        study_seed=7146391,
        null_n=null_n,
        planted_n=planted_n,
        regimes=list(REGIMES),
        effects=EFFECTS,
        delta_per_endpoint=DELTA,
        confidence_thresholds={"null": 0.075, "planted_fdp": 0.07},
        gene_count=48,
        heldout=True,
        runtime_id=facts["Id"],
        arch=facts["Architecture"],
        protocol_source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        qualification="uncalibrated_L1",
    )
    (out / "protocol.json").write_bytes(canonical_json(campaign))
    summaries = {}
    for i, regime in enumerate(REGIMES):
        for j, (signal, effect) in enumerate(EFFECTS.items()):
            n = null_n if not effect else planted_n
            observed = []
            for k in range(n):
                seed = (
                    np.random.SeedSequence([campaign["study_seed"], i, j, k])
                    .generate_state(1)[0]
                    .item()
                )
                with tempfile.TemporaryDirectory() as tmp:
                    tmp = Path(tmp).resolve()
                    path = tmp / "expression.h5ad"
                    params = cohort(path, regime, seed, effect)
                    files = kernel.run_m2(
                        "scrna_pseudobulk_dreamlet", {"expression": path}, params, tmp
                    )
                    result = json.loads(files["result"].read_bytes())
                key = f"{regime}.{signal}.{k}"
                target = out / key
                target.mkdir()
                pq.write_table(
                    family_table(result), target / "genes.parquet", compression="NONE"
                )
                metrics = study_result(result, effect)
                observed.append(metrics)
                info = dict(
                    seed=seed,
                    method=result["method"],
                    design_rank=result["diagnostics"]["design_rank"],
                    design=result["design"],
                    source_sha256=result["input_sha256"]["expression"],
                    versions=result["diagnostics"]["versions"],
                    metrics=metrics,
                )
                (target / "study.json").write_text(
                    json.dumps(info, allow_nan=False, sort_keys=True)
                )
            upper = (
                planted_upper([m["fdp"] for m in observed])
                if effect
                else exact_global_null_upper(
                    sum(m["any_discovery"] for m in observed), n, delta=DELTA
                )
            )
            summaries[f"{regime}.{signal}"] = dict(
                studies=n,
                upper=upper,
                directional_power=float(
                    np.mean([m["directional_power"] for m in observed])
                )
                if effect
                else None,
                fdp=float(np.mean([m["fdp"] for m in observed])),
                coverage=float(np.mean([m["coverage"] for m in observed])),
                lodo_complete_fraction=float(
                    np.mean([m["lodo_complete_fraction"] for m in observed])
                ),
                endpoint_gate_met=n >= (600 if effect else 1200)
                and upper <= (0.07 if effect else 0.075),
            )
            (out / "metrics.json").write_bytes(canonical_json(summaries))
    return summaries


def compare(left, right):
    protocols = [json.loads((p / "protocol.json").read_bytes()) for p in (left, right)]
    comparable = [
        {k: v for k, v in p.items() if k not in {"runtime_id", "arch"}}
        for p in protocols
    ]
    if comparable[0] != comparable[1]:
        raise ValueError("Replay protocol differs")
    protocol = protocols[0]
    reports = []
    for regime in REGIMES:
        for signal in EFFECTS:
            for k in range(
                protocol["null_n"] if signal == "null" else protocol["planted_n"]
            ):
                key = f"{regime}.{signal}.{k}"
                dirs = [p / key for p in (left, right)]
                studies = [json.loads((d / "study.json").read_bytes()) for d in dirs]
                if (
                    len(
                        {
                            (s["seed"], s["method"], s["design"], s["source_sha256"])
                            for s in studies
                        }
                    )
                    != 1
                ):
                    raise ValueError("Replay input or design differs")
                runs = [
                    ReplayRuntime(p["arch"], p["runtime_id"], s["versions"], 1)
                    for p, s in zip(protocols, studies, strict=True)
                ]
                reports.append(
                    verify_numerical_equivalence(
                        *[(d / "genes.parquet").read_bytes() for d in dirs],
                        mode=SAME_ARCH if runs[0].cpu == runs[1].cpu else CROSS_ARCH,
                        source_runtime=runs[0],
                        target_runtime=runs[1],
                        source_summary={"design_rank": studies[0]["design_rank"]},
                        target_summary={"design_rank": studies[1]["design_rank"]},
                    )
                )
    return dict(
        studies=len(reports),
        passed=all(r["passed"] for r in reports),
        failures=[
            {"study_index": i, "checks": r["violations"]}
            for i, r in enumerate(reports)
            if not r["passed"]
        ][:20],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="action", required=True)
    run = command.add_parser("run")
    run.add_argument("output", type=Path)
    run.add_argument("--image", required=True)
    run.add_argument("--null-studies", type=int, default=1200)
    run.add_argument("--planted-studies", type=int, default=600)
    parity = command.add_parser("compare")
    parity.add_argument("left", type=Path)
    parity.add_argument("right", type=Path)
    args = parser.parse_args()
    report = (
        run_panel(args.output, args.image, args.null_studies, args.planted_studies)
        if args.action == "run"
        else compare(args.left, args.right)
    )
    print(json.dumps(report, indent=2, allow_nan=False))
