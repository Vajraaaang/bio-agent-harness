"""Prospective cohort, hierarchical error endpoint, replay and DTU route tests."""

import json
from copy import deepcopy

import pytest

from rna_kernels.bulk_dtu_mounted import ENGINES, r_gene_statistics, run_r_studies
from scripts import benchmark_m4_dtu_calibration as calibration


def test_freeze_is_exclusive_and_generators_disjoint(tmp_path):
    output = tmp_path / "protocol.json"
    calibration.freeze(output, "release")
    with pytest.raises(FileExistsError):
        calibration.freeze(output, "pilot")
    frozen = json.loads(output.read_bytes())
    assert frozen == calibration.protocol("release")
    assert frozen["studies_per_regime"] == {"null": 1200, "planted": 600}
    assert set(frozen["methods"]) == set(ENGINES)
    assert (
        frozen["cohort_id_offset"] != calibration.protocol("pilot")["cohort_id_offset"]
    )
    job, affected = calibration.generate("multi_isoform", "planted", 5)
    from collections import Counter

    assert sorted(Counter(job["parents"]).values()) == list(range(2, 21))
    assert len(affected) == len(job["counts"][0])
    assert set(job["design"][0]) == {0.0, 1.0}


def test_ofdr_counts_incorrect_parent_or_any_incorrect_child_once():
    # True changed gene 0 has two true positive children and one false child;
    # gene 1 is a false screen without confirmation and gene 2 has a true change.
    job = {"parents": [0, 0, 0, 1, 1, 2, 2], "alpha": 0.05, "counts": [[1] * 7]}
    fit = {
        "gene_p": [0.01, 0.01, 0.01],
        "gene_q": [0.01, 0.01, 0.01],
        "tx_p": [0.01, 0.01, 0.01, 0.2, None, 0.01, 0.2],
        "tx_q": [0.01, 0.01, 0.01, 0.2, None, 0.01, 0.2],
    }
    got = calibration.score(fit, job, [True, True, False, False, False, True, True])
    assert got["ofdp"] == pytest.approx(2 / 3)
    assert got["power"] == 0.75 and got["type_i"] == pytest.approx(1 / 3)
    assert got["failed_tx"] == 1


def test_failed_study_and_small_pilot_cannot_qualify():
    cell = calibration.summarize([{"error": "package_missing"}], "null", 0.01)
    assert cell["completed"] == 0 and cell["estimates"] is None
    assert calibration.select({}, {}, calibration.protocol("pilot")) is None
    assert calibration.ws_bounds([0.0, 0.0, 0.0], 0.001) == (0.0, 1.0)


def test_missing_and_parity_block_selection_on_full_panel():
    frozen = calibration.protocol("release")
    cells = {
        method: {
            region: {
                t: {
                    "estimates": {
                        "ofdp": {"upper": 0.06},
                        "type_i": {"upper": 0.06},
                        "power": {"lower": 0.7, "mean": 0.8},
                    },
                    "completed": frozen["studies_per_regime"][t],
                    "unestimated_genes": 0,
                    "unestimated_tx": 0,
                }
                for t in calibration.TRUTHS
            }
            for region in calibration.REGIMES
        }
        for method in ENGINES
    }
    replay = {
        method: {"exact_match_same_arch": True, "cross_arch_calibrated_match": True}
        for method in ENGINES
    }
    assert calibration.select(cells, replay, frozen) is None  # ties abstain
    for other in ENGINES[1:]:
        cells[other]["equal_depth"]["null"]["unestimated_genes"] = 1
    assert calibration.select(cells, replay, frozen) == ENGINES[0]
    replay[ENGINES[0]]["cross_arch_calibrated_match"] = None
    assert calibration.select(cells, replay, frozen) is None


def test_adr16_fails_lost_calls_bh_mismatch_and_log_probability_drift():
    left = {
        "gene_p": [0.02, None],
        "gene_q": [0.04, None],
        "tx_p": [1e-10, 0.1, 0.2, 0.4],
        "tx_q": [0.04, 0.1, None, None],
    }
    job = {"parents": [0, 0, 1, 1], "alpha": 0.05, "counts": [[1] * 4]}
    assert calibration.compare_arch(left, left, job)
    for key, value in [("gene_q", 0.02), ("tx_p", 1e-8), ("tx_q", None)]:
        right = deepcopy(left)
        right[key][0] = value
        assert not calibration.compare_arch(left, right, job)


def test_checkpoint_verifier_detects_tampering_and_missing_chunks(tmp_path):
    path = tmp_path / "checkpoint.json"
    with pytest.raises(ValueError, match="missing_frozen_checkpoint"):
        calibration._checkpoint_fit(path, "A", [], None, None, None, True)
    calibration._checkpoint_fit(
        path, "A", [], lambda *_: [], None, lambda: {"x": 1}, False
    )
    assert calibration._checkpoint_fit(path, "A", [], None, None, None, True) == (
        [],
        {"x": 1},
    )
    payload = json.loads(path.read_bytes())
    payload["payload"]["fitted"] = [1]
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="checkpoint_binding_mismatch"):
        calibration._checkpoint_fit(path, "A", [], None, None, None, True)


def test_digest_pin_and_unknown_engine_refuse_before_spawn():
    with pytest.raises(ValueError, match="immutable_oci_image"):
        run_r_studies("DRIMSeq", [], "image:latest")
    with pytest.raises(ValueError, match="unknown_dtu_engine"):
        run_r_studies("other", [], None)


def test_r_fit_preserves_null_results_and_singletons(monkeypatch):
    import numpy as np
    import pandas as pd

    def worker(engine, jobs, image, *, mounted):
        assert mounted and jobs[0]["parents"] == [0, 0, 1, 1]
        return [
            {
                "gene_p": [0.01, None],
                "gene_q": [0.02, None],
                "tx_p": [0.01, 0.01, None, None],
                "tx_q": [0.02, 0.02, None, None],
            }
        ], {"engine": engine}

    monkeypatch.setattr("rna_kernels.bulk_dtu_mounted.run_r_studies", worker)
    rows, _ = r_gene_statistics(
        "DRIMSeq",
        "unused",
        True,
        np.ones((4, 5)),
        {"g": ["t1", "t2"], "s": ["t3"], "z": ["t4", "t5"]},
        pd.Index(["t1", "t2", "t3", "t4", "t5"]),
        np.column_stack([np.ones(4), [0, 0, 1, 1]]),
        0.05,
    )
    assert [x["status"] for x in rows] == [
        "screened",
        "single_isoform_gene",
        "unestimable",
    ]
    assert rows[-1]["screening_eligible"] and rows[-1]["gene_q"] is None


def test_lost_donor_support_pads_parent_and_rescales_existing_confirmations():
    from rna_kernels.bulk_dtu_mounted import _mask_unsupported

    raw = {
        "gene_p": [0.004, 0.002],
        "gene_q": [0.004, 0.004],
        "tx_p": [0.004, 0.004, 0.002, 0.002],
        "tx_q": [0.004, 0.004, 0.004, 0.004],
    }
    _mask_unsupported(raw, [0, 0, 1, 1], {1}, 0.05)
    assert raw["gene_q"] == [0.008, None]
    assert raw["tx_p"] == [0.004, 0.004, None, None]
    assert raw["tx_q"] == [0.008, 0.008, None, None]


@pytest.mark.parametrize(
    "key,idx,bad",
    [
        ("gene_p", 0, None),
        ("gene_q", 0, 0.01),
        ("gene_q", 0, 0.025),
        ("gene_p", 1, float("nan")),
        ("gene_q", 1, 1.01),
        ("tx_p", 2, -0.1),
        ("tx_p", 2, float("inf")),
        ("tx_q", 0, None),
        ("tx_q", 2, 0.04),
        ("tx_q", 0, 0.001),
        ("tx_q", 0, 0.03),
        ("tx_q", 1, 0.12),
        ("tx_p", 3, True),
    ],
)
def test_invalid_hierarchical_outputs_receive_no_score(key, idx, bad):
    job = {"parents": [0, 0, 1, 1], "alpha": 0.05, "counts": [[1] * 4]}
    raw = {
        "gene_p": [0.02, None],
        "gene_q": [0.04, None],
        "tx_p": [0.01, None, 0.02, 0.55],
        "tx_q": [0.04, None, None, None],
    }
    raw[key][idx] = bad
    out = calibration.score(raw, job, [True, True, False, False])
    assert out["error"].startswith("invalid_fitted_output:")
    assert out["calibration_status"] == "uncalibrated" and "power" not in out
    assert calibration.summarize([out], "planted", 0.01)["estimates"] is None


@pytest.mark.parametrize(
    "parents", [[1, 1, 2, 2], [0, 1, 0, 1], [0, 0, 0, 1], [0, 0, 1]]
)
def test_positional_family_must_match_frozen_transcript_and_parent_axes(parents):
    raw = {
        "gene_p": [0.02, None],
        "gene_q": [0.04, None],
        "tx_p": [0.01, 0.1, 0.02, 0.7],
        "tx_q": [0.04, 0.1, None, None],
    }
    job = {"parents": parents, "alpha": 0.05, "counts": [[1] * 4]}
    assert "error" in calibration.score(raw, job, [True, True, False, False])


@pytest.mark.parametrize("discordant", [False, True])
def test_gene_leverage_audits_depth_and_observed_leave_one_out_signs(
    tmp_path, discordant
):
    import hashlib

    import pandas as pd

    from devbench.core.bulk_dtu import BulkDTUSpec, fit_bulk_dtu

    base = ["u" + str(i) for i in range(8)]
    counts = pd.DataFrame(
        {
            "sample_id": base,
            "tx1": [48, 50, 52, 50, 44, 46, 45, 9000 if discordant else 4500],
        }
    )
    counts["tx2"] = [100] * 7 + [10000] - counts["tx1"]
    sample = pd.DataFrame(
        {
            "sample_id": base,
            "donor_id": base,
            "condition": ["control"] * 4 + ["treated"] * 4,
        }
    )
    mapping = pd.DataFrame({"transcript_id": ["tx1", "tx2"], "gene_id": ["g", "g"]})
    paths = []
    for label, frame in [
        ("counts", counts),
        ("metadata", sample),
        ("mapping", mapping),
    ]:
        path = tmp_path / (label + ".csv")
        frame.to_csv(path, index=False)
        paths.append(path)
    spec = BulkDTUSpec.model_validate(
        {
            **{
                p.stem + "_sha256": hashlib.sha256(p.read_bytes()).hexdigest()
                for p in paths
            },
            "contrast": {"numerator": "treated", "denominator": "control"},
        }
    )
    gene = fit_bulk_dtu(*paths, spec)["gene_statistics"][0]
    assert gene["gene_p"] is not None
    audit = gene["donor_leverage"]
    assert audit["deepest_donor"] == "u7"
    assert audit["deepest_fraction_of_gene_total"] == pytest.approx(10000 / 10700)
    assert audit["max_depth_to_min_positive_depth"] == 100
    assert audit["any_sign_reversal"] is discordant
    assert (
        audit["depth_scale"] == "raw_counts"
        and audit["usage_scale"] == "within_gene_feature_fraction"
    )
    if discordant:
        assert audit["largest_leave_one_donor_out_change"]["donor_id"] == "u7"
        assert audit["largest_leave_one_donor_out_change"][
            "absolute_change"
        ] == pytest.approx(0.1125)
        flip = audit["sign_reversal_example"]
        assert (
            flip["donor_id"] == "u7"
            and flip["full_usage_contrast"] * flip["leave_one_out_usage_contrast"] < 0
        )
    else:
        assert audit["sign_reversal_example"] is None
