"""Freeze an M4 DTU study protocol, then execute its fixed independent cohorts."""

# Numerical libraries initialize BLAS when imported.
# ruff: noqa: E402
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import os
import platform
import subprocess
import sys
import sysconfig
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

# Set before importing numerical libraries, including the native Python comparator.
for _name in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "BLIS_NUM_THREADS",
):
    os.environ[_name] = "1"

import numpy as np
from scipy.stats import beta, false_discovery_control

from devbench.core.bulk_dtu import _stagewise, _usage_test
from rna_kernels.bulk_dtu_mounted import ENGINES, SCRIPT, pinned_image, run_r_studies

REGIMES = ("equal_depth", "depth_100x", "multi_isoform", "one_leverage_donor")
TRUTHS = ("null", "planted")


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def generate(regime, truth, study):
    """Features 0 and 1 exchange mass in planted even-indexed genes only."""
    index = REGIMES.index(regime)
    rng = np.random.default_rng(
        np.random.SeedSequence([2026112841, index, TRUTHS.index(truth), study])
    )
    sizes = [2, 5, 10, 20] if regime != "multi_isoform" else list(range(2, 21))
    design = np.column_stack([np.ones(12), np.repeat([0.0, 1.0], 6)])
    counts, parents, affected = [], [], []
    for gene, size in enumerate(sizes):
        baseline = np.full(size, 1.0 / size)
        # Two known-changing features even for the 20-isoform compositional model.
        if size > 2:
            baseline[:2] = 0.3
            baseline[2:] = 0.4 / (size - 2)
        molecular = []
        for donor in range(12):
            depth = 160 if gene % 4 != 3 else 28
            if regime == "depth_100x" and donor in (0, 6):
                depth *= 100
            concentration = 50
            if regime == "one_leverage_donor" and donor == 0:
                depth *= 100
                concentration = 3
            mean = baseline.copy()
            planted = truth == "planted" and gene % 2 == 0
            if planted and donor >= 6:
                mean[:2] += [0.12, -0.12]
            molecular.append(
                rng.multinomial(depth, rng.dirichlet(mean * concentration))
            )
        counts.append(np.asarray(molecular))
        parents.extend([gene] * size)
        affected.extend(
            [truth == "planted" and gene % 2 == 0 and k < 2 for k in range(size)]
        )
    return {
        "counts": np.column_stack(counts).tolist(),
        "design": design.tolist(),
        "parents": parents,
        "alpha": 0.05,
    }, affected


def protocol(tier):
    return {
        "format": "devbench.m4-dtu-protocol/1",
        "tier": tier,
        "methods": list(ENGINES),
        "regimes": list(REGIMES),
        "truths": list(TRUTHS),
        "studies_per_regime": (
            {"null": 1200, "planted": 600}
            if tier == "release"
            else {"null": 6, "planted": 6}
        ),
        "alpha": 0.05,
        "familywise_delta": 0.025,
        "delta_divisor": 4 * 4 * 2 * 3,
        "cohort_id_offset": 0 if tier == "release" else 1000000,
        "nominal_target": 0.05,
        "null_upper_limit": 0.075,
        "planted_upper_limit": 0.070,
        "power_floor": 0.5,
        "seed_root": 2026112841,
        "seed_337_regression": "historical 250 draws per depth",
        "generator_source_sha256": hashlib.sha256(
            inspect.getsource(generate).encode()
        ).hexdigest(),
        "raw_type_I": (
            "fraction of all true-null features rejected before adjustment per study"
        ),
        "OFDR": (
            "mean fraction of screened parents that are null or have any false "
            "confirmed child"
        ),
        "power": "mean fraction of true changed transcripts stage-wise confirmed",
        "intervals": (
            "exact one-sided CP for null any-screen; other bounded study means "
            "WSR predictable plug-in empirical Bernstein"
        ),
        "qualification": (
            "release only; all cells, null UCBs <=0.075, planted UCBs <=0.070, "
            "planted power lower bound >=0.5, complete estimation, ADR-16 "
            "parity; largest worst-cell power; tied methods abstain"
        ),
        "methods_detail": (
            "satuRn model p and Bonferroni min-p screen (one complementary "
            "test when k=2); DRIMSeq gene/feature LRT; edgeR v4 QL diffSplice "
            "gene F and exon tests; pinned stageR dtu with missing padded at "
            "one"
        ),
        "missing": (
            "report coverage, missing values never called; any missing "
            "estimate disqualifies method"
        ),
        "stopping": "fixed cohort count, no interim decisions, no held-out tuning",
    }


def freeze(path, tier):
    with path.open("x") as output:
        json.dump(protocol(tier), output, indent=2)
        output.write("\n")


def python_fit(job):
    counts, design = np.array(job["counts"]), np.array(job["design"])
    parents = np.asarray(job["parents"])
    genes = []
    for gene in np.unique(parents):
        block = counts[:, parents == gene]
        totals = block.sum(axis=1)
        rows = [_usage_test(tx, totals, design) for tx in block.T]
        points = [r["tx_p"] for r in rows if r["tx_p"] is not None]
        multiplier = 1 if len(rows) == 2 else len(rows)
        genes.append(
            {
                "gene_p": min(1.0, min(points) * multiplier) if points else None,
                "gene_q": None,
                "screening_eligible": True,
                "transcript_statistics": rows,
            }
        )
    _stagewise(genes, job["alpha"])
    rows = [tx for g in genes for tx in g["transcript_statistics"]]
    return {
        "tx_p": [r["tx_p"] for r in rows],
        "tx_q": [r["tx_q"] for r in rows],
        "gene_p": [g["gene_p"] for g in genes],
        "gene_q": [g["gene_q"] for g in genes],
    }


def _probabilities(raw, name, size):
    values = raw.get(name)
    if not isinstance(values, list) or len(values) != size:
        raise ValueError("score_axis_mismatch")
    if any(
        v is not None and (type(v) not in (int, float) or not 0 <= v <= 1)
        for v in values
    ):
        raise ValueError("invalid_probability_" + name)
    return values


def _validate_study(raw, job):
    parents = job["parents"]
    if (
        not parents
        or any(type(g) is not int for g in parents)
        or any(len(row) != len(parents) for row in job["counts"])
    ):
        raise ValueError("child_parent_axis_mismatch")
    groups, sizes = np.unique(parents, return_counts=True)
    if (
        not np.array_equal(groups, np.arange(len(groups)))
        or np.any(sizes < 2)
        or list(parents) != sorted(parents)
    ):
        raise ValueError("child_parent_axis_mismatch")
    p = _probabilities(raw, "gene_p", len(groups))
    q = _probabilities(raw, "gene_q", len(groups))
    tp = _probabilities(raw, "tx_p", len(parents))
    tq = _probabilities(raw, "tx_q", len(parents))
    expected = false_discovery_control([1.0 if v is None else v for v in p])
    for obs, adj, bound in zip(p, q, expected, strict=True):
        if (obs is None) != (adj is None):
            raise ValueError("invalid_parent_missingness")
        if obs is not None and (adj < obs or abs(adj - bound) > 1e-14):
            raise ValueError("incorrect_failed_padded_BH")
    _validate_confirmation(parents, q, tp, tq, job["alpha"])


def _validate_confirmation(parents, parent_q, tx_p, tx_q, alpha):
    for parent, obs, adj in zip(parents, tx_p, tx_q, strict=True):
        gq = parent_q[parent]
        screened = gq is not None and gq <= alpha
        if (adj is not None) != (obs is not None and screened):
            raise ValueError("invalid_conditional_confirmation_missingness")
        if adj is not None and adj < max(obs, gq):
            raise ValueError("invalid_conditional_confirmation_probability")


def score(raw, job, affected):
    # Only the frozen positional family is admissible. It is bound, together
    # with the complete count matrix, in the checkpoint batch identity.
    try:
        _validate_study(raw, job)
        if len(affected) != len(job["parents"]) or any(
            type(item) is not bool for item in affected
        ):
            raise ValueError("truth_axis_mismatch")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {
            "error": f"invalid_fitted_output:{exc}",
            "calibration_status": "uncalibrated",
        }
    parents = np.asarray(job["parents"])
    changed = np.asarray(affected)
    a = job["alpha"]
    gene_q, tx_q, tx_p = raw["gene_q"], raw["tx_q"], raw["tx_p"]
    screened = {i for i, q in enumerate(gene_q) if q is not None and q <= a}
    confirmed = np.array([q is not None and q <= a for q in tx_q], dtype=bool)
    false = [
        i
        for i in screened
        if not any(changed[parents == i]) or any((~changed & confirmed)[parents == i])
    ]
    raw_rejected = np.array([p is not None and p <= a for p in tx_p])
    return {
        "ofdp": len(false) / max(1, len(screened)),
        "type_i": float(np.mean(raw_rejected[~changed])),
        "power": float(np.mean(confirmed[changed])) if any(changed) else None,
        "failed_tx": sum(p is None for p in tx_p),
        "failed_genes": sum(p is None for p in raw["gene_p"]),
        "genes": len(gene_q),
        "transcripts": len(tx_q),
    }


def ws_bounds(values, delta):
    """WSR predictable plug-in empirical-Bernstein interval (one-sided delta)."""
    total = weighted = weights = variation = 0.0
    running_mean, running_variance, variance_sum = 0.5, 0.25, 0.25
    log_delta = math.log(1 / delta)
    for t, value in enumerate(values, 1):
        lam = min(0.5, math.sqrt(2 * log_delta / (len(values) * running_variance)))
        variation += (value - running_mean) ** 2 * (-math.log1p(-lam) - lam)
        weighted += lam * value
        weights += lam
        total += value
        running_mean = (0.5 + total) / (t + 1)
        variance_sum += (value - running_mean) ** 2
        running_variance = variance_sum / (t + 1)
    width = (log_delta + variation) / weights
    return max(0.0, weighted / weights - width), min(1.0, weighted / weights + width)


def summarize(studies, truth, delta):
    fitted = [s for s in studies if "error" not in s]
    result = {
        "attempted": len(studies),
        "completed": len(fitted),
        "failures": sorted({s["error"] for s in studies if "error" in s}),
        "unestimated_tx": sum(s["failed_tx"] for s in fitted),
        "unestimated_genes": sum(s["failed_genes"] for s in fitted),
        "genes_in_fitted_studies": sum(s["genes"] for s in fitted),
        "transcripts_in_fitted_studies": sum(s["transcripts"] for s in fitted),
    }
    if len(fitted) != len(studies):
        return {**result, "estimates": None, "calibration_status": "uncalibrated"}
    estimates = {}
    for key in ("ofdp", "type_i", "power"):
        vals = [s[key] for s in fitted if s[key] is not None]
        if not vals:
            continue
        mean = float(np.mean(vals))
        if truth == "null" and key == "ofdp":
            hits = sum(vals)
            upper = (
                float(beta.ppf(1 - delta, hits + 1, len(vals) - hits))
                if hits < len(vals)
                else 1.0
            )
            lower = float(beta.ppf(delta, hits, len(vals) - hits + 1)) if hits else 0.0
            interval = "exact_clopper_pearson"
        else:
            lower, upper = ws_bounds(vals, delta)
            interval = "WSR_predictable_plugin_empirical_bernstein"
        estimates[key] = {
            "mean": mean,
            "lower": lower,
            "upper": upper,
            "interval": interval,
        }
    return {**result, "estimates": estimates}


def select(cells, replay, frozen):
    if frozen["tier"] != "release":
        return None
    passing = {}
    for method in ENGINES:
        powers = []
        for regime in REGIMES:
            for truth in TRUTHS:
                cell = cells[method][regime][truth]
                est = cell["estimates"]
                if (
                    not est
                    or cell["completed"] != frozen["studies_per_regime"][truth]
                    or cell["unestimated_genes"]
                    or cell["unestimated_tx"]
                    or max(est["ofdp"]["upper"], est["type_i"]["upper"])
                    > frozen[f"{truth}_upper_limit"]
                ):
                    break
                if (
                    truth == "planted"
                    and est["power"]["lower"] >= frozen["power_floor"]
                ):
                    powers.append(est["power"]["mean"])
            else:
                continue
            break
        if len(powers) == len(REGIMES) and all(
            replay[method][k] is True
            for k in ("exact_match_same_arch", "cross_arch_calibrated_match")
        ):
            passing[method] = min(powers)
    best = [m for m in passing if passing[m] == max(passing.values())]
    return best[0] if len(best) == 1 else None


def compare_arch(left, right, job):
    """ADR-16 checks on two independently validated complete hypothesis families."""
    try:
        _validate_study(left, job)
        _validate_study(right, job)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    for key in ("gene_p", "gene_q", "tx_p", "tx_q"):
        for a, b in zip(left[key], right[key], strict=True):
            if a is None or b is None:
                if a != b:
                    return False
                continue
            if abs(a - b) > 1e-5 or (
                min(a, b) >= 1e-300 and abs(math.log10(a) - math.log10(b)) > 5e-4
            ):
                return False
            if (
                key.endswith("_q")
                and (a <= 0.05) != (b <= 0.05)
                and max(abs(a - 0.05), abs(b - 0.05)) > 2e-5
            ):
                return False
    return True


def _python_runtime():
    from threadpoolctl import threadpool_info

    blas = [item for item in threadpool_info() if item["user_api"] == "blas"]
    src = Path(inspect.getfile(_usage_test)).resolve()
    return {
        "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
        "python_abi": sysconfig.get_config_var("SOABI"),
        "os": platform.system(),
        "blas": [
            {
                k: item.get(k)
                for k in ("internal_api", "version", "architecture", "num_threads")
            }
            for item in blas
        ],
        "engine": ENGINES[0],
        "architecture": platform.machine(),
        "blas_threads": 1,
        "packages": {p: version(p) for p in ("numpy", "scipy", "statsmodels")},
        "python": platform.python_version(),
    }


def _alternate_python(job, image):
    source = Path(__file__).resolve()
    src = source.parents[1] / "src"
    # Use the precise Python source under test with the alternate image's libraries.
    module = "rna_kernels/bulk_dtu_mounted.py"
    mounts = {
        source: "/tmp/benchmark.py",
        src / "devbench/core/bulk_dtu.py": "/opt/rna/runtime/devbench/core/bulk_dtu.py",
        src / module: f"/opt/rna/runtime/{module}",
    }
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
        *[
            item
            for host, target in mounts.items()
            for item in ("--mount", f"type=bind,source={host},target={target},readonly")
        ],
        "--entrypoint",
        "python3.13",
        pinned_image(image),
        "/tmp/benchmark.py",
        "python-sentinel",
    ]
    process = subprocess.run(
        cmd,
        input=json.dumps(job),
        text=True,
        capture_output=True,
        timeout=180,
        check=False,
    )
    if process.returncode:
        return {"error": ["python_cross_arch_worker_failed"]}, {}
    result = json.loads(process.stdout)
    return result["fit"], {**result["runtime"], "image_id": image}


def _checkpoint_fit(path, batch_id, jobs, fit, image_id, current_runtime, replay_only):
    if path and path.exists():
        saved = json.loads(path.read_bytes())
        payload = saved["payload"]
        if saved["sha256"] != digest(payload) or payload["batch_id"] != batch_id:
            raise ValueError("checkpoint_binding_mismatch")
        return payload["fitted"], payload["runtime"]
    if replay_only:
        raise ValueError("missing_frozen_checkpoint")
    fitted = fit(jobs, image_id)
    runtime = current_runtime()
    if path:
        payload = {"batch_id": batch_id, "fitted": fitted, "runtime": runtime}
        temp = path.with_suffix(f".{os.getpid()}.tmp")
        temp.write_text(
            json.dumps(
                {"sha256": digest(payload), "payload": payload},
                allow_nan=False,
                separators=(",", ":"),
            )
        )
        temp.replace(path)
    return fitted, runtime


def evaluate(
    method,
    frozen,
    image_id,
    alternate,
    checkpoints=None,
    python_pool=None,
    producer_sha=None,
):
    cells, hashes = {}, {}
    runtime = {"engine": method, "architecture": platform.machine(), "blas_threads": 1}
    sentinel = None
    binding = digest(
        {
            "protocol": frozen,
            "engine": method,
            "image": image_id,
            "r_script": hashlib.sha256(SCRIPT.read_bytes()).hexdigest(),
            "benchmark": producer_sha
            or hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "python_fit": inspect.getsource(_usage_test)
            + inspect.getsource(_stagewise),
        }
    )

    def current_runtime():
        return runtime

    def fit(jobs, image):
        nonlocal runtime
        if method == ENGINES[0]:
            apply = python_pool.map if python_pool is not None else map
            return list(apply(python_fit, jobs))
        try:
            fitted, runtime = run_r_studies(method, jobs, image)
            return fitted
        except (OSError, ValueError, RuntimeError) as exc:
            return [{"error": [str(exc)[:500]]} for _ in jobs]

    def first_planted(truth, previous, job, raw):
        return (job, raw) if previous is None and truth == "planted" else previous

    for regime in REGIMES:
        cells[regime], hashes[regime] = {}, {}
        for truth in TRUTHS:
            requested = frozen["studies_per_regime"][truth]
            observed, study_hashes = [], []
            for i in range(0, requested, 12):
                batch = [
                    generate(regime, truth, frozen["cohort_id_offset"] + j)
                    for j in range(i, min(i + 12, requested))
                ]
                jobs = [job for job, _ in batch]
                path = (
                    checkpoints / f"{method}-{regime}-{truth}-{i:04}.json"
                    if checkpoints
                    else None
                )
                batch_id = digest([binding, regime, truth, i, jobs])
                fitted, cached_runtime = _checkpoint_fit(
                    path,
                    batch_id,
                    jobs,
                    fit,
                    image_id,
                    current_runtime,
                    producer_sha is not None,
                )
                runtime = cached_runtime
                for (job, affected), raw in zip(batch, fitted, strict=True):
                    observed.append(
                        {"error": raw["error"][0]}
                        if "error" in raw
                        else score(raw, job, affected)
                    )
                    study_hashes.append(
                        digest({"input": digest(job), "output": digest(raw)})
                    )
                    sentinel = first_planted(truth, sentinel, job, raw)
            cells[regime][truth] = summarize(
                observed, truth, frozen["familywise_delta"] / frozen["delta_divisor"]
            )
            hashes[regime][truth] = digest(study_hashes)
    assert sentinel is not None
    primary_runtime, replay = _verify_sentinel(
        method, sentinel, image_id, alternate, fit, current_runtime
    )
    return method, cells, hashes, primary_runtime, replay


def _arch(runtime):
    arch = runtime.get("architecture")
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(arch, arch)


def _verify_sentinel(method, sentinel, image_id, alternate, fit, current_runtime):
    job, raw = sentinel
    again = fit([job], image_id)[0]
    runtime_first = current_runtime().copy()
    if method == ENGINES[0]:
        runtime_first.update(_python_runtime(), custody="local_venv", image_id=None)
    other_runtime = None
    alternate_raw = None
    same = compare_arch(raw, again, job) and digest(raw) == digest(again)
    cross = None
    if alternate:
        if method == ENGINES[0]:
            alternate_raw, other_runtime = _alternate_python(job, alternate)
        else:
            alternate_raw = fit([job], alternate)[0]
            other_runtime = current_runtime().copy()
        cross = (
            {_arch(runtime_first), _arch(other_runtime)} == {"amd64", "arm64"}
            and runtime_first.get("source_sha256") == other_runtime.get("source_sha256")
            and runtime_first.get("python") == other_runtime.get("python")
            and runtime_first.get("packages") == other_runtime.get("packages")
            and compare_arch(raw, alternate_raw, job)
        )
    replay = {
        "sentinel": "first equal_depth planted study",
        "input_sha256": digest(job),
        "exact_match_same_arch": same,
        "baseline_sha256": digest(raw),
        "replay_sha256": digest(again),
        "cross_arch_calibrated_match": cross,
        "cross_arch_sha256": digest(alternate_raw)
        if alternate_raw is not None
        else None,
        "alternate_runtime": other_runtime,
    }
    return runtime_first, replay


def seed_337():
    design = np.column_stack((np.ones(12), np.repeat([0, 1], 6)))
    results = {}
    for multiplier in (1, 100):
        rng = np.random.default_rng(337)
        depths = np.full(12, 100)
        depths[[0, 6]] *= multiplier
        ps = []
        for _ in range(250):
            counts = rng.binomial(depths, rng.beta(25, 25, size=12))
            ps.append(_usage_test(counts, depths, design)["tx_p"])
        results[str(multiplier)] = {
            "n": 250,
            "failed": ps.count(None),
            "raw_type_i_rejections": sum(p is not None and p < 0.05 for p in ps),
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("python-sentinel")
    fr = actions.add_parser("freeze")
    fr.add_argument("protocol", type=Path)
    fr.add_argument("--tier", choices=("pilot", "release"), required=True)
    run = actions.add_parser("run")
    run.add_argument("protocol", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--image", required=True)
    run.add_argument("--alternate-image")
    run.add_argument("--checkpoints", type=Path)
    run.add_argument(
        "--replay-producer",
        type=Path,
        help="Rescore all bound checkpoints using the original runner digest.",
    )

    run.add_argument("--python-workers", type=int, default=1)
    args = parser.parse_args()
    if args.action == "python-sentinel":
        print(
            json.dumps(
                {"fit": python_fit(json.load(sys.stdin)), "runtime": _python_runtime()}
            )
        )
        return
    if args.action == "freeze":
        freeze(args.protocol, args.tier)
        return
    frozen = json.loads(args.protocol.read_bytes())
    if frozen != protocol(frozen["tier"]):
        raise ValueError("frozen_protocol_mismatch")
    producer_sha = (
        hashlib.sha256(args.replay_producer.read_bytes()).hexdigest()
        if args.replay_producer
        else None
    )
    if producer_sha and not args.checkpoints:
        raise ValueError("replay_requires_checkpoint_directory")
    cells, hashes, runtimes, replay = {}, {}, {}, {}
    if args.checkpoints:
        args.checkpoints.mkdir(parents=True, exist_ok=True)
    with (
        ProcessPoolExecutor(max_workers=args.python_workers) as python_pool,
        ThreadPoolExecutor(max_workers=4) as pool,
    ):
        tasks = [
            pool.submit(
                evaluate,
                m,
                frozen,
                args.image,
                args.alternate_image,
                args.checkpoints,
                python_pool,
                producer_sha,
            )
            for m in ENGINES
        ]
        for task in tasks:
            method, cells_m, hashes_m, runtime, replay_m = task.result()
            cells[method], hashes[method], runtimes[method], replay[method] = (
                cells_m,
                hashes_m,
                runtime,
                replay_m,
            )
    primary = select(cells, replay, frozen)
    result = {
        "format": "devbench.m4-dtu-calibration/1",
        "protocol_sha256": hashlib.sha256(args.protocol.read_bytes()).hexdigest(),
        "r_source_sha256": hashlib.sha256(SCRIPT.read_bytes()).hexdigest(),
        "benchmark_source_sha256": hashlib.sha256(
            Path(__file__).read_bytes()
        ).hexdigest(),
        "checkpoint_producer_sha256": producer_sha,
        "cells": cells,
        "study_receipt_roots": hashes,
        "runtimes": runtimes,
        "adr16": replay,
        "seed_337": seed_337(),
        "selected_primary": primary,
        "calibration_status": "qualified" if primary else "uncalibrated",
        "clinical_release_allowed": False,
    }
    with args.output.open("x") as output:
        json.dump(result, output, allow_nan=False, sort_keys=True, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
