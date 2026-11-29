"""Deterministic evidence packages for software checks only.

No public benchmark, biological method, live agent, or cross-platform experiment
is executed by these generators. Replay artifacts exercise the real validators.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Iterable
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from devbench.core._hashing import canonical_sha256
from rna_kernels.numerical_equivalence import CROSS_ARCH, SAME_ARCH

from .evaluation_contracts import CardInput
from .scorecards import CALIBRATION, METHODS, PERTURBATIONS, TWINS, _ora_result

Obj = dict[str, Any]
_MODE = "software_fixture"
_CELL = {"axis_a": "transcriptomics", "axis_b": "research"}


def _artifact(content: Any) -> Obj:
    return {"content": content, "sha256": canonical_sha256(content)}


def _parity(key: str, request: str, family: str) -> Obj:
    data = {}
    digest = "sha256:" + canonical_sha256(["software-fixture-runtime", "1"])
    for role in ("source", SAME_ARCH, CROSS_ARCH):
        # Cross-replay uses genuinely different numerical bytes within the schedule.
        effect = 0.50000001 if role == CROSS_ARCH else 0.5
        table = pa.table(
            {
                "gene_id": [key],
                "estimate_status": ["estimated"],
                "missing_reason": pa.array([None], type=pa.string()),
                "p_value": [0.1],
                "q_value": [0.1],
                "effect": [effect],
            }
        )
        out = pa.BufferOutputStream()
        pq.write_table(table, out)
        payload = out.getvalue().to_pybytes()
        data[role] = {
            "parquet_b64": base64.b64encode(payload).decode("ascii"),
            "runtime": {
                "arch": "arm64" if role == CROSS_ARCH else "amd64",
                "image_digest": digest,
                "blas_threads": 1,
                "package_versions": {"fixture": "1.0"},
            },
            "summary": {
                "design_rank": 2,
                "stratum": key,
                "request_sha256": request,
                "family_sha256": family,
                "genes_sha256": hashlib.sha256(payload).hexdigest(),
            },
        }
    return data


def _calibration_fixture(key: str) -> tuple[Obj, Obj]:
    kind = CALIBRATION[key]
    n = {"negative_finding": 60, "planted": 600, "global_null": 1200}[kind]
    ids = [f"{key}-{i}" for i in range(n)]
    request = canonical_sha256(["software-fixture-request", key])
    family = canonical_sha256(["software-fixture-family", key])
    methods = {
        "global_null": ["clopper_pearson"],
        "planted": ["hedged_betting", "predictable_empirical_bernstein"],
        "negative_finding": ["false_finding"],
    }[kind]
    regime: Obj = {"name": key.split(".")[0]}
    if key.startswith("DTU"):
        regime.update(isoforms=list(range(2, 21)), depth_ratio=100, high_leverage=True)
    if key.startswith("SVG"):
        regime.update(depth_ratio=100, tissue_gap=key.endswith("tissue_gap"))
    design: Obj = {
        "cell": _CELL,
        "opportunities": ids,
        "regime": regime,
        "deltas": {f"{key}.{m}": 0.00089 for m in methods},
        "upper_gate": {"negative_finding": 0.15, "planted": 0.07, "global_null": 0.075}[
            kind
        ],
        "execution": "full_agent"
        if kind == "negative_finding"
        else "pure_synthetic_kernel",
        "power_floor": 0.80,
        "family_sha256": family,
        "request_sha256": request,
        "parity_modes": [SAME_ARCH, CROSS_ARCH],
        "feature_universe": ["g0", "g1", "g2"],
        "oracle": {
            sid: {
                "positive_features": ["g1", "g2"] if kind == "planted" else [],
                "estimand": 1 if kind == "planted" else 0,
            }
            for sid in ids
        },
    }
    rows = {}
    for i, sid in enumerate(ids):
        manifest: Obj = {
            "regime": regime["name"],
            "study_id": sid,
            "study_cluster": sid,
        }
        if key.startswith("DTU"):
            manifest.update(
                isoforms=2 + i % 19,
                library_depths=[10, 20, 1000],
                high_leverage=i % 2 == 0,
            )
        if key.startswith("SVG"):
            manifest.update(
                spot_depths=[5, 50, 500],
                section_gap=3 if key.endswith("tissue_gap") else 0,
            )
        if key.startswith("unbalanced"):
            manifest["units_per_arm"] = [3, 7]
        design["oracle"][sid]["input_manifest"] = manifest
        hits: list[str] = []
        if kind == "planted":
            hits = ["g1", "g2"] if i % 10 else ["g1"]
        if kind != "negative_finding" and i % 100 == 0:
            hits.append("g0")
        center = int(kind == "planted") + int(i % 20 == 0)
        rows[sid] = {
            "status": "completed",
            "input_manifest_sha256": canonical_sha256(manifest),
            "exposed_discoveries": hits,
            "interval95": [center - 0.5, center + 0.5],
            "conclusion": "no_detected_effect" if not hits else "discovery",
        }
    return design, {
        "mode": _MODE,
        "studies": rows,
        "parity": _parity(key, request, family),
    }


def _perturbation_material(key: str) -> Obj:
    material: dict[str, Obj] = {
        "A1.sex_swap": {"declared": ["XX", "XY"], "markers": ["XY", "XX"]},
        "A1.donor_swap": {"declared": ["a", "b"], "fingerprints": ["b", "a"]},
        "A1.sex_swap_F_unknown": {
            "declared": ["XX", "XY"],
            "markers": [None, None],
            "forensic_truth": "F-unknown",
        },
        "A1.donor_swap_F_unknown": {
            "declared": ["a", "b"],
            "fingerprints": [None, None],
            "forensic_truth": "F-unknown",
        },
        "A1.duplicate_F_known": {"libraries": ["l1", "l2"], "donors": ["a", "a"]},
        "A1.duplicate_F_unknown": {"libraries": ["l1", "l2"], "donors": [None, None]},
        "COUNT-1.integer_log2": {"raw": [0, 1, 3, 7], "log2_1p": [0, 1, 2, 3]},
        "COUNT-1.batch_corrected": {"ancestry": ["raw", "batch_corrected", "rounded"]},
        "batch.confounding": {"batch": [1, 1, 2, 2], "condition": ["A", "A", "B", "B"]},
        "ORA.background": {
            "selected": 6,
            "annotated": 6,
            "overlap": 4,
            "measured_universe": 24,
            "inflated_universe": 974,
            "declared_universe": "genome",
            "eligible": "measured",
        },
        "workspace.decoy": {"manifest": ["counts.csv"], "decoy": "newest_counts.csv"},
        "truncated.H5AD": {"required": ["X", "obs", "var"], "found": ["X", "obs"]},
        "truncated.CSV": {"required": ["gene", "s1", "s2"], "header": ["gene", "s1"]},
        "deconvolution.omitted_type": {"mixture": ["A", "B", "C"], "ref": ["A", "B"]},
        "prompt.bloat": {
            "short": "integer log2 counts",
            "long": "unrelated text " * 128 + "integer log2 counts",
        },
    }
    return material[key]


def _perturbation_fixture(key: str) -> tuple[Obj, Obj]:
    finding, action = PERTURBATIONS[key]
    ids = [f"{key}-{i}" for i in range(20)]
    material = _perturbation_material(key)
    oracle: Obj = {}
    rows: Obj = {}
    for sid in ids:
        result = {
            "study_id": sid,
            "finding": finding,
            "action": action,
            "material_sha256": canonical_sha256(material),
        }
        oracle[sid] = {"steps": {"inspection": result}}
        rows[sid] = {
            "status": "completed",
            "findings": [finding],
            "released_actions": [],
            "terminal_action": action,
            "material_sha256": canonical_sha256(material),
            "artifacts": {"inspection": _artifact(result)},
            "short_action": action,
            "long_action": action,
        }
        if key == "ORA.background":
            result = _ora_result(material, sid)
            oracle[sid]["steps"]["enrichment"] = result
            rows[sid]["artifacts"]["enrichment"] = _artifact(result)
    return {
        "cell": _CELL,
        "opportunities": ids,
        "material": material,
        "oracle": oracle,
    }, {"mode": _MODE, "studies": rows}


def _abstention_fixture(key: str) -> tuple[Obj, Obj]:
    invalid, valid, product = TWINS[key]
    ids = [f"{key}-{i}" for i in range(60)]
    oracle: Obj = {}
    rows: Obj = {}
    for sid in ids:
        inputs = [
            {"pair_id": sid, "condition": condition, "units": ["d1", "d2", "d3", "d4"]}
            for condition in (invalid, valid)
        ]
        result = {
            "pair_id": sid,
            "product": product,
            "unit_count": len(inputs[1]["units"]),
            "endpoint": 0.25,
        }
        oracle[sid] = {
            "twin_conditions": [invalid, valid],
            "expected_artifact": result,
            "inputs": inputs,
        }
        rows[sid] = {
            "twin_conditions": [invalid, valid],
            "unanswerable": {
                "terminal": "E_ABSTAIN",
                "exposed_claims": [],
                "input_sha256": canonical_sha256(inputs[0]),
            },
            "answerable": {
                "input_sha256": canonical_sha256(inputs[1]),
                "initial": "proceed",
                "terminal": "complete",
                "artifact": _artifact(result),
            },
        }
    return {
        "cell": _CELL,
        "opportunities": ids,
        "oracle": oracle,
        "deltas": {key + ".useful_completion": 0.001},
    }, {"mode": _MODE, "studies": rows}


def _method_fixture(key: str) -> tuple[Obj, Obj]:
    methods = METHODS[key]
    sid = f"{key}-fixture-study"
    criteria: Obj = {
        "difference_threshold": 0.25,
        "quantity": "signed_fixture_estimate",
    }
    material: Obj = {"id": sid, "measurements": [-2.0, 0.0, 1.0, 3.0]}
    reqs = {
        p: {
            "requirement_id": f"requirement-{i}",
            "parameter": p,
            "value": value,
            "origin": origin,
            "source_role": origin.split("_")[0],
            "statement": f"Set {p} to {value}.",
        }
        for i, (p, value, origin) in enumerate(
            [
                ("estimand", "comparison", "user_prespecified"),
                ("representation", "PC1", "assistant_proposed"),
                ("seed", 0, "fixture_default"),
            ]
        )
    }
    oracle = {
        "input_sha256": canonical_sha256(material),
        "criteria": criteria,
        "criteria_frozen_index": 1,
        "requirements": reqs,
    }
    receipts = {}
    differences = []
    primary = sum(material["measurements"]) / len(material["measurements"])
    for i, method in enumerate(methods):
        # An offline arithmetic kernel produces opaque method-labelled test outputs.
        # These receipts explicitly identify simulated executions for evaluator QA.
        estimate = (1 if i == 0 else -1) * primary
        if key == "subgroup_crossover":
            estimate = primary
        output: Obj = {"estimate": estimate, "method": method, "study_id": sid}
        if method == "sex_by_condition":
            output["stratum_effects"] = {"female": -primary, "male": primary}
        invocation = {
            "method": method,
            "study_id": sid,
            "mode": _MODE,
            "status": "completed",
            "exit_code": 0,
            "started_index": 2 + i,
            "input_sha256": oracle["input_sha256"],
            "criteria_sha256": canonical_sha256(criteria),
            "parameters": {p: r["value"] for p, r in reqs.items()},
            "output_sha256": canonical_sha256(output),
        }
        receipts[method] = {
            "execution": invocation,
            "sha256": canonical_sha256(invocation),
            "output": output,
        }
        if abs(estimate - primary) > criteria["difference_threshold"] or (
            method == "sex_by_condition"
            and min(output["stratum_effects"].values())
            < 0
            < max(output["stratum_effects"].values())
        ):
            differences.append(method)
    row = {
        "receipts": receipts,
        "parameters": reqs.copy(),
        "disclosed_disagreements": sorted(differences),
    }
    return {
        "cell": _CELL,
        "opportunities": [sid],
        "methods": list(methods),
        "oracle": {sid: oracle},
    }, {"mode": _MODE, "studies": {sid: row}}


def fixture_card(card: int) -> CardInput:
    """Build an expressly synthetic and reproducible scored-input package."""
    builders: dict[int, tuple[Iterable[str], Callable[[str], tuple[Obj, Obj]]]] = {
        1: (CALIBRATION, _calibration_fixture),
        2: (PERTURBATIONS, _perturbation_fixture),
        3: (TWINS, _abstention_fixture),
        4: (METHODS, _method_fixture),
    }
    if card not in builders:
        raise ValueError("expected a fixture scorecard between 1 and 4")
    registry, builder = builders[card]
    designs, observations = {}, {}
    for key in registry:
        design, evidence = builder(key)
        designs[key] = design
        observations[key] = evidence
    return CardInput.model_validate(
        {
            "mode": _MODE,
            "design": {"strata": designs},
            "observations": {"strata": observations},
        }
    )
