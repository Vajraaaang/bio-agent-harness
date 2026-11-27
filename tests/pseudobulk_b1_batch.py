"""Evaluate frozen B1 null and planted strata with the native primary fit only."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from devbench.analysis.rna_release_evaluation import exact_global_null_upper
from devbench.core.expression_io import open_h5ad
from rna_kernels import scrna_pseudobulk_de as kernel
from rna_kernels.canonical import canonical_json
from tests.pseudobulk_b1_calibration import (
    DELTA,
    EFFECTS,
    REGIMES,
    cohort,
    planted_upper,
)

BATCH = Path(__file__).with_suffix(".R")
REGISTRATION = dict(
    study_seed=7146391,
    null_studies=30,
    planted_studies_per_amplitude=20,
    regime_names=list(REGIMES),
    effects=EFFECTS,
    genes=48,
    delta_per_endpoint=DELTA,
)


def _prepare_studies(root, regime_index, registration=REGISTRATION, shard=0, shards=1):
    regime = REGIMES[regime_index]
    for j, (label, effect) in enumerate(EFFECTS.items()):
        n = (
            registration["planted_studies_per_amplitude"]
            if effect
            else registration["null_studies"]
        )
        for k in range(shard, n, shards):
            seed = (
                np.random.SeedSequence([REGISTRATION["study_seed"], regime_index, j, k])
                .generate_state(1)[0]
                .item()
            )
            case = root / f"{label}.{k:04d}"
            case.mkdir()
            path = case / "expression.h5ad"
            params = cohort(path, regime, seed, effect)
            with open_h5ad(path) as s:
                kernel._prepare(
                    s, kernel.Parameters(**params), "scrna_pseudobulk_dreamlet", case
                )


def _evaluate_study(case, effect):
    if (case / "failure.txt").exists():
        return {"failure": (case / "failure.txt").read_text().strip()[:160]}
    t = pd.read_csv(case / "fits.tsv", sep="\t", float_precision="round_trip")
    solver = t.solver.unique().item()
    kernel._adjust_families(t, solver, REGISTRATION["genes"])
    est = t[t.status == "estimated"]
    if est.empty:
        return {"failure": "no_estimable_genes"}
    truth = np.where(t.gene <= 4, effect, np.where(t.gene <= 8, -effect, 0.0))
    calls = (t.q_value <= 0.05).to_numpy()
    sign = np.sign(t.effect.to_numpy())
    discoveries = int(sum(calls))
    return dict(
        solver=solver,
        discoveries=discoveries,
        false_discoveries=int(sum(calls & (truth == 0))),
        correct_direction_true_discoveries=int(
            sum(calls & (truth != 0) & (np.sign(truth) == sign))
        ),
        fitted=len(est),
        failed_genes=int((t.status == "failed").sum()),
        ci_covered=int(sum((t.lower <= truth) & (truth <= t.upper))),
        versions=json.loads((case / "diagnostics.json").read_bytes())["versions"],
    )


def _aggregate(cases, effect):
    failures = [[k, v["failure"]] for k, v in cases.items() if "failure" in v]
    good = [v for v in cases.values() if "failure" not in v]
    any_discovery = sum(c["discoveries"] > 0 for c in good)
    fdp = [c["false_discoveries"] / max(1, c["discoveries"]) for c in good]
    n = len(cases)
    # An unassessed study contributes the worst possible error to the bound
    # and zero true discoveries to the power denominator.
    # The predictable bound depends on study order. Retain a failed study's
    # original frozen position when imputing the worst-case FDP.
    ordered_fdp = [
        1.0
        if "failure" in case
        else case["false_discoveries"] / max(1, case["discoveries"])
        for case in cases.values()
    ]
    bound = (
        planted_upper(ordered_fdp)
        if effect
        else exact_global_null_upper(any_discovery + len(failures), n, delta=DELTA)
    )
    return dict(
        studies=n,
        completed=len(good),
        failures=failures,
        any_discovery=any_discovery,
        mean_observed_fdp=float(np.mean(fdp)) if good else None,
        upper=bound,
        directional_power=sum(c["correct_direction_true_discoveries"] for c in good)
        / (8 * n)
        if effect
        else None,
        fitted_genes=sum(c["fitted"] for c in good),
        failed_genes=sum(c["failed_genes"] for c in good),
        ci_coverage=sum(c["ci_covered"] for c in good) / sum(c["fitted"] for c in good)
        if good
        else None,
        endpoint_gate_met=n >= (600 if effect else 1200)
        and bound <= (0.07 if effect else 0.075)
        and not failures,
        solver=good[0]["solver"] if good else None,
        versions=good[0]["versions"] if good else {},
    )


def run_regime(
    output,
    image,
    index,
    registration=REGISTRATION,
    shard=0,
    shards=1,
    drivers=None,
    batch=BATCH,
):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        _prepare_studies(root, index, registration, shard, shards)
        drivers = drivers or Path(kernel.__file__).parent / "r"
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--cpus=1",
                "-e",
                "OPENBLAS_NUM_THREADS=1",
                "-e",
                "OMP_NUM_THREADS=1",
                "-v",
                f"{drivers}:/drivers:ro",
                "-v",
                f"{batch}:/batch.R:ro",
                "-v",
                f"{root}:/work",
                "--entrypoint",
                "Rscript",
                image,
                "--vanilla",
                "/batch.R",
            ],
            check=True,
        )
        receipt = {}
        for label, effect in EFFECTS.items():
            studies = {
                d.name: _evaluate_study(d, effect)
                for d in sorted(root.glob(f"{label}.*"))
            }
            if shards > 1:
                receipt.update(studies)
                continue
            receipt[f"{REGIMES[index]}.{label}"] = _aggregate(studies, effect)
            receipt[f"{REGIMES[index]}.{label}"]["study_metrics_sha256"] = (
                hashlib.sha256(canonical_json(studies)).hexdigest()
            )
        output.write_bytes(canonical_json(receipt))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--regime", choices=REGIMES, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("Output must be new")
    image_id = json.loads(
        subprocess.check_output(["docker", "image", "inspect", args.image])
    )[0]["Id"]
    run_regime(args.output, image_id, REGIMES.index(args.regime))
