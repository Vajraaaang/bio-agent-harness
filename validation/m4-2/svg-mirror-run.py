"""Run the opt-in grid sensitivity on the two staged synthetic cohort mirrors."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from devbench.core.spatial_reference_cohorts import synthetic_mirror
from rna_kernels.spatial_io import _generated_count_admission, verify_spatial_stage
from rna_kernels.spatial_svg import TRACKS, run_spatial_svg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stages-root", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    summaries = {}
    rows = []
    for cohort in ("kuppe_2022", "spatialDLPFC"):
        stage = args.stages_root / cohort
        result = run_spatial_svg(
            stage,
            admission=_generated_count_admission(
                stage, synthetic_mirror(cohort)[1], generator=cohort
            ),
            image=args.image,
            include_nnsvg=True,
            allow_projection_recovery=True,
            timeout_seconds=1800,
        )
        sections = result.pop("sections")
        counts = {}
        for method in TRACKS:
            fitted, called = 0, 0
            reasons = Counter()
            for s in sections:
                for gene, value in s[method].items():
                    rows.append(
                        {
                            "cohort": cohort,
                            "donor_id": s["donor_id"],
                            "section_id": s["section_id"],
                            "method": method,
                            "gene_id": gene,
                            **value,
                            "gene_depth_correlation": s["gene_depth_correlations"][
                                gene
                            ],
                            "collapsed": gene in s["collapsed_gene_ids"],
                            "section_depth_hold": s["capture_depth_confounded"],
                        }
                    )
                    if value["p_value"] is None:
                        reasons[value["missing_reason"]] += 1
                    else:
                        fitted += 1
                        called += int(value["q_value"] <= 0.05)
            counts[method] = {
                "estimated": fitted,
                "called": called,
                "missing": dict(reasons),
            }
        summaries[cohort] = {
            **result,
            "stage_metadata": verify_spatial_stage(stage),
            "spots": sum(s["n_spots"] for s in sections),
            "sections": len(sections),
            "donors": len({s["donor_id"] for s in sections}),
            "sections_with_depth_hold": sum(
                s["capture_depth_confounded"] for s in sections
            ),
            "kernel_modes": dict(Counter(s["sparkx_kernel_mode"] for s in sections)),
            "tracks": counts,
        }
    path = args.out / "svg-mirror-families.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path, compression="zstd")
    doc = {
        "schema": "devbench.m4-spatial-svg-mirrors/1",
        "source": (
            "Deterministic synthetic mirrors of published donor/section "
            "membership; generated spot counts, coordinates, masks and annotations."
        ),
        "families_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "cohorts": summaries,
        "clinical_release_allowed": False,
    }
    (args.out / "svg-mirrors.json").write_text(
        json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    main()
