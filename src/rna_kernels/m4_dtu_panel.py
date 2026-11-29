"""Evaluate outcome-blind synthetic transcript rows from an E4 evaluation view."""

import csv
import re
from collections import defaultdict
from pathlib import Path

from devbench.core._files import hash_bounded_file
from devbench.core._hashing import canonical_sha256
from devbench.core._rna_solver_inputs import _raw_count
from devbench.core.bulk_dtu import BulkDTUSpec, fit_bulk_dtu


def _read(path):
    # stage_benchmark_split emits numerical features as decimal strings.
    with path.open(newline="") as handle:
        reader = csv.reader(handle, strict=True)
        header = next(reader, [])
        fields = header[5:]
        if (
            header[:5] != ["item_id", "unit_id", "partition", "truth", "parent"]
            or len(set(header)) != len(header)
            or len(fields) > 128
            or any(not re.fullmatch(r"(control|treated)_[0-9]+", x) for x in fields)
            or any(
                sum(x.startswith(arm + "_") for x in fields) < 2
                for arm in ("control", "treated")
            )
        ):
            raise ValueError(
                "Expected independent synthetic donor columns and gene parent"
            )
        studies = defaultdict(list)
        items = set()
        for row in reader:
            if len(row) != len(header):
                raise ValueError("Invalid synthetic DTU panel row")
            item, study, part, truth, parent, *counts = row
            if (
                not item
                or not study
                or item in items
                or len(items) >= 100_000
                or truth
                or part not in {"training", "null"}
            ):
                raise ValueError("Expected unique outcome-blind evaluation items")
            items.add(item)
            studies[study].append(
                (item, str(_raw_count(parent)), tuple(_raw_count(x) for x in counts))
            )
    if not studies:
        raise ValueError("Empty DTU calibration partition")
    return fields, studies


def _write_csv(path, rows):
    with path.open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)
    return hash_bounded_file(path, 512 << 20)


def _study(fields, rows, root, engine, image, alpha):
    samples, meta, mapping = (
        root / name for name in ("counts.csv", "donors.csv", "mapping.csv")
    )
    counts_sha = _write_csv(
        samples,
        [
            ["sample_id", *(r[0] for r in rows)],
            *([s, *(r[2][i] for r in rows)] for i, s in enumerate(fields)),
        ],
    )
    meta_sha = _write_csv(
        meta,
        [
            ["sample_id", "donor_id", "condition"],
            *([s, s, s.split("_")[0]] for s in fields),
        ],
    )
    mapping_sha = _write_csv(
        mapping, [["transcript_id", "gene_id"], *((r[0], r[1]) for r in rows)]
    )
    spec = BulkDTUSpec.model_validate(
        {
            "counts_sha256": counts_sha,
            "metadata_sha256": meta_sha,
            "mapping_sha256": mapping_sha,
            "contrast": {"numerator": "treated", "denominator": "control"},
            "target_ofdr": alpha,
        }
    )
    return fit_bulk_dtu(
        samples, meta, mapping, spec, engine=engine, image_id=image, mounted=True
    )


def fit_panel(path: Path, root: Path, params, image):
    fields, studies = _read(path)
    estimates: list[dict[str, str | int | None]] = []
    receipts = {}
    for study, rows in studies.items():
        result = _study(
            fields, rows, root, params["engine"], image, params.get("target_ofdr", 0.05)
        )
        receipts[study] = result["receipt_sha256"]
        # An unestimated child or parent stays missing. The E4 evaluator refuses
        # an incomplete candidate instead of counting abstentions as true negatives.
        calls: dict[str, int | None] = {item: None for item, _, _ in rows}
        for gene in result["gene_statistics"]:
            for tx in gene["transcript_statistics"]:
                if gene["gene_p"] is not None and tx["tx_p"] is not None:
                    calls[tx["feature_id"]] = int(tx["status"] == "confirmed")
        estimates.extend(
            {"item_id": item, "prediction": call} for item, call in calls.items()
        )
    data = {
        "format": "devbench.e4-dtu-calls/1",
        "clinical_release_allowed": False,
        "engine": params["engine"],
        "study_receipt_sha256s": receipts,
        "predictions": estimates,
        "unestimated_items": sum(r["prediction"] is None for r in estimates),
        "evaluation_sha256": hash_bounded_file(path, 512 << 20),
    }
    return {**data, "receipt_sha256": canonical_sha256(data)}
