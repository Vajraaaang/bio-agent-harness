"""Verify calibration and the archived outputs from original and resumed workers."""

import hashlib
import io
import json
import tarfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.stats import beta, false_discovery_control

HERE = Path(__file__).resolve().parent
KEY = ["study", "method", "gene_id"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_study_bounds(table, methods):
    """Independently check observed raw rejection counts, study errors, BH and U."""
    for method, track in table.groupby("method"):
        receipt = methods[method]
        n_studies = n_positive = n_estimated = raw_rejections = 0
        for _, group in track.groupby("study"):
            assert set(group.gene_id) == {f"gene{i:02}" for i in range(32)}
            p, q = group.p_value.to_numpy(), group.q_value.to_numpy()
            finite = np.isfinite(p)
            assert np.array_equal(finite, np.isfinite(q))
            assert np.array_equal(~finite, group.missing_reason.notna())
            assert np.all(
                (p[finite] >= 0) & (p[finite] <= q[finite]) & (q[finite] <= 1)
            )
            family = np.where(finite, p, 1.0)
            bh = false_discovery_control(family)
            np.testing.assert_allclose(q[finite], bh[finite], atol=1e-14, rtol=0)
            n_estimated += int(finite.sum())
            raw_rejections += int(np.sum(p <= 0.05))
            if finite.all():
                n_studies += 1
                n_positive += int(np.any(q <= 0.05))
        assert n_estimated == receipt["estimated_genes"]
        assert raw_rejections == receipt["raw_feature_type_I_numerator"]
        assert n_studies == receipt["complete_studies"]
        assert n_positive == receipt["complete_studies_with_discoveries"]
        if n_studies == 1200:
            upper = (
                1.0
                if n_positive == n_studies
                else beta.isf(0.025 / 4, n_positive + 1, n_studies - n_positive)
            )
            assert abs(upper - receipt["upper_confidence_bound"]) < 1e-12
            assert bool(upper <= 0.075) == receipt["passes_depth_null_bound"]
        else:
            assert receipt["upper_confidence_bound"] is None


def check_archive(tar, table, batches):
    """Match each atomic checkpoint or detached R output to the final families."""
    for batch in batches:
        i = batch["start"]
        subset = table.loc[table.study.between(i, i + 24)]
        if "checkpoint_binding" in batch:
            stem = f"atomic/batch-{i:04}"
            meta = tar.extractfile(f"{stem}.json").read()
            assert digest(meta) == batch["checkpoint_receipt_sha256"]
            raw = tar.extractfile(f"{stem}.parquet").read()
            assert digest(raw) == json.loads(meta)["parquet_sha256"]
            old = pq.read_table(io.BytesIO(raw)).to_pandas()
            pd.testing.assert_frame_equal(
                old.sort_values(KEY).reset_index(drop=True),
                subset.sort_values(KEY).reset_index(drop=True),
                check_exact=True,
            )
        else:
            raw = tar.extractfile(f"detached/batch-{i:04}-R.json").read()
            assert digest(raw) == batch["original_R_output_sha256"]
            primary = subset.loc[subset.method != "moran_unadjusted"].set_index(KEY)
            seen = set()
            for section in json.loads(raw)["sections"]:
                study = int(section["donor_id"][1:])
                for method in primary.index.unique("method"):
                    for gene, values in section[method].items():
                        key = (study, method, gene)
                        assert key not in seen
                        seen.add(key)
                        row = primary.loc[key]
                        if values["p_value"] is None:
                            assert pd.isna(row.p_value) and pd.isna(row.q_value)
                            assert row.missing_reason == values["missing_reason"]
                        else:
                            assert row.p_value == values["p_value"]
                            assert row.q_value == values["q_value"]
            assert seen == set(primary.index)


def main():
    results = json.loads((HERE / "depth-results.json").read_bytes())
    protocol = HERE.parent / "depth-protocol-v2.json"
    assert digest(protocol.read_bytes()) == results["protocol_sha256"]
    tab = HERE / "depth-study-results.parquet"
    assert digest(tab.read_bytes()) == results["study_results_sha256"]
    table = pq.read_table(tab).to_pandas()
    assert len(table) == 1200 * 32 * 4 and not table.duplicated(KEY).any()
    assert set(table.study) == set(range(1200))
    assert set(table.method) == set(json.loads(protocol.read_bytes())["methods"])
    check_study_bounds(table, results["methods"])
    meta = results["custody"]
    custody = (HERE / meta["receipt"]).read_bytes()
    assert digest(custody) == meta["sha256"]
    archive = HERE / meta["archive"]
    assert digest(archive.read_bytes()) == meta["sha256_archive"]
    with tarfile.open(archive, "r:gz") as tar:
        check_archive(tar, table, json.loads(custody)["batches"])
    first = pq.read_table(HERE.parent / "depth-study-results.parquet").to_pandas()
    primary = table.method != "nnsvg"
    pd.testing.assert_frame_equal(
        table.loc[primary].sort_values(KEY).reset_index(drop=True),
        first.loc[first.method != "nnsvg"].sort_values(KEY).reset_index(drop=True),
        check_exact=True,
    )
    print("Verified 153600 gene estimates, 4800 BH families and 48 archived batches.")


if __name__ == "__main__":
    main()
