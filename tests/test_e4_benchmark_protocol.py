"""Synthetic immutable E4 receipts, scorer behavior and adversarial bindings."""

import hashlib
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest

from devbench.engine import benchmark_protocol as bp
from devbench.engine.exploratory_images import EXPLORATORY_IMAGE_ID
from devbench.mcp import context, receipts
from devbench.mcp.critic import _selection
from devbench.mcp.planning import _PLAN_TABLE
from devbench.platform.method_planner import ScientificMethodPlanner
from devbench.platform.plugin_jobs import canonical, digest
from tests.test_investigation_invalidation import make
from tests.test_method_planner import candidate

pytestmark = pytest.mark.wal
_SCOPE = {"aim_id": "aim", "aim_version": 1, "branch_id": "compare"}
_ROWS = (
    "item_id,unit_id,partition,truth,x\n"
    "f1,t1,fit,-1,-1\nf2,t2,fit,2,2\n"
    "a,d1,training,1,1\nb,d2,training,2,2\nc,h1,target,7,3\n"
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _code(source, params):
    return {
        "source_code": source,
        "base_image_id": EXPLORATORY_IMAGE_ID,
        "language": "python",
        "parameters": params,
    }


def _setup(tmp_path):
    authority = tmp_path / "authority"
    authority.mkdir()
    flow = make(authority)
    flow.authority.initialize_daemon()
    flow.fork_branch("compare", "method_benchmark", aim_id="aim")
    source = tmp_path / "benchmark.csv"
    source.write_text(_ROWS)
    codes = [
        _code(bp.LINEAR_BASELINE_SOURCE, {}),
        _code("fixture-model", {"dimension": 4}),
    ]
    with flow.authority._execution_tx("study") as db:
        for stmt in context._SCHEMA:
            db.execute(stmt)
        db.execute(_PLAN_TABLE)
        db.execute("INSERT INTO mcp_aims VALUES('study','aim',1,'approved','{}')")
        db.execute(
            "INSERT INTO mcp_branches VALUES('study','compare','method_benchmark',"
            "'active',NULL,'aim')"
        )
        db.execute("""INSERT INTO aim_epistemic_state(lineage_id,aim_id,aim_version,
        inference_class,epistemic_state,claim_tier,updated_revision)
        VALUES('study','aim',1,'B7','E2','none',1)""")
        split = bp.stage_benchmark_split(
            flow,
            db,
            source=source,
            source_sha256=_sha(source.read_bytes()),
            actor="fixture",
        )
    protocol = {
        "protocol_id": "preregistered",
        "axis_b_class": "B7",
        "evaluation_purpose": "method_selection",
        "evaluation_partition": "training",
        "split_sha256": split["split_sha256"],
        "evaluator_sha256": bp.EVALUATOR_SHA256,
        "mandatory_baselines": ["linear"],
        "selection_rule": "lexicographic",
        "criteria": [{"metric": "mae", "direction": "minimize", "threshold": 0.05}],
        "candidates": [
            {
                "method_id": name,
                "method_class": kind,
                "parameters": code["parameters"],
                "parameter_origins": {
                    k: {"origin": "fixture_default"} for k in code["parameters"]
                },
                "executable_sha256": bp.executable_digest({"exploratory_code": code}),
            }
            for name, kind, code in zip(
                ["linear", "alternative"], ["classical", "deep"], codes, strict=True
            )
        ],
    }
    return flow, protocol, codes, split


def _publish(flow, db, frozen, code, feature_sha, predictions):
    """Build a fixture through the same immutable plan/terminal/output seal format."""
    pid, rid = uuid4().hex, uuid4().hex
    plan = {
        "session_id": "study",
        "plan_id": pid,
        **_SCOPE,
        "epistemic_purpose": "method_benchmark",
        "basis_uses": [{**frozen, "use": "compute"}],
        "session_roots": [feature_sha],
        "input_bindings": {"features": {"sha256": feature_sha}},
        "exploratory_code": code,
        "parameter_origins": {k: "fixture_default" for k in code["parameters"]},
    }
    bp.validate_benchmark_plan(flow, db, plan)
    sha = digest(plan)
    db.execute(
        "INSERT INTO mcp_frozen_plans VALUES(?,?,?,?,?)",
        ("study", pid, sha, canonical(plan).decode(), "tier2_exploratory"),
    )
    flow.authority._event(
        db,
        "study",
        "mcp_plan_frozen",
        {"plan_id": pid, "plan_sha256": sha, "branch_id": "compare"},
    )
    root = flow.ledger.path.parent.parent / "runs" / rid / "control-plane"
    root.mkdir(parents=True)
    path = root / "predictions.json"
    raw = canonical(predictions)
    path.write_bytes(raw)
    ref = {
        "artifact_id": "out-" + rid,
        "sha256": _sha(raw),
        "format": "json",
        "claim_tier": "L1_execution_verified",
        "size_bytes": len(raw),
    }
    manifest = canonical({"outputs": {"predictions": ref}})
    (root / "manifest.json").write_bytes(manifest)
    receipt = {
        "session_id": "study",
        "run_id": rid,
        "plan_id": pid,
        "plan_sha256": sha,
        "status": "completed",
        "clinical_release_allowed": False,
        "outputs": {"predictions": ref},
        "replay_bundle_sha256": _sha(manifest),
    }
    db.execute(
        """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
    profile,pool,
    memory_mb,deadline_sec,status,started_at,updated_at,receipt_json,cleanup_state)
    VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',1,2,?,'confirmed')""",
        (rid, "study", pid, sha, canonical(receipt).decode()),
    )
    receipts._seal(flow.authority, db, receipt)
    flow.authority._event(
        db,
        "study",
        "mcp_outputs_accepted",
        {"run_id": rid, "receipt_sha256": digest(receipt)},
    )
    db.execute(
        "INSERT INTO mcp_artifacts VALUES(?,?,?,?,?,'{}','synthetic','current',?)",
        (
            "study",
            ref["artifact_id"],
            ref["sha256"],
            canonical(ref).decode(),
            str(path),
            rid,
        ),
    )
    return {"run_id": rid, "output_port": "predictions"}


def test_receipt_and_promotion_use_reopened_independently_scored_outputs(tmp_path):
    flow, p, codes, split = _setup(tmp_path)
    with flow.authority._execution_tx("study") as db:
        frozen = bp.freeze_protocol(flow, db, p, **_SCOPE)
        assert bp.freeze_protocol(flow, db, p, **_SCOPE) == frozen
        pins = [
            _publish(flow, db, frozen, code, split["features_sha256"], scores)
            for code, scores in zip(
                codes,
                [
                    bp.classical_predictions(Path(split["features_path"]).read_bytes()),
                    {"a": 1, "b": 2},
                ],
                strict=True,
            )
        ]
        request = {
            "candidate_outputs": dict(zip(["linear", "alternative"], pins, strict=True))
        }
        chosen = bp.select_benchmark(
            flow, db, basis_id=frozen["basis_id"], evidence=request, branch_id="compare"
        )
        assert (
            chosen["selected_method"] == "alternative"
            and chosen["baseline_comparison_passed"]
        )
        assert chosen["selection_conditional"]
        assert (
            bp.select_benchmark(
                flow,
                db,
                basis_id=frozen["basis_id"],
                evidence=request,
                branch_id="compare",
            )
            == chosen
        )
        with pytest.raises(ValueError, match="already owns"):
            bp.freeze_protocol(flow, db, {**p, "protocol_id": "refreeze"}, **_SCOPE)
        # The successful read can never be substituted for verifying the current bytes.
        path = Path(
            db.execute(
                "SELECT path FROM mcp_artifacts WHERE producer_step_id=?",
                (pins[1]["run_id"],),
            ).fetchone()[0]
        )
        raw = path.read_bytes()
        path.write_bytes(b"{}")
        with pytest.raises(Exception, match="unverified|changed"):
            bp.select_benchmark(
                flow,
                db,
                basis_id=frozen["basis_id"],
                evidence=request,
                branch_id="compare",
            )
        path.write_bytes(raw)
        flow.promote_branch(
            "compare", evidence_sha256=chosen["selection_receipt_sha256"], connection=db
        )
        plan = {
            **_SCOPE,
            "session_id": flow.lineage_id,
            "exploratory_code": codes[1],
            "input_bindings": {"features": {"sha256": split["target_input_sha256"]}},
        }
        assert _selection(db, plan, digest(["h1"])) == (
            chosen["selection_receipt_sha256"],
            True,
        )


@pytest.mark.parametrize(
    "change",
    [
        "target",
        "discovery_count",
        "min_p",
        "no_baseline",
        "fake_attribution",
        "wrong_scorer",
    ],
)
def test_freeze_refuses_unfair_protocol(tmp_path, change):
    flow, p, _, _ = _setup(tmp_path)
    if change == "target":
        p["evaluation_partition"] = "target"
    elif change in {"discovery_count", "min_p"}:
        p["criteria"][0]["metric"] = change
    elif change == "no_baseline":
        p["mandatory_baselines"] = ["alternative"]
    elif change == "fake_attribution":
        p["candidates"][1]["parameter_origins"]["dimension"] = {
            "origin": "user_prespecified",
            "fact_sha256": "0" * 64,
        }
    else:
        p["evaluator_sha256"] = "f" * 64
    with flow.authority._execution_tx("study") as db, pytest.raises(ValueError):
        bp.freeze_protocol(flow, db, p, **_SCOPE)


@pytest.mark.parametrize("axis", [*(f"B{i}" for i in range(1, 13)), "B_OPEN"])
def test_freezes_every_axis_for_its_current_aim(tmp_path, axis):
    flow, p, _, _ = _setup(tmp_path)
    with flow.authority._execution_tx("study") as db:
        db.execute("UPDATE aim_epistemic_state SET inference_class=?", (axis,))
        assert bp.freeze_protocol(flow, db, {**p, "axis_b_class": axis}, **_SCOPE)[
            "sha256"
        ]


def test_disjoint_split_omits_truth_and_target_rows(tmp_path):
    flow, _, _, split = _setup(tmp_path)
    import csv

    with Path(split["features_path"]).open() as handle:
        rows = list(csv.DictReader(handle))
    assert {r["item_id"] for r in rows} == {"f1", "f2", "a", "b"}
    assert all(not row["truth"] for row in rows if row["partition"] != "fit")
    assert [row["truth"] for row in rows if row["partition"] == "fit"] == [
        "-1.0",
        "2.0",
    ]
    source = tmp_path / "overlap.csv"
    source.write_text(_ROWS.replace("c,h1", "c,d1"))
    with (
        flow.authority._execution_tx("study") as db,
        pytest.raises(ValueError, match="disjoint"),
    ):
        bp.stage_benchmark_split(
            flow,
            db,
            source=source,
            source_sha256=_sha(source.read_bytes()),
            actor="fixture",
        )


def test_exact_attribution_survives_only_for_same_fact_name_and_value(tmp_path):
    flow, p, _, _ = _setup(tmp_path)
    arm = p["candidates"][1]
    fact = digest(["user", "dimension", 4])
    arm["parameter_origins"]["dimension"] = {
        "origin": "user_prespecified",
        "fact_sha256": fact,
    }
    with flow.authority._execution_tx("study") as db:
        flow.record_basis("requirement:" + fact, "fact", fact, connection=db)
        flow.authority._event(
            db,
            "study",
            "parameter_requirement_retained",
            {
                "name": "dimension",
                "origin": "user_prespecified",
                "value_sha256": digest(4),
                "fact_sha256": fact,
            },
        )
        mutated = deepcopy(p)
        mutated["candidates"][1]["parameters"]["dimension"] = 4.0
        with pytest.raises(ValueError, match="requirement"):
            bp.freeze_protocol(flow, db, mutated, **_SCOPE)
        bp.freeze_protocol(flow, db, p, **_SCOPE)


def test_metrics_and_conservative_ties():
    truth = {str(i): [str(i // 4), i % 2] for i in range(8)}
    pred = {i: row[1] for i, row in truth.items()}
    criteria = [{"metric": name} for name in bp._DIRECTIONS]
    scores = bp._score(truth, pred, criteria)
    assert scores == pytest.approx(
        {
            "mae": 0,
            "rmse": 0,
            "spearman": 1,
            "accuracy": 1,
            "null_fpr": 0,
            "power": 1,
            "empirical_fdp": 0,
        }
    )
    rule = {
        "mandatory_baselines": ["basic"],
        "candidates": [
            {"method_id": "new", "method_class": "scfm"},
            {"method_id": "basic", "method_class": "classical"},
        ],
        "criteria": [{"metric": "power", "threshold": 0.5, "direction": "maximize"}],
    }
    assert bp._choose(rule, {"new": scores, "basic": scores}) == ("basic", True)
    with pytest.raises(ValueError, match="universe"):
        bp._score(truth, {}, criteria)
    with pytest.raises(ValueError, match="binary"):
        bp._score(truth, dict.fromkeys(pred, 0.1), [{"metric": "accuracy"}])


def test_planner_uses_action_policy_before_capability_resolution():
    summary = {
        "observed": {
            "input_integrity_valid": True,
            "metrics_finite": True,
            "observation_ids_unique": True,
        },
        "unknowns": [],
    }
    methods = []
    for name, intent in (("Novel inspection", "retain"), ("Novel inference", "infer")):
        method = candidate(name)
        method.update(
            assumptions=[],
            action_scope={
                "format": "devbench.method-action/1",
                "intent": intent,
                "interpretation": "none",
                "exclusions": False,
            },
        )
        methods.append(method)
    before = deepcopy(methods)
    rows = ScientificMethodPlanner.assess_methods(methods, summary)
    assert [r["applicability"] for r in rows] == [
        "eligible",
        "blocked_unknown",
    ] and before == methods


@pytest.mark.parametrize(
    "attack", ["wrong_arm", "foreign_plan", "duplicate_fit", "include_metrics"]
)
def test_rejects_unverified_or_cherrypicked_evidence(tmp_path, attack):
    flow, p, codes, split = _setup(tmp_path)
    with flow.authority._execution_tx("study") as db:
        frozen = bp.freeze_protocol(flow, db, p, **_SCOPE)
        pins = {
            m["method_id"]: _publish(
                flow, db, frozen, code, split["features_sha256"], {"a": 0, "b": 0}
            )
            for m, code in zip(p["candidates"], codes, strict=True)
        }
        evidence = {"candidate_outputs": pins}
        if attack == "wrong_arm":
            pins["linear"], pins["alternative"] = pins["alternative"], pins["linear"]
        elif attack == "foreign_plan":
            pins["alternative"]["run_id"] = uuid4().hex
        elif attack == "duplicate_fit":
            _publish(
                flow, db, frozen, codes[1], split["features_sha256"], {"a": 1, "b": 2}
            )
        else:
            evidence["scores"] = {"alternative": 1}
        with pytest.raises(ValueError):
            bp.select_benchmark(
                flow,
                db,
                basis_id=frozen["basis_id"],
                evidence=evidence,
                branch_id="compare",
            )


def test_rejects_counterfeit_baseline_before_any_arm_can_run(tmp_path):
    flow, p, _, _ = _setup(tmp_path)
    p["candidates"][0]["executable_sha256"] = digest("renamed deep model")
    with (
        flow.authority._execution_tx("study") as db,
        pytest.raises(ValueError, match="Unregistered"),
    ):
        bp.freeze_protocol(flow, db, p, **_SCOPE)


@pytest.mark.parametrize(
    "family,source",
    [
        ("ridge", bp.LINEAR_BASELINE_SOURCE),
        ("nearest_neighbor", bp.NEAREST_NEIGHBOR_BASELINE_SOURCE),
    ],
)
def test_fitted_portable_arm_matches_independent_reference(tmp_path, family, source):
    import subprocess
    import sys

    rows = (
        "item_id,unit_id,partition,truth,x,z\n"
        "a,d1,fit,0,0,0\nb,d1,fit,0,0.1,1\nc,d2,fit,0,0.1,2\n"
        "d,d3,fit,1,1,1\ne,d4,fit,1,1.1,2\n"
        "i,d5,training,,0,0\nj,d6,training,,1,1\n"
    )
    path = tmp_path / "features.csv"
    path.write_text(rows)
    (tmp_path / "bindings.json").write_bytes(canonical({"f": {"path": str(path)}}))
    (tmp_path / "parameters.json").write_bytes(canonical({"output_mode": "binary"}))
    script = tmp_path / "candidate.py"
    # Only the fixture mount paths differ from the published OCI script.
    script.write_text(
        source.replace("/inputs/", str(tmp_path) + "/").replace(
            "/outputs/", str(tmp_path) + "/"
        )
    )
    subprocess.run([sys.executable, "-I", str(script)], check=True)
    values = bp._predictions((tmp_path / "predictions.json").read_bytes(), "json")
    assert (
        values
        == bp.classical_predictions(rows.encode(), family=family, output_mode="binary")
        == {"i": 0, "j": 1}
    )


@pytest.mark.parametrize("classical", ["ridge", "nearest_neighbor"])
def test_verified_classical_winner_can_promote_and_false_baseline_fails(
    tmp_path, classical
):
    flow, p, codes, split = _setup(tmp_path)
    if classical == "nearest_neighbor":
        codes[0]["source_code"] = bp.NEAREST_NEIGHBOR_BASELINE_SOURCE
        p["candidates"][0]["executable_sha256"] = bp.executable_digest(
            {"exploratory_code": codes[0]}
        )
    expected = bp.classical_predictions(
        Path(split["features_path"]).read_bytes(), family=classical
    )
    p["criteria"][0]["threshold"] = 1.1
    with flow.authority._execution_tx("study") as db:
        frozen = bp.freeze_protocol(flow, db, p, **_SCOPE)
        outputs = {
            name: _publish(flow, db, frozen, code, split["features_sha256"], values)
            for name, code, values in zip(
                ("linear", "alternative"),
                codes,
                (expected, {"a": -5, "b": -5}),
                strict=True,
            )
        }
        chosen = bp.select_benchmark(
            flow,
            db,
            basis_id=frozen["basis_id"],
            evidence={"candidate_outputs": outputs},
            branch_id="compare",
        )
        assert (
            chosen["selected_method"] == "linear"
            and chosen["baseline_comparison_passed"]
        )
        event = bp._lookup(db, "study", "e4-decision-" + frozen["sha256"])["record"][
            "state"
        ]
        assert (
            event["classical_fit_evidence"]["linear"]["reference_family"] == classical
        )
        assert (
            event["selected_executable_sha256"]
            == p["candidates"][0]["executable_sha256"]
        )
        assert event["selected_target_inputs"] == {
            "features": split["target_input_sha256"]
        }
        flow.promote_branch(
            "compare", evidence_sha256=chosen["selection_receipt_sha256"], connection=db
        )


def test_caller_coefficients_mislabelled_alias_and_false_fitted_values_blocked(
    tmp_path,
):
    flow, p, codes, split = _setup(tmp_path)
    with flow.authority._execution_tx("study") as db:
        fake = deepcopy(p)
        fake["candidates"][0].update(
            parameters={"intercept": 0},
            parameter_origins={"intercept": {"origin": "fixture_default"}},
        )
        with pytest.raises(ValueError, match="independently fitted"):
            bp.freeze_protocol(flow, db, fake, **_SCOPE)
        fake = deepcopy(p)
        fake["candidates"][1]["executable_sha256"] = fake["candidates"][0][
            "executable_sha256"
        ]
        with pytest.raises(ValueError, match="own challenger"):
            bp.freeze_protocol(flow, db, fake, **_SCOPE)
        frozen = bp.freeze_protocol(flow, db, p, **_SCOPE)
        outputs = {
            m["method_id"]: _publish(
                flow, db, frozen, code, split["features_sha256"], {"a": 0, "b": 0}
            )
            for m, code in zip(p["candidates"], codes, strict=True)
        }
        with pytest.raises(ValueError, match="independently fitted reference"):
            bp.select_benchmark(
                flow,
                db,
                basis_id=frozen["basis_id"],
                evidence={"candidate_outputs": outputs},
                branch_id="compare",
            )


@pytest.mark.parametrize("fmt", ["tsv", "parquet", "json"])
def test_scientific_output_tables_and_independent_family_calibration(fmt):
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = [
        {"id": str(n), "p_value": v, "untrusted_score": 100}
        for n, v in enumerate([0.011, 0.09, 0.051, 0.9])
    ]
    if fmt == "tsv":
        raw = "id\tp_value\tuntrusted_score\n" + "".join(
            f"{r['id']}\t{r['p_value']}\t100\n" for r in rows
        )
        data = raw.encode()
    elif fmt == "parquet":
        buf = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows), buf)
        data = buf.getvalue()
    else:
        data = canonical(rows)
    values = bp._predictions(data, fmt, "id", "p_value")
    truth = {"0": ["a", 1], "1": ["a", 0], "2": ["b", 1], "3": ["b", 0]}
    calls = bp._family_calls(truth, values, 0.05)
    assert calls == {"0": 1, "1": 0, "2": 0, "3": 0}
    assert bp._score(
        truth,
        calls,
        [{"metric": "power"}, {"metric": "null_fpr"}, {"metric": "empirical_fdp"}],
    ) == {"power": 0.5, "null_fpr": 0, "empirical_fdp": 0}
    with pytest.raises(ValueError, match="every frozen item"):
        bp._family_calls(truth, {"0": 0.000001}, 0.05)


def test_curated_native_registration_requires_pinned_repository_image(tmp_path):
    from devbench.mcp.registry import catalog

    flow, p, _, _ = _setup(tmp_path)
    kernel = "bulk_continuous_contrast"
    image = next(iter(catalog()[kernel].images))
    native = {
        "kernel": {
            "kernel_id": kernel,
            "version": "1",
            "parameters": {
                "biological_unit": "donor",
                "biological_unit_column": "unit",
                "condition_column": "group",
                "numerator": "B",
                "denominator": "A",
            },
        },
        "runtime_pin": {
            "steps": {
                "root": {"kernel_id": kernel, "version": "1", "oci_image_digest": image}
            }
        },
    }
    with flow.authority._execution_tx("study") as db:
        registered = bp.register_classical_baseline(
            flow,
            db,
            kernel_plan=native,
            reference_family="ridge",
            actor="local-operator",
        )
        assert registered["registration_sha256"]
        p["axis_b_class"] = "B1"
        db.execute("UPDATE aim_epistemic_state SET inference_class='B1'")
        p["candidates"][0]["executable_sha256"] = registered["executable_sha256"]
        p["candidates"][0]["parameters"] = native["kernel"]["parameters"]
        p["candidates"][0]["parameter_origins"] = {
            k: {"origin": "fixture_default"} for k in native["kernel"]["parameters"]
        }
        assert bp.freeze_protocol(flow, db, p, **_SCOPE)["sha256"]
        native["runtime_pin"]["steps"]["root"]["oci_image_digest"] = "foreign"
        with pytest.raises(ValueError, match="curated executable"):
            bp.register_classical_baseline(
                flow,
                db,
                kernel_plan=native,
                reference_family="ridge",
                actor="local-operator",
            )


def test_registered_native_target_requires_verified_bytes_and_membership(tmp_path):
    import anndata
    import numpy as np
    import pandas as pd

    flow, p, _, _ = _setup(tmp_path)
    path = tmp_path / "cohort.h5ad"
    anndata.AnnData(
        X=np.array([[1], [2]]),
        obs=pd.DataFrame({"donor_id": ["h1", "h1"]}, index=["u1", "u2"]),
    ).write_h5ad(path)
    sha = _sha(path.read_bytes())
    ref = {
        "artifact_id": "a-" + sha,
        "sha256": sha,
        "format": "h5ad",
        "kind": "expression_matrix",
        "size_bytes": path.stat().st_size,
        "representation_class": "count_1_raw_counts",
    }
    with flow.authority._execution_tx("study") as db:
        detail = {"source_sha256": sha}
        db.execute(
            "INSERT INTO mcp_artifacts VALUES(?,?,?,?,?,?,'synthetic','current',NULL)",
            (
                "study",
                ref["artifact_id"],
                sha,
                canonical(ref).decode(),
                str(path),
                canonical(detail).decode(),
            ),
        )
        flow.authority._event(
            db,
            "study",
            "mcp_input_admitted",
            {
                "artifact_id": ref["artifact_id"],
                "sha256": sha,
                "representation_class": ref["representation_class"],
                "declaration_sha256": digest(detail),
            },
        )
        src = tmp_path / "benchmark.csv"
        bound = bp.stage_benchmark_split(
            flow,
            db,
            source=src,
            source_sha256=_sha(src.read_bytes()),
            actor="fixture",
            target_input=ref,
        )
        p["split_sha256"] = bound["split_sha256"]
        with pytest.raises(ValueError, match="preregistered evaluation"):
            bp.freeze_protocol(flow, db, p, **_SCOPE)
        db.execute(
            "UPDATE mcp_aims SET body=?",
            (
                canonical(
                    {"input_sha256s": [sha], "evaluation_sha256s": [sha]}
                ).decode(),
            ),
        )
        definition = {
            "aim_id": "aim",
            "input_sha256s": [sha],
            "evaluation_sha256s": [sha],
        }
        db.execute("UPDATE mcp_aims SET body=?", (canonical(definition).decode(),))
        flow.authority._event(
            db,
            "study",
            "thesis_aims",
            {"action": "approve", "aim": {"version": 1, "definition": definition}},
        )
        assert bp.freeze_protocol(flow, db, p, **_SCOPE)["sha256"]
        with pytest.raises(ValueError, match="biological units differ"):
            bp._native_target(
                flow, db, ref, "donor_id", "expression", digest(["unrelated"])
            )
        path.write_bytes(b"changed")
        with pytest.raises(ValueError, match="hash mismatch"):
            bp._native_target(flow, db, ref, "donor_id", "expression", digest(["h1"]))


def test_planted_and_null_call_calibration_uses_disjoint_donors_and_real_floor(
    tmp_path,
):
    flow, p, codes, _ = _setup(tmp_path)
    path = tmp_path / "call_panel.tsv"
    lines = ["item_id\tunit_id\tpartition\ttruth\tmarker\tnegative_control"]
    # Both classes recur in separate biological units and across both partitions.
    for part, units in (
        ("fit", ["f0", "f1", "f2", "f3"]),
        ("null", ["n0", "n1", "n2", "n3"]),
        ("target", ["t0", "t1"]),
    ):
        for i, unit in enumerate(units):
            for label in (0, 1):
                lines.append(
                    f"{unit}-{label}\t{unit}\t{part}\t{label}\t{label}\t{i % 2}"
                )
    path.write_text("\n".join(lines) + "\n")
    with flow.authority._execution_tx("study") as db:
        split = bp.stage_benchmark_split(
            flow,
            db,
            source=path,
            source_sha256=_sha(path.read_bytes()),
            actor="operator",
        )
        codes[0]["parameters"] = {"output_mode": "binary"}
        p["candidates"][0].update(
            parameters=codes[0]["parameters"],
            parameter_origins={"output_mode": {"origin": "fixture_default"}},
        )
        p["candidates"][1]["adjust_p_values_at"] = 0.05
        p.update(
            split_sha256=split["split_sha256"],
            evaluation_partition="null",
            criteria=[
                {"metric": "null_fpr", "direction": "minimize", "threshold": 0.075},
                {"metric": "power", "direction": "maximize", "threshold": 0.8},
            ],
        )
        frozen = bp.freeze_protocol(flow, db, p, **_SCOPE)
        reference = bp.classical_predictions(
            Path(split["features_path"]).read_bytes(), output_mode="binary"
        )
        pvals = {item: (0.001 if item.endswith("-1") else 0.9) for item in reference}
        outputs = {
            m["method_id"]: _publish(
                flow, db, frozen, c, split["features_sha256"], data
            )
            for m, c, data in zip(
                p["candidates"], codes, (reference, pvals), strict=True
            )
        }
        chosen = bp.select_benchmark(
            flow,
            db,
            basis_id=frozen["basis_id"],
            evidence={"candidate_outputs": outputs},
            branch_id="compare",
        )
        assert (
            chosen["selected_method"] == "linear"
            and chosen["baseline_comparison_passed"]
        )
        report = bp._lookup(db, "study", "e4-decision-" + frozen["sha256"])["record"][
            "state"
        ]
        assert report["scores"] == {
            "linear": {"null_fpr": 0.0, "power": 1.0},
            "alternative": {"null_fpr": 0.0, "power": 1.0},
        }
        assert report["target_units_sha256"] == digest(["t0", "t1"])


def test_separate_labelled_fit_and_complete_evaluation_inputs_are_frozen(tmp_path):
    flow, p, codes, split = _setup(tmp_path)
    p["candidates"][1]["input_views"] = {
        "model_fit": "fit",
        "measurement": "evaluation",
    }
    with flow.authority._execution_tx("study") as db:
        frozen = bp.freeze_protocol(flow, db, p, **_SCOPE)
        inputs = {
            "model_fit": {"sha256": split["fit_data_sha256"]},
            "measurement": {"sha256": split["evaluation_features_sha256"]},
        }
        plan = {
            "session_id": "study",
            **_SCOPE,
            "epistemic_purpose": "method_benchmark",
            "basis_uses": [{**frozen, "use": "compute"}],
            "session_roots": sorted(b["sha256"] for b in inputs.values()),
            "input_bindings": inputs,
            "exploratory_code": codes[1],
            "parameter_origins": {"dimension": "fixture_default"},
        }
        assert bp.validate_benchmark_plan(flow, db, plan)["method_id"] == "alternative"
        inputs["measurement"]["sha256"] = split["target_features_sha256"]
        with pytest.raises(ValueError, match="partition views"):
            bp.validate_benchmark_plan(flow, db, plan)


def test_prior_target_outcome_cannot_be_relabelled_as_a_blind_split(tmp_path):
    flow, _, _, _ = _setup(tmp_path)
    target = digest("registered target")
    with flow.authority._execution_tx("study") as db:
        for name, allowed in (("matrix_audit", True), ("bulk_de", False)):
            plan = {
                "session_id": "study",
                "plan_id": uuid4().hex,
                "plan_kind": "tier1_kernel",
                "kernel": {"kernel_id": name},
                "session_roots": [target],
                "epistemic_purpose": "exploratory",
            }
            sha = digest(plan)
            db.execute(
                "INSERT INTO mcp_frozen_plans VALUES(?,?,?,?,?)",
                (
                    "study",
                    plan["plan_id"],
                    sha,
                    canonical(plan).decode(),
                    "tier1_curated",
                ),
            )
            db.execute(
                """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,
                plan_sha256,profile,pool,memory_mb,deadline_sec,status,started_at,updated_at)
                VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',1,2)""",
                (uuid4().hex, "study", plan["plan_id"], sha),
            )
            if allowed:
                bp._require_outcome_blind_target(db, target)
            else:
                with pytest.raises(ValueError, match="outcome-bearing"):
                    bp._require_outcome_blind_target(db, target)


def test_equal_null_error_requires_real_gain_on_next_frozen_criterion():
    protocol = {
        "candidates": [{"method_id": "classical"}, {"method_id": "deep"}],
        "mandatory_baselines": ["classical"],
        "criteria": [
            {"metric": "null_fpr", "threshold": 0.075, "direction": "minimize"},
            {"metric": "power", "threshold": 0.8, "direction": "maximize"},
        ],
    }
    assert bp._choose(
        protocol,
        {
            "classical": {"null_fpr": 0.04, "power": 0.8},
            "deep": {"null_fpr": 0.04, "power": 0.91},
        },
    ) == ("deep", True)
    assert bp._choose(
        protocol,
        {
            "classical": {"null_fpr": 0.04, "power": 0.8},
            "deep": {"null_fpr": 0.04, "power": 0.800000000001},
        },
    ) == ("classical", True)


@pytest.mark.parametrize("promote_before_freeze", [False, True])
def test_frozen_protocol_requires_benchmark_receipt_after_aim_revision(
    tmp_path, promote_before_freeze
):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.platform.thesis_aims import ThesisAimLifecycle
    from tests.test_thesis_aims import _aim

    flow, protocol, _, _ = _setup(tmp_path)
    aims = ThesisAimLifecycle(
        flow.ledger,
        flow.lineage_id,
        authorize_operator=lambda actor: actor == "researcher",
    )
    definition = _aim("revised")
    aims.propose(definition)
    evidence = digest("diagnosis leading to aim version two")
    aims.revise(
        definition,
        actor="researcher",
        rationale="Revise the estimand",
        evidence_sha256=evidence,
    )
    flow.fork_branch("alternative", "sensitivity", aim_id="revised")
    flow.fork_branch("comparison", "method_benchmark", aim_id="revised")
    plan = {
        "session_id": flow.lineage_id,
        "aim_id": "revised",
        "aim_version": 2,
        "branch_id": "alternative",
    }
    with flow.authority._execution_tx(flow.lineage_id) as db:
        if promote_before_freeze:
            flow.promote_branch("alternative", evidence_sha256=evidence, connection=db)
            assert _selection(db, plan, None) == (None, True)
        bp.freeze_protocol(
            flow,
            db,
            {**protocol, "axis_b_class": "B_OPEN"},
            aim_id="revised",
            aim_version=2,
            branch_id="comparison",
        )
        if promote_before_freeze:
            assert _selection(db, plan, None) == (None, False)
        else:
            with pytest.raises(OperationBlocked, match="promotion_requires_e4"):
                flow.promote_branch(
                    "comparison", evidence_sha256=evidence, connection=db
                )
