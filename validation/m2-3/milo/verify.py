"""Replay the synthetic Milo fits or score independent donor-null draws."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import beta

from rna_kernels import mounted_milo as mm
from rna_kernels.canonical import canonical_json
from rna_kernels.numerical_equivalence import (
    CROSS_ARCH,
    SAME_ARCH,
    ReplayRuntime,
    verify_numerical_equivalence,
)
from tests.test_adr26_milo_da import (
    _docker_runner,
    _fixture,
    _metadata,
    _params,
    _repeated_fixture,
)


def null_score(path, stratum, n_required=1200):
    frame = pd.read_csv(path)
    if not frame.study.tolist() == list(range(1, len(frame) + 1)):
        raise ValueError(
            "Missing, duplicate or unordered independent study identifiers"
        )
    if not frame.failed.isin(
        [True, False]
    ).all() or not frame.any_discovery.isna().equals(frame.failed):
        raise ValueError("Failed studies must be explicitly marked")
    if not frame.loc[~frame.failed, "any_discovery"].isin([True, False]).all():
        raise ValueError("Expected a study-level binary global-null endpoint")
    outcomes = frame.any_discovery
    failed = int(frame.failed.sum())
    n = len(frame)
    positives = int(outcomes.sum())
    # Missing/failed studies count as events in the conservative bound. They also
    # preclude qualifying the procedure until their estimability is resolved.
    delta = 0.025 / 3
    events = positives + failed
    upper = 1.0 if events == n else float(beta.ppf(1 - delta, events + 1, n - events))
    return dict(
        stratum=stratum,
        studies=n,
        discoveries=positives,
        failures=failed,
        rate=positives / n if not failed else None,
        conservative_upper=upper,
        delta=delta,
        threshold=0.075,
        required_n=n_required,
        null_gate_passed=n == n_required and not failed and upper <= 0.075,
        draw_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def _family(report):
    rows = []
    for entry in report["rows"]:
        row = dict(entry)
        row["gene_id"] = row.pop("center_cell_id")
        row["estimate_status"] = "estimated" if row["p_value"] is not None else "failed"
        # Spatial FDR is separately verified under the ADR-16 probability tolerances.
        row.pop("spatial_fdr")
        extras = sorted(k for k in row if k == "se" or k.endswith("_variance"))
        if extras:
            row["glmm_fields"] = extras
            row["values"] = [row.pop(k) for k in extras]
        rows.append(row)
    stream = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pylist(rows), stream)
    return stream.getvalue().to_pybytes()


def parity(left, right, runtimes, mode):
    reports = [json.loads(path.read_bytes()) for path in (left, right)]
    data = (
        [path.read_bytes() for path in (left, right)]
        if mode == SAME_ARCH
        else [_family(r) for r in reports]
    )
    a, b = reports
    ranks = [{"design_rank": r["design_rank"]} for r in reports]
    status = verify_numerical_equivalence(
        *data,
        mode=mode,
        source_runtime=runtimes[0],
        target_runtime=runtimes[1],
        source_summary=ranks[0],
        target_summary=ranks[1],
    )
    failures = []
    boundary = []
    if {k: v for k, v in a.items() if k != "rows"} != {
        k: v for k, v in b.items() if k != "rows"
    }:
        failures.append("receipt_metadata")
    for x, y in zip(a["rows"], b["rows"], strict=True):
        u, v = x["spatial_fdr"], y["spatial_fdr"]
        ident = x["center_cell_id"]
        if (
            x["effect"] is not None
            and y["effect"] is not None
            and np.sign(x["effect"]) != np.sign(y["effect"])
        ):
            failures.append(ident)
        if u is None or v is None:
            if u != v:
                failures.append(ident)
            continue
        if (
            not 0 <= u <= 1
            or not 0 <= v <= 1
            or abs(u - v) > 1e-5
            or abs(np.log10(max(u, 1e-300)) - np.log10(max(v, 1e-300))) > 5e-4
        ):
            failures.append(ident)
        if min(abs(u - 0.05), abs(v - 0.05)) <= 2e-5:
            boundary.append(ident)
        elif (u <= 0.05) != (v <= 0.05):
            failures.append(ident)
    status["spatial_fdr_boundary"] = boundary
    status["additional_violations"] = failures
    status["passed"] &= not failures
    return status


def run_parity(args):
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp).resolve()
        params = _params()
        if args.design.startswith("repeated"):
            path = _repeated_fixture(base)
            params.update(k=130, prop=0.012, glmm_solver=args.design.split("_")[1])
        else:
            design = (
                None
                if args.design == "independent"
                else _metadata(
                    [(f"d{i}", group) for i in range(8) for group in ("a", "b")]
                )
            )
            path = _fixture(base, design)
        runtimes, files = [], []
        for num, (arch, image) in enumerate(
            [("arm64", args.arm), ("arm64", args.arm), ("amd64", args.amd)]
        ):
            bind = (
                subprocess.check_output(
                    [
                        "docker",
                        "image",
                        "inspect",
                        "--format",
                        "{{.Id}} {{.Architecture}}",
                        image,
                    ],
                    text=True,
                )
                .strip()
                .split()
            )
            if bind[1] != arch:
                raise ValueError("Image architecture differs")
            original = mm.run_r
            try:
                mm.run_r = _docker_runner(bind[0], arch)
                out = base / str(num)
                out.mkdir()
                files.append(
                    mm.run_m2("scrna_milo_da", {"embedding": path}, params, out)[
                        "result"
                    ]
                )
            finally:
                mm.run_r = original
            fit = json.loads(files[-1].read_bytes())
            runtimes.append(ReplayRuntime(arch, bind[0], fit["package_versions"], 1))
        return dict(
            stratum=args.design,
            neighborhoods=fit["n_nhoods"],
            n_donors=fit["n_donors"],
            same=parity(files[0], files[1], runtimes[:2], SAME_ARCH),
            cross=parity(files[0], files[2], [runtimes[0], runtimes[2]], CROSS_ARCH),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(required=True, dest="cmd")
    p = cmds.add_parser("parity")
    p.add_argument(
        "design",
        choices=["paired", "independent", "repeated_Fisher", "repeated_HE-NNLS"],
    )
    p.add_argument("arm")
    p.add_argument("amd")
    p.add_argument("output", type=Path)
    n = cmds.add_parser("null")
    n.add_argument("design", choices=["paired", "independent", "repeated"])
    n.add_argument("csv", type=Path)
    n.add_argument("output", type=Path)
    a = parser.parse_args()
    r = run_parity(a) if a.cmd == "parity" else null_score(a.csv, a.design)
    a.output.write_bytes(canonical_json(r))
