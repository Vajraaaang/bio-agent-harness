"""Replay the pre-frozen discontinuous-mask, 100x capture-depth NB null."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy import sparse
from scipy.stats import beta, false_discovery_control

from devbench.core.spatial_analysis import (
    SpatialPatternSpec,
    _autocorrelation,
    build_spatial_graph,
)
from rna_kernels.numerical_equivalence import (
    CROSS_ARCH,
    SAME_ARCH,
    ReplayRuntime,
    verify_numerical_equivalence,
)
from rna_kernels.spatial_io import _generated_count_admission, stage_spatial_inputs
from rna_kernels.spatial_svg import SCRIPT, TRACKS, run_spatial_svg

PROTOCOL_SHA = "0ea2fdab8f4e84db7dd51e6231c3f1bc088c6e26cdaf69b052cc8e7ebb74aeec"
ROOT = Path(__file__).resolve().parents[1]
METHODS = ("moran_unadjusted", *TRACKS)
STUDIES = 1200


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")


def generate(study):
    rng = np.random.default_rng(np.random.SeedSequence([2026112842, study]))
    grid = np.indices((12, 12)).reshape(2, -1).T[:, ::-1]
    right = grid[:, 0] >= 6
    coords = grid.astype(float)
    coords[right, 0] += 6
    coords += rng.uniform(-0.10, 0.10, coords.shape)
    mu = np.where(right, 4800, 48)[:, None] / 32
    counts = rng.negative_binomial(4, 4 / (4 + mu), size=(len(grid), 32))
    donor = f"d{study:04}"
    spots = [
        dict(
            spot_id=f"{donor}_{i}",
            donor_id=donor,
            section_id="s",
            x=float(x),
            y=float(y),
            tissue_mask_id=("R" if right[i] else "L"),
        )
        for i, (x, y) in enumerate(coords)
    ]
    masks = []
    for label, left, high in [("L", -0.5, 5.5), ("R", 11.5, 17.5)]:
        corners = [[left, -0.5], [high, -0.5], [high, 11.5], [left, 11.5], [left, -0.5]]
        masks.append(
            dict(
                donor_id=donor,
                section_id="s",
                tissue_mask_id=label,
                geometry=dict(type="Polygon", coordinates=[corners]),
            )
        )
    return spots, counts, [f"gene{i:02}" for i in range(32)], masks


def moran(spots, counts, genes):
    xy = np.array([[s["x"], s["y"]] for s in spots])
    masks = np.array([s["tissue_mask_id"] for s in spots])
    graph = build_spatial_graph(
        xy, [(s["donor_id"], s["section_id"]) for s in spots], k=6
    ).tocoo()
    inside = masks[graph.row] == masks[graph.col]
    graph = sparse.csr_matrix(
        (graph.data[inside], (graph.row[inside], graph.col[inside])), shape=graph.shape
    )
    left, right = graph.nonzero()
    gaps = int((masks[left] != masks[right]).sum() // 2)
    totals = counts.sum(axis=1)
    if np.any(totals == 0):
        raise ValueError("unexpected empty synthetic spot")
    expression = np.log1p(counts / totals[:, None] * 1e6)
    spec = SpatialPatternSpec(
        counts_sha256="0" * 64,
        metadata_sha256="0" * 64,
        coordinate_frame="slide",
        coordinate_units="um",
        k=6,
    )
    p = _autocorrelation(expression, graph, [np.arange(len(spots))], spec)[2]
    q = false_discovery_control(p)
    return {
        g: {"p_value": float(a), "q_value": float(b), "missing_reason": None}
        for g, a, b in zip(genes, p, q, strict=True)
    }, gaps


def cached_batch(studies, image, temp):
    """Only reuse a complete atomic receipt bound to this image and worker."""
    prefix = temp / f"batch-{studies[0]:04}"
    saved = prefix.with_suffix(".json")
    binding = {
        "studies": studies,
        "image": image,
        "protocol": PROTOCOL_SHA,
        "worker": digest(SCRIPT),
        "benchmark": digest(Path(__file__)),
    }
    if saved.exists():
        receipt = json.loads(saved.read_bytes())
        path = prefix.with_suffix(".parquet")
        if binding != receipt["binding"] or digest(path) != receipt["parquet_sha256"]:
            raise ValueError("checkpoint_binding_mismatch")
        return path, receipt["run"], receipt["first_result"]
    path, run, first = run_batch(studies, image, temp)
    receipt = {
        "binding": binding,
        "parquet_sha256": digest(path),
        "run": run,
        "first_result": first,
    }
    transient = saved.with_suffix(".pending")
    write_json(transient, receipt)
    transient.replace(saved)
    return path, run, first


def run_batch(studies, image, temp):
    counts, spots, masks = [], [], []
    baseline, gaps = {}, {}
    for study in studies:
        rows, matrix, genes, polys = generate(study)
        baseline[study], gaps[study] = moran(rows, matrix, genes)
        spots.extend(rows)
        counts.append(sparse.csr_matrix(matrix))
        masks.extend(polys)
    with tempfile.TemporaryDirectory(dir=temp) as work:
        stage = stage_spatial_inputs(
            Path(work) / "stage",
            spots,
            sparse.vstack(counts),
            genes,
            masks,
            provenance={
                "design": "generated_raw_negative_binomial",
                "protocol_sha256": PROTOCOL_SHA,
                "studies": studies,
            },
        )
        result = run_spatial_svg(
            stage,
            admission=_generated_count_admission(
                stage, sparse.vstack(counts), generator=PROTOCOL_SHA
            ),
            image=image,
            include_nnsvg=True,
            timeout_seconds=1800,
        )
    rows_out = []
    for section in result["sections"]:
        study = int(section["donor_id"][1:])
        section["moran_unadjusted"] = baseline[study]
        for method in METHODS:
            for gene, values in section[method].items():
                rows_out.append(
                    {"study": study, "method": method, "gene_id": gene, **values}
                )
    path = temp / f"batch-{studies[0]:04}.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            rows_out,
            schema=pa.schema(
                [
                    ("study", pa.int32()),
                    ("method", pa.string()),
                    ("gene_id", pa.string()),
                    ("p_value", pa.float64()),
                    ("q_value", pa.float64()),
                    ("missing_reason", pa.string()),
                ]
            ),
        ),
        path,
    )
    start = next(iter(studies))
    print(f"batch {start} complete", flush=True)
    return (
        path,
        {
            "image_id": result["image_id"],
            "runtime": result["runtime"],
            "worker_sha256": result["worker_sha256"],
            "input_manifest_sha256": result["stage_manifest_sha256"],
            "studies": [studies[0], studies[-1]],
            "kernel_modes": dict(
                Counter(s["sparkx_kernel_mode"] for s in result["sections"])
            ),
            "cross_gap_edges": sum(gaps.values()),
        },
        (result if start == 0 else None),
    )


def summarize(rows):
    reasons = Counter(r["missing_reason"] for r in rows if r["p_value"] is None)
    valid = [r for r in rows if r["p_value"] is not None]
    valid_per_study = Counter(r["study"] for r in valid)
    complete = {s for s, n in valid_per_study.items() if n == 32}
    discoveries = {r["study"] for r in valid if r["q_value"] <= 0.05} & complete
    n, x = len(complete), len(discoveries)
    upper = (
        float(beta.ppf(1 - 0.025 / 4, x + 1, n - x))
        if n == STUDIES and x < n
        else (1.0 if n == x == STUDIES else None)
    )
    return {
        "complete_studies": n,
        "expected_studies": STUDIES,
        "complete_studies_with_discoveries": x,
        "null_study_error_rate": x / n if n == STUDIES else None,
        "upper_confidence_bound": upper,
        "passes_depth_null_bound": upper is not None and upper <= 0.075,
        "estimated_genes": len(valid),
        "expected_gene_fits": 32 * STUDIES,
        "raw_feature_type_I": sum(r["p_value"] <= 0.05 for r in valid) / len(valid)
        if len(valid) == 32 * STUDIES
        else None,
        "missing_reasons": dict(reasons),
    }


def runtime_for(result):
    rt = result["runtime"]
    pins = {
        name: value
        for name, value in rt.items()
        if name in {"SPARK", "CompQuadForm", "Matrix", "arrow", "nnSVG"}
        and isinstance(value, str)
    }
    pins["R"] = rt["R"].split()[2]
    return ReplayRuntime(
        rt["arch"],
        result["image_id"],
        pins,
        int(rt["threads"]),
        blas_library=rt["BLAS"],
    )


def family(result, method):
    section = next(s for s in result["sections"] if s["donor_id"] == "d0000")
    data = section[method]
    rows = [
        {
            "gene_id": gene,
            "estimate_status": "estimated" if v["p_value"] is not None else "failed",
            # An unsigned spatial omnibus has no fitted directional coefficient.
            "effect": None,
            "depth_correlation_rho": section["gene_depth_correlations"][gene],
            "collapsed": gene in section["collapsed_gene_ids"],
            **v,
        }
        for gene, v in data.items()
    ]
    table = pa.Table.from_pylist(
        rows,
        schema=pa.schema(
            [
                ("gene_id", pa.string()),
                ("estimate_status", pa.string()),
                ("effect", pa.float64()),
                ("depth_correlation_rho", pa.float64()),
                ("collapsed", pa.bool_()),
                ("p_value", pa.float64()),
                ("q_value", pa.float64()),
                ("missing_reason", pa.string()),
            ]
        ),
    )
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    return buffer.getvalue()


def parity(source, target, mode):
    results = {}
    for method in TRACKS:
        left = family(source, method)
        right = family(target, method)
        if not all(
            row["estimate_status"] == "estimated"
            for b in [left, right]
            for row in pq.read_table(io.BytesIO(b)).to_pylist()
        ):
            results[method] = {
                "passed": False,
                "reason": "incomplete_or_unavailable_estimates",
            }
            continue
        # SPARK-X projects into two coordinate dimensions. nnSVG fits an intercept.
        summary = {
            "design_rank": 1 if method == "nnsvg" else 2,
            "comparison": "spatial_omnibus",
        }
        results[method] = verify_numerical_equivalence(
            left,
            right,
            mode=mode,
            source_runtime=runtime_for(source),
            target_runtime=runtime_for(target),
            source_summary=summary,
            target_summary=summary,
        )
    return results


def replay_study_zero(output, source_image, target_image):
    """Bridge the production image pair to the two retained study-zero runs."""
    import subprocess

    references = ROOT / "validation/m4-2"
    runs = []
    with tempfile.TemporaryDirectory() as tmp:
        for image in (source_image, source_image, target_image):
            embedded = subprocess.check_output(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--pull",
                    "never",
                    "--network",
                    "none",
                    "--read-only",
                    "--entrypoint",
                    "sha256sum",
                    image,
                    "/opt/rna/runtime/rna_kernels/r/spatial_sparkx_nnsvg.R",
                ],
                text=True,
            )
            if embedded.split()[0] != digest(SCRIPT):
                raise ValueError("release_worker_differs_from_benchmark")
            _, _, result = run_batch([0], image, Path(tmp))
            runs.append(result)
    comparisons = {}
    for method in TRACKS:
        name = "svg-comparator-study0.json" if method == "nnsvg" else "svg-study0.json"
        path = references / name
        reference = json.loads(path.read_bytes())
        comparisons[method] = {
            "reference": name,
            "reference_sha256": digest(path),
            "identical": reference["sections"][0][method]
            == runs[0]["sections"][0][method],
        }
    write_json(
        output / "release-worker-replay.json",
        {
            "protocol_sha256": PROTOCOL_SHA,
            "primary_image": source_image,
            "target_image": target_image,
            "method_definition": (
                "Unsigned spatial omnibus with no directional coefficient. "
                "Depth rho is a separate diagnostic."
            ),
            "scope": (
                "Frozen study 0. Interpret architecture and emulation "
                "with worker-images.json."
            ),
            "runtime": [r["runtime"] for r in runs],
            "worker_sha256": runs[0]["worker_sha256"],
            "matched_reference_tracks": comparisons,
            "same_arch": parity(runs[0], runs[1], SAME_ARCH),
            "cross_arch": parity(runs[0], runs[2], CROSS_ARCH),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--parity-image", required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--checkpoint-dir", type=Path)
    parser.add_argument("--replay-study-zero", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "validation/m4-2")
    args = parser.parse_args()
    protocol = ROOT / "validation/m4-2/depth-protocol-v2.json"
    if digest(protocol) != PROTOCOL_SHA:
        raise ValueError("protocol_changed")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.replay_study_zero:
        replay_study_zero(args.out, args.image, args.parity_image)
        return
    workspace = (
        nullcontext(args.checkpoint_dir)
        if args.checkpoint_dir
        else tempfile.TemporaryDirectory()
    )
    with workspace as tmp:
        temp = Path(tmp)
        temp.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            batches = list(
                pool.map(
                    partial(cached_batch, image=args.image, temp=temp),
                    [
                        list(range(i, min(i + 25, STUDIES)))
                        for i in range(0, STUDIES, 25)
                    ],
                )
            )
        out = args.out / "depth-study-results.parquet"
        table = pa.concat_tables([pq.read_table(p) for p, _, _ in batches])
        pq.write_table(table, out, compression="zstd")
        rows = table.to_pylist()
        receipts = [r for _, r, _ in batches]
        source = batches[0][2]
        assert source is not None
        selected = next(s for s in source["sections"] if s["donor_id"] == "d0000")
        exemplar = {
            **source,
            "sections": [selected],
            "depth_correlation_rho": selected["depth_correlation_rho"],
            "capture_depth_confounded": selected["capture_depth_confounded"],
            "stage_studies": [0, 24],
        }
        write_json(args.out / "svg-study0.json", exemplar)
        write_json(
            args.out / "depth-results.json",
            {
                "protocol_sha256": PROTOCOL_SHA,
                "study_results_sha256": digest(out),
                "runtime": source["runtime"],
                "source_sha256": digest(Path(__file__)),
                "claimed_evidence": "L1_execution_and_depth_null_measurements",
                "methods": {
                    m: summarize([r for r in rows if r["method"] == m]) for m in METHODS
                },
                "batches": receipts,
                "clinical_release_allowed": False,
            },
        )
        with tempfile.TemporaryDirectory(dir=temp) as replay:
            _, _, repeat = run_batch([0], args.image, Path(replay))
            _, _, opposite = run_batch([0], args.parity_image, Path(replay))
        write_json(
            args.out / "svg-parity.json",
            {
                "study": 0,
                "protocol_sha256": PROTOCOL_SHA,
                "same_arch": parity(source, repeat, SAME_ARCH),
                "cross_arch": parity(source, opposite, CROSS_ARCH),
                "effect_field": (
                    "No signed coefficient for a spatial omnibus. "
                    "Raw gene-depth Spearman rho is checked separately."
                ),
                "source_runtime": source["runtime"],
                "target_runtime": opposite["runtime"],
                "source_image": args.image,
                "target_image": args.parity_image,
            },
        )


if __name__ == "__main__":
    main()
