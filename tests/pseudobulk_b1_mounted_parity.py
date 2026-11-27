"""Replay the twelve B1 sentinels inside immutable OCI images through mounted_m2."""

import argparse
import hashlib
import io
import json
import subprocess
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from rna_kernels.canonical import canonical_json
from rna_kernels.numerical_equivalence import (
    CROSS_ARCH,
    SAME_ARCH,
    ReplayRuntime,
    verify_numerical_equivalence,
)
from tests.pseudobulk_b1_calibration import EFFECTS, REGIMES, cohort, family_table


def _read(path):
    return json.loads(path.read_bytes())


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(root):
    root.mkdir(parents=True, exist_ok=False)
    seeds = {}
    for i, regime in enumerate(REGIMES):
        for j, (label, effect) in enumerate(EFFECTS.items()):
            key = f"{regime}.{label}.0"
            target = root / "inputs" / key
            target.mkdir(parents=True)
            seed = (
                np.random.SeedSequence([7146391, i, j, 0]).generate_state(1)[0].item()
            )
            expression = target / "expression.h5ad"
            parameters = cohort(expression, regime, seed, effect)
            request = dict(
                operation="scrna_pseudobulk_dreamlet",
                parameters=parameters,
                epistemic_purpose="method_benchmark",
                primary_count_admitted=True,
                inputs={
                    "expression": {
                        "filename": "expression.h5ad",
                        "sha256": _sha(expression),
                    }
                },
            )
            (target / "request.json").write_bytes(canonical_json(request))
            seeds[key] = seed
    (root / "seeds.json").write_bytes(canonical_json(seeds))


def replay(root, lane, image):
    facts = json.loads(subprocess.check_output(["docker", "image", "inspect", image]))[
        0
    ]
    if image != facts["Id"]:
        raise ValueError("Specify the immutable local OCI config ID")
    target = root / lane
    target.mkdir()
    options = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--platform",
        "linux/" + facts["Architecture"],
        "--cpus=1",
        "--memory=4g",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=1g",
        "-e",
        "OPENBLAS_NUM_THREADS=1",
        "-e",
        "OMP_NUM_THREADS=1",
        "-e",
        "MKL_NUM_THREADS=1",
    ]
    probe = (
        "import json,platform;from importlib.metadata import version;"
        "print(json.dumps(dict(arch=platform.machine(),"
        "python=platform.python_version(),"
        "packages={k:version(k) for k in ['anndata','numpy','scipy',"
        "'pandas','pyarrow','h5py']})))"
    )
    info = json.loads(
        subprocess.check_output(
            [*options, "--entrypoint", "python3.13", image, "-c", probe]
        )
    )
    info["image_id"] = image
    (target / "runtime.json").write_bytes(canonical_json(info))
    for key in sorted(_read(root / "seeds.json")):
        inputs = root / "inputs" / key
        output = target / key
        output.mkdir()
        request = _sha(inputs / "request.json")
        subprocess.run(
            [
                *options,
                "-v",
                f"{inputs}:/inputs:ro",
                "-v",
                f"{output}:/outputs",
                "--entrypoint",
                "python3.13",
                image,
                "-m",
                "rna_kernels.mounted_m2",
                request,
            ],
            check=True,
            timeout=600,
        )
        summary = _read(output / "summary.json")
        if summary["request_sha256"] != request or summary["output_sha256"] != {
            k: _sha(output / k) for k in ("result.json", "plot_sidecar.json")
        }:
            raise ValueError("Mounted artifact binding differs")


def _parquet(table):
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="NONE")
    return buf.getvalue()


def _family(payload):
    table = family_table(payload)
    return _parquet(
        table.append_column(
            "most_influential_donor",
            pa.array(
                [r["most_influential_donor"] for r in payload["rows"]], type=pa.string()
            ),
        )
    )


def _sensitivity(payload):
    tables = {}
    for row in payload["sensitivity"]:
        tables.setdefault(row["solver"], []).append(
            dict(
                gene_id=row["gene_id"],
                effect=row["effect"],
                p_value=row["p_value"],
                q_value=row["q_value"],
                estimate_status=row["estimate_status"],
                missing_reason=None
                if row["estimate_status"] == "estimated"
                else row["estimate_status"],
            )
        )
    return {name: _parquet(pa.Table.from_pylist(rows)) for name, rows in tables.items()}


def _compare_pair(a, b, root, key, mode):
    folders = [root / lane / key for lane in (a, b)]
    fits = [_read(d / "result.json") for d in folders]
    info = [_read(d.parent / "runtime.json") for d in folders]
    runtime = [
        ReplayRuntime(
            f["arch"],
            f["image_id"],
            {"python": f["python"], **f["packages"], **r["diagnostics"]["versions"]},
            1,
        )
        for f, r in zip(info, fits, strict=True)
    ]
    summaries = [{"design_rank": r["diagnostics"]["design_rank"]} for r in fits]
    tables = [{"primary": _family(r), **_sensitivity(r)} for r in fits]
    if tables[0].keys() != tables[1].keys():
        raise ValueError("Sensitivity solver inventory differs")
    comparisons = {}
    for method in tables[0]:
        comparisons[method] = verify_numerical_equivalence(
            tables[0][method],
            tables[1][method],
            mode=mode,
            source_runtime=runtime[0],
            target_runtime=runtime[1],
            source_summary=summaries[0],
            target_summary=summaries[1],
        )
    digests = [
        {
            name: _sha(d / name)
            for name in ("result.json", "plot_sidecar.json", "summary.json")
        }
        for d in folders
    ]
    identity_fields = [
        "parameters",
        "profile_inventory",
        "design",
        "donor_count",
        "input_sha256",
        "interval",
        "method",
        "status",
        "calibration_status",
        "clinical_release_allowed",
    ]
    if any(fits[0][k] != fits[1][k] for k in identity_fields):
        raise ValueError("Discrete receipt identity differs")
    passed = all(r["passed"] for r in comparisons.values()) and (
        mode != SAME_ARCH or digests[0] == digests[1]
    )
    first = next(r for r in fits[0]["rows"] if r["estimate_status"] == "estimated")
    return dict(
        passed=passed,
        digests=digests,
        per_method={
            k: {
                "passed": v["passed"],
                "checks": v["checks"],
                "violations": v["violations"],
            }
            for k, v in comparisons.items()
        },
        sample_fitted_gene={
            k: first[k]
            for k in [
                "gene_id",
                "effect",
                "se",
                "ci_low",
                "ci_high",
                "p_value",
                "q_value",
                "lodo_expected",
                "lodo_refits",
                "influence_flags",
            ]
        },
    )


def report(root, destination):
    seeds = _read(root / "seeds.json")
    result = {}
    for mode, other in ((SAME_ARCH, "arm_repeat"), (CROSS_ARCH, "amd")):
        result[mode] = {
            key: _compare_pair("arm", other, root, key, mode) for key in sorted(seeds)
        }
    compact = dict(
        calibration_status="uncalibrated_L1",
        clinical_release_allowed=False,
        seeds=seeds,
        inputs={k: _sha(root / "inputs" / k / "request.json") for k in seeds},
        runtimes={
            lane: _read(root / lane / "runtime.json")
            for lane in ("arm", "amd", "arm_repeat")
        },
        mode=(
            "Complete Python and R kernel via python3.13 -m rna_kernels.mounted_m2. "
            "Read-only inputs, installed code, emulated AMD64."
        ),
        lanes=result,
        passed=all(v["passed"] for lane in result.values() for v in lane.values()),
    )
    destination.write_text(
        json.dumps(compact, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("prepare", "replay", "report"):
        command = commands.add_parser(name)
        command.add_argument("root", type=Path)
        if name == "replay":
            command.add_argument("lane", choices=["arm", "arm_repeat", "amd"])
            command.add_argument("image")
        if name == "report":
            command.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.root.resolve())
    elif args.action == "replay":
        replay(args.root.resolve(), args.lane, args.image)
    else:
        report(args.root.resolve(), args.destination)
