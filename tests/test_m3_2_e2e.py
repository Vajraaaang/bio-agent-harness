"""Synthetic gate lifecycle through public MCP calls with a fixture fit runtime."""

from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devbench.engine import benchmark_protocol as bp
from devbench.mcp import critic, receipts, registry
from devbench.mcp.epistemic_guards import enter_confirmatory
from devbench.mcp.server import dispatch
from devbench.platform.adaptive_workflow import AdaptiveWorkflow
from devbench.platform.plugin_jobs import canonical, digest
from tests.test_donor_forensics import _cohort
from tests.test_mcp_13_tool_control_plane import NAMES, _ok, control
from tests.test_method_planner import candidate
from tests.test_research_daemon import _admission, _audit_plan
from tests.test_thesis_aims import _aim

__all__ = ["control"]
pytestmark = pytest.mark.wal


def _call(ctx, sid, action, **fields):
    return _ok(
        ctx,
        NAMES[9],
        {
            "session_id": sid,
            "action": action,
            "expected_revision": ctx.session(sid)["revision"],
            **fields,
        },
    )


def _freeze(ctx, args):
    res = _ok(ctx, NAMES[10], args)
    return ctx.jobs.plan(args["session_id"], res["plan_id"])


def _output(
    ctx,
    plan,
    doc,
    *,
    fitted=False,
    port="result",
    contradict_plot=False,
    split_files=None,
):
    """Test transport publishes actual files through the production acceptance path."""
    sid, pid, rid = plan["session_id"], plan["plan_id"], uuid4().hex
    folder = ctx.workspace / "runs" / rid / "control-plane"
    folder.mkdir(parents=True)
    fmt = "parquet" if fitted else "json"
    path = folder / ("result." + fmt)
    if fitted:
        pq.write_table(pa.Table.from_pylist(doc), path)
    else:
        path.write_bytes(canonical(doc))
    import hashlib

    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    ref = {
        "artifact_id": "fixture-output",
        "sha256": sha,
        "kind": "table",
        "format": fmt,
        "claim_tier": "L1_execution_verified",
        "size_bytes": path.stat().st_size,
        "representation_class": "derived_summary",
    }
    row = {
        "session_id": sid,
        "run_id": rid,
        "plan_id": pid,
        "plan_sha256": digest(plan),
        "status": "completed",
        "plan": plan,
    }
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',1,2,'confirmed')""",
            (rid, sid, pid, digest(plan)),
        )
        files = {port: (ref, path, {})}
        for name, source in (split_files or {}).items():
            matrix = folder / source.name
            matrix.write_bytes(source.read_bytes())
            files[name] = (
                {
                    **ref,
                    "kind": "expression_matrix",
                    "format": "h5ad",
                    "size_bytes": matrix.stat().st_size,
                    "sha256": hashlib.sha256(matrix.read_bytes()).hexdigest(),
                },
                matrix,
                {},
            )
        if contradict_plot:
            from PIL import Image, ImageDraw

            img = folder / "figure.png"
            canvas = Image.new("RGB", (200, 100), "white")
            side_values = [
                ["g1", 1.0 if contradict_plot is True else 0.002],
                ["g2", 0.8],
            ]
            if contradict_plot != "unverified":
                draw = ImageDraw.Draw(canvas)
                for i, (_, v) in enumerate(side_values):
                    draw.rectangle(
                        (40 + i * 80, 90 - v * 80, 80 + i * 80, 90), fill="blue"
                    )
            canvas.save(img)
            side = folder / "sidecar.json"
            side.write_bytes(
                canonical(
                    {
                        "columns": ["gene_id", "q_value"],
                        "rows": side_values,
                    }
                )
            )
            for item, kind, f in [
                ("image", "figure", img),
                ("sidecar", "plot_sidecar", side),
            ]:
                files[item] = (
                    {
                        **ref,
                        "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                        "size_bytes": f.stat().st_size,
                        "kind": kind,
                        "format": f.suffix[1:],
                    },
                    f,
                    {"sidecar_port": "sidecar"} if item == "image" else {},
                )
            if contradict_plot != "unverified":
                report = folder / "render-report.json"
                report.write_bytes(
                    canonical(
                        {
                            "plot": {
                                "status": "rendered",
                                "image_sha256": files["image"][0]["sha256"],
                                "data_sha256": files["sidecar"][0]["sha256"],
                                "source_table_sha256": sha,
                                "plot_state": {"render_verified": True},
                            }
                        }
                    )
                )
                files["render_report"] = (
                    {
                        **ref,
                        "kind": "table",
                        "format": "json",
                        "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
                        "size_bytes": report.stat().st_size,
                    },
                    report,
                    {},
                )
        out = receipts.publish(
            ctx,
            db,
            row,
            files,
            {"metrics": {}, "tables": [], "limitations": []},
            folder,
        )
        db.execute(
            "UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?",
            (canonical(out).decode(), rid),
        )
    return out, {
        "step_id": "plugin-" + pid,
        "receipt_sha256": digest(out),
        "artifact_sha256": sha,
    }


def _grant(ctx, plan):
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_plan_approvals
            (session_id,plan_id,plan_sha256,actor_id,surface,auth_method,
             granted_at_utc,rationale,offline_approval)
            VALUES(?,?,?,'operator','cli','local_operator','2026-11-27',
                   'Reviewed synthetic fixture',1)""",
            (plan["session_id"], plan["plan_id"], digest(plan)),
        )


def _kernel_pins(monkeypatch):
    original = registry.resolve_kernel

    def resolve(ctx, kernel_id, version, *, session_id=None):
        if kernel_id == "synthetic-calibrated-fit":
            return {
                "kernel_id": kernel_id,
                "version": "1",
                "promotion_scope": "repository",
                "capability_axes": ["B1", "B5", "B6", "B7", "B9"],
                "calibration_status": "calibrated_L2",
                "runtime_ready": True,
                "required_representations": [],
            }
        return original(ctx, kernel_id, version, session_id=session_id)

    monkeypatch.setattr(registry, "resolve_kernel", resolve)
    monkeypatch.setattr(registry, "select_image", lambda *a, **kw: "sha256:" + "b" * 64)


def _cohort_prefix(aid):
    return {"aim": "", "replicate": "external-"}.get(aid, aid + "-")


def _cohort_aim(ctx, axis="B7", external_sid=None, *, aim_id=None, large=False):
    aid = aim_id or ("replicate" if external_sid else "aim")
    prefix = _cohort_prefix(aid)
    path = ctx.input_root / (prefix + "cohort.h5ad")
    data = _cohort()
    data.obs["donor_id"] = [f"{prefix}d{i // 2}" for i in range(16)]
    data.obs["arm"] = ["A", "A", "B", "B"] * 4
    if external_sid:
        import numpy as np

        data.X[:, 3:] = np.random.default_rng(2609).negative_binomial(
            3, 0.11, (16, data.n_vars - 3)
        )
    data.obs["qc_retained"] = True
    data.var_names = [
        "g1" if k == "gene_0" else "g2" if k == "gene_1" else k for k in data.var_names
    ]
    data.var["ruvg_negative_control"] = data.var_names == "g2"
    if large:
        import numpy as np

        data.uns["synthetic_instrument_readings"] = np.zeros(16_010_000, dtype="uint8")
    data.write_h5ad(path)
    args = _admission(path)
    args["provenance_declaration"].update(biological_unit="donor_id", assay="bulk")
    if external_sid:
        args["input"]["investigation_role"] = "external_replication_cohort"
        args.update(
            session_id=external_sid,
            expected_revision=ctx.session(external_sid)["revision"],
        )
    reg = _ok(ctx, NAMES[2], args)
    ref = reg["artifact"]
    explain = [
        {
            "explanation_id": v,
            "explanation": "Sampling artifact",
            "discriminating_check": v,
        }
        for v in (
            "retention",
            "FP-NULL",
            *(["FP-LODO"] if axis in ("B1", "B6", "B9") else []),
        )
    ]
    aim = _aim(
        aid,
        estimand="Difference between arms",
        kind="confirmatory",
        input_sha256s=[ref["sha256"]],
        evaluation_sha256s=[ref["sha256"]],
        competing_explanations=explain,
        multiplicity={
            "family_id": prefix + "family",
            "aim_ids": [aid],
            "hypotheses_sha256": digest(["g1", "g2"]),
            "fdr": 0.05,
        },
        research_spec={
            "inference_class": axis,
            "target_estimand": "Difference between arms",
            "biological_unit": "donor_id",
            "unit_independence_status": "observed",
            "required_measurements": ["counts"],
            "epistemic_designation": "confirmatory",
            "falsification_criteria": ["Check controls"],
            "requirement_sources": [],
        },
    )
    return reg, aim


def _study(ctx, axis="B7", external_sid=None, *, assess_retention=True, approved=None):
    reg, aim = approved or _cohort_aim(ctx, axis, external_sid)
    sid = reg["session_id"]
    aid = aim.aim_id
    prefix = _cohort_prefix(aid)
    ref = reg["artifact"]
    if approved is None:
        _call(ctx, sid, "propose_aim", definition=aim.model_dump(mode="json"))
        _call(ctx, sid, "approve_aim", aim_id=aid)
    args = {**_audit_plan(reg), "aim_id": aid}
    _freeze(ctx, args)
    exp = _freeze(ctx, {**args, "epistemic_purpose": "exploratory"})
    _output(ctx, exp, {"features": ["g1", "g2"]})
    design = {
        "metadata_artifact_id": ref["artifact_id"],
        "formula": "~arm",
        "biological_unit": "donor_id",
        "contrast": {"factor": "arm", "numerator": "B", "denominator": "A"},
    }
    _call(
        ctx,
        sid,
        "fork_branch",
        parent_branch_id="primary",
        branch_id=prefix + "checks",
        branch_kind="sensitivity",
        aim_id=aid,
    )
    diag = {
        **args,
        "epistemic_purpose": "sensitivity_probe",
        "branch_id": prefix + "checks",
        "review_design": design,
        "review_assay": "bulk",
    }
    pre = _freeze(
        ctx,
        {
            **diag,
            "probe_id": "FP-COMP",
            "probe_policy": {"retention_column": "qc_retained"},
        },
    )
    retention = [
        {"unit_id": f"{prefix}d{i}", "arm": "AB"[i % 2], "retained": 8, "total": 10}
        for i in range(8)
    ]
    _, evidence = _output(ctx, pre, {"retention": retention})
    if assess_retention:
        _call(
            ctx,
            sid,
            "assess_explanation",
            aim_id=aid,
            assessment={
                "probe_id": "FP-COMP",
                "explanation_id": "retention",
                "evidence": evidence,
            },
        )
    return reg, args, diag, pre


def _comparison(ctx, reg, args, axis="B7"):
    sid = reg["session_id"]
    aid = args["aim_id"]
    branch = "compare-" + aid
    flow = AdaptiveWorkflow(ctx.authority.ledger, sid)
    _call(
        ctx,
        sid,
        "fork_branch",
        parent_branch_id="primary",
        branch_id=branch,
        branch_kind="method_benchmark",
        aim_id=aid,
    )
    source = ctx.workspace / "fixture-truth.csv"
    prefix = _cohort_prefix(aid)
    source.write_text(
        "item_id,unit_id,partition,truth,x\n"
        "f1,fit1,fit,1,-1\nf2,fit2,fit,1,1\na,tr1,training,4,2\nb,tr2,training,9,3\n"
        + "".join(f"target{i},{prefix}d{i},target,0,{i}\n" for i in range(8))
    )
    import hashlib

    with ctx.authority.daemon_transaction() as db:
        split = bp.stage_benchmark_split(
            flow,
            db,
            source=source,
            source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            actor="operator",
            target_input=reg["artifact"],
            target_unit_column="donor_id",
            target_port="expression",
        )
    features = ctx.input_root / "features.csv"
    features.write_bytes(Path(split["features_path"]).read_bytes())
    feature_args = _admission(features)
    feature_args["input"]["file_kind"] = "metadata"
    feature_args["representation_class"] = "metadata_only"
    ref = _ok(
        ctx,
        NAMES[2],
        {
            **feature_args,
            "session_id": sid,
            "expected_revision": ctx.session(sid)["revision"],
        },
    )["artifact"]

    def code(s, params):
        return {
            "source_code": s,
            "parameters": params,
            "language": "python",
            "base_image_id": bp.EXPLORATORY_IMAGE_ID,
            "expected_outputs": [
                {
                    "path": "predictions.json",
                    "port": "predictions",
                    "kind": "table",
                    "format": "json",
                    "representation_class": "derived_summary",
                }
            ],
        }

    from devbench.mcp.planning import _settings

    params = {
        "biological_unit_column": "donor_id",
        "condition_column": "arm",
        "numerator": "B",
        "denominator": "A",
    }
    kernel = {
        "kernel_id": "synthetic-calibrated-fit",
        "version": "1",
        "parameters": params,
    }
    solver = {**args, "epistemic_purpose": "method_benchmark", "kernel": kernel}
    fitted_pin, _ = _settings(ctx, solver)
    arms = [
        (
            "ridge",
            "classical",
            {
                "plan_kind": "tier2_exploratory_code",
                "exploratory_code": code(bp.LINEAR_BASELINE_SOURCE, {}),
            },
        ),
        ("synthetic-fit", "complex", {"plan_kind": "tier1_kernel", "kernel": kernel}),
        (
            "synthetic-scfm",
            "scfm",
            {
                "plan_kind": "tier2_exploratory_code",
                "exploratory_code": code("print('fixture')", {}),
            },
        ),
    ]
    roster = []
    for name, cl, arm in arms:
        parameters = (arm.get("kernel") or arm["exploratory_code"])["parameters"]
        roster.append(
            {
                "method_id": name,
                "method_class": cl,
                "executable_sha256": bp.executable_digest(
                    {**arm, "runtime_pin": fitted_pin}
                ),
                "parameters": parameters,
                "parameter_origins": {
                    k: {"origin": "fixture_default"} for k in parameters
                },
            }
        )
    protocol = {
        "protocol_id": "bench-" + aid,
        "axis_b_class": axis,
        "evaluation_purpose": "method_selection",
        "evaluation_partition": "training",
        "split_sha256": split["split_sha256"],
        "evaluator_sha256": bp.EVALUATOR_SHA256,
        "candidates": roster,
        "mandatory_baselines": ["ridge"],
        "criteria": [{"metric": "mae", "threshold": 2.0, "direction": "minimize"}],
        "selection_rule": "lexicographic",
    }
    plans = []
    for (_, _, arm), entry in zip(arms, roster, strict=True):
        req = {
            **args,
            "branch_id": branch,
            "epistemic_purpose": "method_benchmark",
            **arm,
            "parameter_origins": {k: "fixture_default" for k in entry["parameters"]},
            "input_bindings": {
                "features": {k: ref[k] for k in ("artifact_id", "sha256")}
            },
            "benchmark_protocol": protocol,
        }
        if arm["plan_kind"] == "tier2_exploratory_code":
            del req["kernel"]
        plans.append(_freeze(ctx, req))
    outputs = {}
    measured = [
        bp.classical_predictions(
            Path(split["features_path"]).read_bytes(),
            family="ridge",
            output_mode="continuous",
        ),
        {"a": 4.0, "b": 9.0},
        {"a": 0.0, "b": 0.0},
    ]
    for (name, _, _), plan, values in zip(arms, plans, measured, strict=True):
        receipt, _ = _output(ctx, plan, values, port="predictions")
        outputs[name] = {"run_id": receipt["run_id"], "output_port": "predictions"}
    decision = _call(
        ctx,
        sid,
        "fork_branch",
        parent_branch_id=branch,
        branch_id=branch,
        branch_kind="primary",
        aim_id=aid,
        benchmark_basis_id=plans[0]["benchmark_basis"]["basis_id"],
        candidate_outputs=outputs,
    )
    assert (
        decision["selected_method"] == "synthetic-fit"
        and decision["selection_conditional"]
    )
    assert decision["baseline_comparison_passed"]
    assert dispatch(
        ctx,
        NAMES[10],
        {
            **req,
            "benchmark_protocol": {
                **protocol,
                "criteria": [
                    {"metric": "rmse", "threshold": 2.0, "direction": "minimize"}
                ],
            },
        },
    ).isError

    return branch, kernel


def _primary(
    control,
    monkeypatch,
    axis="B7",
    marker="not_cluster_markers",
    external_sid=None,
    *,
    approved=None,
    joint_specification=None,
    fixed_kernel=None,
):
    from devbench.analysis.falsification_probes import applicable_probes

    _kernel_pins(monkeypatch)
    reg, args, diag, pre = _study(control, axis, external_sid, approved=approved)
    sid = reg["session_id"]
    branch, selected = (
        _comparison(control, reg, args, axis) if fixed_kernel is None
        else ("primary", fixed_kernel)
    )
    primary = _freeze(
        control,
        {
            **args,
            **(
                {"joint_specification": joint_specification}
                if joint_specification
                else {}
            ),
            "epistemic_purpose": "confirmatory",
            "kernel": selected,
            "branch_id": branch,
            "review_design": diag["review_design"],
            "review_assay": "bulk",
            "marker_policy": marker,
            **({"depends_on": [{"plan_id": pre["plan_id"], "plan_sha256": digest(pre)}]}
               if fixed_kernel is not None else {}),
            "probe_policy": {
                k: {
                    "executable_sha256": bp.executable_digest(pre),
                    **(
                        {"control_column": "ruvg_negative_control"}
                        if k == "FP-NULL"
                        else {}
                    ),
                }
                for k in applicable_probes(
                    phase="post_fit", axis_b_class=axis, assay="bulk"
                )
            },
        },
    )
    _grant(control, primary)
    reviewed = _call(
        control,
        sid,
        "request_critic_review",
        aim_id=args["aim_id"],
        plan_id=primary["plan_id"],
        gate=1,
    )
    return sid, diag, primary, reviewed


def _fit(control, sid, primary, *, contradict_plot=False):
    with control.authority.daemon_transaction() as db:
        enter_confirmatory(control.authority, db, primary, digest(primary))
    rows = [
        {"gene_id": "g1", "p_value": 0.001, "q_value": 0.002, "log2fc": 1.0},
        {"gene_id": "g2", "p_value": 0.8, "q_value": 0.8, "log2fc": 0.1},
    ]
    if "FP-LODO" in primary["probe_policy"]:
        for row in rows:
            row["donor_refits"] = [
                {
                    "omitted_unit": f"d{i}",
                    "p_value": row["p_value"],
                    "q_value": row["q_value"],
                    "log2fc": -row["log2fc"] if i == 0 else row["log2fc"],
                }
                for i in range(8)
            ]
    fit, evidence = _output(
        control, primary, rows, fitted=True, contradict_plot=contradict_plot
    )
    return fit, {
        "status": "supported",
        "rationale": "Arms differed in this synthetic cohort.",
        "uncertainty": "Synthetic units only.",
        "evidence": [evidence],
    }


def _assess_null(control, sid, diag, primary):
    probe = _freeze(
        control,
        {
            **diag,
            "probe_id": "FP-NULL",
            "depends_on": [
                {"plan_id": primary["plan_id"], "plan_sha256": digest(primary)}
            ],
        },
    )
    _, ref = _output(
        control,
        probe,
        {"null_source": "non_targeting_control", "null_p_values": [0.8] * 30},
    )
    _call(
        control,
        sid,
        "assess_explanation",
        aim_id=primary["aim_id"],
        assessment={
            "probe_id": "FP-NULL",
            "explanation_id": "FP-NULL",
            "evidence": ref,
        },
    )


@pytest.mark.parametrize(
    "origin",
    [
        "deterministic_verifier",
        "ai_critic_review",
        "human_expert_panel",
        "panel_with_replication",
    ],
)
def test_full_mcp_gates_and_receipts(control, monkeypatch, origin):
    _adjudicated_study(control, monkeypatch, origin)


def _adjudicated_study(control, monkeypatch, origin, after_close=None):
    sid, diag, primary, reviewed = _primary(control, monkeypatch)
    assert reviewed["status"] == "passed", reviewed
    fit, outcome = _fit(control, sid, primary)
    _assess_null(control, sid, diag, primary)
    corroboration = None
    if origin == "panel_with_replication":
        _, external_diag, peer, passed = _primary(
            control, monkeypatch, external_sid=sid
        )
        assert passed["status"] == "passed"
        external_receipt, external_outcome = _fit(control, sid, peer)
        _assess_null(control, sid, external_diag, peer)
        _call(
            control,
            sid,
            "request_critic_review",
            aim_id="replicate",
            gate=2,
            outcome=external_outcome,
        )
        _call(
            control, sid, "record_outcome", aim_id="replicate", outcome=external_outcome
        )
        corroboration = external_receipt["run_id"]
        origin = "human_expert_panel"
    if origin == "ai_critic_review":
        import json
        from types import SimpleNamespace

        from devbench.analysis import independent_critic as ic

        control.offline_only = False
        control.config.update(
            critic_endpoint="https://fixture.invalid/review",
            critic_model_execution_authorized=True,
        )
        original = ic.subprocess.run

        def transport(cmd, *args, **kwargs):
            if "-I" not in cmd or ic._ENDPOINT_PROGRAM not in cmd:
                return original(cmd, *args, **kwargs)
            assert json.loads(kwargs["input"])["role"] == "challenger"
            return SimpleNamespace(
                stdout=canonical(
                    {
                        "ratings": dict.fromkeys(ic.DIMENSIONS, "supports"),
                        "rationale": "Evidence checked",
                        "veto_codes": [],
                    }
                )
            )

        monkeypatch.setattr(ic.subprocess, "run", transport)
    request = {"aim_id": "aim", "gate": 2, "outcome": outcome, "critic_origin": origin}
    if corroboration:
        request["corroboration_run_id"] = corroboration
    if origin == "human_expert_panel":
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from devbench.analysis import independent_critic as ic
        from tests.test_adr29_independent_critic import signed_envelope

        keys = {n: Ed25519PrivateKey.generate() for n in ("reviewerA", "reviewerB")}
        pub = {n: k.public_key().public_bytes_raw().hex() for n, k in keys.items()}
        root = control.workspace / ".critic-panels"
        control.config.update(
            critic_panel_public_keys=pub, critic_panel_registry=str(root)
        )
        pending = _call(control, sid, "request_critic_review", **request)
        assert pending["status"] == "needs_evidence"
        folder = root / digest(sid)
        subject = next(folder.glob("*/subject.json")).parent.name
        for n, k in keys.items():
            ic.submit_signed_assessment(folder, pub, signed_envelope(k, n, subject))
    result = _call(control, sid, "request_critic_review", **request)
    assert result["status"] == "passed", result
    _call(control, sid, "record_outcome", aim_id="aim", outcome=outcome)
    released = _ok(control, NAMES[8], {"session_id": sid, "run_id": fit["run_id"]})
    assert released["claim_tier"] == (
        "L3_scientifically_supported"
        if corroboration
        else "L2_statistically_calibrated"
    ) and released["ai_critic_verified"] is (origin != "human_expert_panel")
    assert released["clinical_release_allowed"] is False
    assert (
        released["selection_conditional"]
        and len(released["selection_receipt_sha256"]) == 64
    )
    if after_close:
        after_close(control, sid, released)
    if corroboration:
        from devbench.engine.epistemic_graph import propagate_invalidation

        with control.authority.daemon_transaction() as db:
            propagate_invalidation(
                db, sid, [("aim", "replicate", "claim")], "diagnostic_revisit"
            )
        projected = _ok(control, NAMES[8], {"session_id": sid, "run_id": fit["run_id"]})
        assert (
            projected["claim_tier"] == "L1_execution_verified"
            and not projected["ai_critic_verified"]
        )


def test_gate1_blocks_unsplit_and_persists_hold(control, monkeypatch):
    sid, _, plan, r = _primary(control, monkeypatch, marker="unsplit")
    assert "VETO_DOUBLE_DIPPING" in r["critic_audit"]["findings"]
    assert _ok(control, NAMES[5], {"session_id": sid})["pending_holds"]
    with (
        control.authority.daemon_transaction() as db,
        pytest.raises(Exception, match="outcome_blind_critic_required"),
    ):
        enter_confirmatory(control.authority, db, plan, digest(plan))


def test_fixed_primary_fit_after_prefit_sensitivity_and_two_review_gates(
    control, monkeypatch
):
    from devbench.engine.workflow_operations import OperationBlocked

    fixed = {
        "kernel_id": "synthetic-calibrated-fit",
        "version": "1",
        "parameters": {
            "biological_unit_column": "donor_id",
            "condition_column": "arm",
            "numerator": "B",
            "denominator": "A",
        },
    }
    sid, diagnostic, primary, review = _primary(
        control, monkeypatch, fixed_kernel=fixed
    )
    assert review["status"] == "passed"
    _, outcome = _fit(control, sid, primary)
    # After the accepted fit, E3 evaluates falsification; it cannot refit on the
    # observed results using the same approval and still claim outcome blindness.
    with (
        control.authority.daemon_transaction() as db,
        pytest.raises(OperationBlocked),
    ):
        enter_confirmatory(control.authority, db, primary, digest(primary))
    _assess_null(control, sid, diagnostic, primary)
    released = _call(
        control, sid, "request_critic_review", aim_id="aim", gate=2, outcome=outcome
    )
    assert released["status"] == "passed"
    _call(control, sid, "record_outcome", aim_id="aim", outcome=outcome)
    transitions = control.authority.daemon_read(
        lambda db: [
            row[0]
            for row in db.execute(
                """SELECT json_extract(payload,'$.state.to') FROM scientific_records
            WHERE lineage_id=?
            AND json_extract(payload,'$.event')='epistemic_transition'
            AND json_extract(payload,'$.state.aim_id')='aim' ORDER BY revision""",
                (sid,),
            )
        ]
    )
    assert transitions[-6:] == ["E1", "E2", "E3", "E5", "E3", "E6"]


@pytest.mark.parametrize("axis", ["B5", "B6", "B9"])
def test_gate2_causal_language_and_missing_lodo(control, monkeypatch, axis):
    sid, _, p, reviewed = _primary(control, monkeypatch, axis)
    assert reviewed["status"] == "passed"
    _, outcome = _fit(control, sid, p)
    outcome["rationale"] = "This gene directly drives the response."
    r = _call(
        control, sid, "request_critic_review", aim_id="aim", gate=2, outcome=outcome
    )
    assert "VETO_CAUSAL_OVERREACH" in r["critic_audit"]["findings"]
    if axis in {"B6", "B9"}:
        assert "VETO_UNASSESSED_LODO" in r["critic_audit"]["findings"]
    assert r["status"] == "vetoed"


def test_critic_invalidation_and_literature(control, monkeypatch):
    from devbench.engine.epistemic_graph import propagate_invalidation
    from devbench.mcp.literature import _SNAPSHOT_TABLE

    sid, _, p, _ = _primary(control, monkeypatch)
    fit, outcome = _fit(control, sid, p)
    doc = {
        "evidence_binding": {"run_id": fit["run_id"], "receipt_sha256": digest(fit)},
        "records": [{"retraction_status": "retracted"}],
    }
    with control.authority.daemon_transaction() as db:
        db.execute(_SNAPSHOT_TABLE)
        db.execute(
            "INSERT INTO mcp_literature_snapshots VALUES (?,?,?)",
            (sid, digest(doc), canonical(doc).decode()),
        )
    review = _call(
        control, sid, "request_critic_review", aim_id="aim", gate=2, outcome=outcome
    )
    assert "VETO_LITERATURE_RETRACTED" in review["critic_audit"]["findings"]
    with control.authority.daemon_transaction() as db:
        propagate_invalidation(
            db,
            sid,
            [("artifact", p["input_bindings"]["expression"]["artifact_id"], "compute")],
            "diagnostic_revisit",
        )
        assert {
            r[0]
            for r in db.execute(
                "SELECT status FROM critic_reviews WHERE lineage_id=?", (sid,)
            )
        } == {"stale_evidence"}
        assert {
            r[0]
            for r in db.execute(
                "SELECT status FROM falsification_probes WHERE lineage_id=?", (sid,)
            )
        } == {"stale_evidence"}


def test_planner_wired_before_runtime_inventory(control):
    method = candidate("Reference-free flagging")
    method.update(
        assumptions=[],
        action_scope={
            "format": "devbench.method-action/1",
            "intent": "diagnostic_flagging",
            "interpretation": "numerical_atypicality",
            "exclusions": False,
        },
    )
    for name, fields in [
        (NAMES[4], {}),
        (
            NAMES[3],
            {"question_text": "Inspect QC", "assay": "bulk", "entry_point": "open"},
        ),
    ]:
        r = _ok(control, name, {**fields, "scientific_candidates": [method]})
        assert r["method_assessments"][0]["name"] == method["name"]
        assert all(
            "biological_units_independent" not in b
            for b in r["method_assessments"][0]["blockers"]
        )


@pytest.mark.parametrize(
    "mode,blocked", [(True, True), ("unverified", True), ("verified", False)]
)
def test_plot_contradiction_is_vetoed_at_mcp(control, monkeypatch, mode, blocked):
    sid, _, p, _ = _primary(control, monkeypatch)
    _, outcome = _fit(control, sid, p, contradict_plot=mode)
    r = _call(
        control, sid, "request_critic_review", aim_id="aim", gate=2, outcome=outcome
    )
    assert ("VETO_PLOT_SIDECAR_MISMATCH" in r["critic_audit"]["findings"]) is blocked


def test_donor_hold_prevents_release(control, monkeypatch):
    sid, diag, p, _ = _primary(control, monkeypatch, axis="B1")
    _, outcome = _fit(control, sid, p)
    probe = _freeze(
        control,
        {
            **diag,
            "probe_id": "FP-LODO",
            "depends_on": [{"plan_id": p["plan_id"], "plan_sha256": digest(p)}],
        },
    )
    units = [f"d{i}" for i in range(8)]
    refits = [
        {
            "omitted_unit": d,
            "unit_ids": [u for u in units if u != d],
            "rows": [
                {
                    "feature_id": "g1",
                    "log2fc": -1.0 if d == "d0" else 1.0,
                    "q_value": 0.002,
                },
                {"feature_id": "g2", "log2fc": 0.1, "q_value": 0.8},
            ],
        }
        for d in units
    ]
    _, ref = _output(control, probe, {"refits": refits})
    _call(
        control,
        sid,
        "assess_explanation",
        aim_id="aim",
        assessment={
            "probe_id": "FP-LODO",
            "explanation_id": "FP-LODO",
            "evidence": ref,
        },
    )
    r = _call(
        control, sid, "request_critic_review", aim_id="aim", gate=2, outcome=outcome
    )
    assert "VETO_SINGLE_DONOR_DRIVEN" in r["critic_audit"]["findings"]


@pytest.mark.parametrize(
    "privacy,offline",
    [
        ("private", False),
        ("clinical", False),
        ("unclassified", False),
        ("synthetic", True),
    ],
)
def test_no_challenger_on_restricted_mcp(control, monkeypatch, privacy, offline):
    control.offline_only = offline
    monkeypatch.setattr(
        critic, "host_challenger", lambda *a, **k: pytest.fail("challenger was invoked")
    )
    path = control.input_root / "counts.csv"
    path.write_text("gene,s1,s2\na,1,2\n")
    reg = _ok(control, NAMES[2], _admission(path, privacy))
    r = dispatch(
        control,
        NAMES[9],
        {
            "session_id": reg["session_id"],
            "expected_revision": reg["revision"],
            "action": "request_critic_review",
            "aim_id": "aim",
            "critic_origin": "ai_critic_review",
            "gate": 1,
        },
    )
    assert r.isError and r.structuredContent["category"] in {
        "runtime_prerequisite_missing",
        "private_data_local_studio_only",
    }


@pytest.mark.parametrize(
    "change,code",
    [
        ("unselected_branch", "VETO_MISSING_CLASSICAL_BASELINE"),
        ("assay", "VETO_UNFROZEN_PROBES"),
        ("formula", "VETO_PSEUDOREPLICATION"),
        ("parameters", "VETO_MISSING_CLASSICAL_BASELINE"),
    ],
)
def test_altered_design_cannot_consume_comparison(control, monkeypatch, change, code):
    sid, _, winner, _ = _primary(control, monkeypatch)
    from devbench.mcp.schemas import FREEZE

    req = {k: v for k, v in winner.items() if k in FREEZE["properties"]}
    if change == "unselected_branch":
        req["branch_id"] = "primary"
    elif change == "assay":
        req["review_assay"] = "spatial"
    elif change == "formula":
        req["review_design"] = {**req["review_design"], "formula": "~1"}
    else:
        req["kernel"] = {
            **req["kernel"],
            "parameters": {**req["kernel"]["parameters"], "numerator": "A"},
        }
    plan = _freeze(control, req)
    _grant(control, plan)
    result = _call(
        control,
        sid,
        "request_critic_review",
        aim_id="aim",
        gate=1,
        plan_id=plan["plan_id"],
    )
    assert code in result["critic_audit"]["findings"]


def test_e2_closure_and_attribution_on_wire(control):
    from devbench.mcp.planning import freeze_analysis_plan

    path = control.input_root / "counts.csv"
    path.write_text("gene,s1,s2\na,1,2\n")
    admitted = _ok(control, NAMES[2], _admission(path))
    sid = admitted["session_id"]
    _call(control, sid, "propose_aim", definition=_aim("quick").model_dump(mode="json"))
    _call(control, sid, "approve_aim", aim_id="quick")
    args = {
        **_audit_plan(admitted),
        "aim_id": "quick",
        "epistemic_purpose": "exploratory",
    }
    code = {
        "base_image_id": bp.EXPLORATORY_IMAGE_ID,
        "language": "python",
        "source_code": "print(1)",
        "parameters": {"threshold": 3},
        "expected_outputs": [
            {
                "path": "result.json",
                "port": "result",
                "kind": "table",
                "format": "json",
                "representation_class": "derived_summary",
            }
        ],
    }
    authored = {k: v for k, v in args.items() if k != "kernel"}
    authored.update(
        plan_kind="tier2_exploratory_code",
        exploratory_code=code,
        parameter_origins={"threshold": "user_prespecified"},
    )
    with pytest.raises(ValueError, match="exact retained fact"):
        freeze_analysis_plan(control, authored)
    assert dispatch(control, NAMES[10], authored).isError
    frozen = _freeze(control, args)
    _, evidence = _output(
        control, frozen, {"features": ["a"], "p_value": None, "q_value": None}
    )
    _call(
        control,
        sid,
        "record_outcome",
        aim_id="quick",
        outcome={
            "status": "provisional_exploratory",
            "rationale": "Retained a descriptive ranking.",
            "uncertainty": "No inferential testing.",
            "evidence": [evidence],
        },
    )
    state = _ok(control, NAMES[5], {"session_id": sid})
    aim = state["epistemic_aim_states"][0]["aim"]
    assert (
        aim["epistemic_state"] == "E6" and aim["claim_tier"] == "L1_execution_verified"
    )
    assert aim["post_fit_probes"] == {}


def test_old_veto_remains_auditable_after_aim_revision(control, monkeypatch):
    sid, _, plan, review = _primary(control, monkeypatch, marker="unsplit")
    assert review["status"] == "vetoed"
    state = _ok(control, NAMES[5], {"session_id": sid})
    definition = state["aims"][0]["definition"]
    definition["question"] = (
        "Which donor-level differences persist after independent marker selection?"
    )
    _call(control, sid, "revise_aim", aim_id="aim", definition=definition)
    with control.authority.daemon_transaction() as db:
        assert critic.blocking_holds(
            control.authority, db, sid, "aim", 1, critic.DESIGN
        )
        assert not critic.blocking_holds(
            control.authority, db, sid, "aim", 2, critic.DESIGN
        )


def test_approver_cannot_reuse_preexisting_verifier_seat(control, monkeypatch):
    sid, _, plan, result = _primary(control, monkeypatch)
    assert result["status"] == "passed"
    with control.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_plan_approvals
            (session_id,plan_id,plan_sha256,actor_id,surface,auth_method,granted_at_utc,
             rationale,offline_approval)
            VALUES(?,?,?,'deterministic_verifier','cli','local_operator','2026-11-27',
                   'Later became an approver',1)""",
            (sid, plan["plan_id"], digest(plan)),
        )
        with pytest.raises(
            PermissionError, match="Blinded reviewers must be independent"
        ):
            enter_confirmatory(control.authority, db, plan, digest(plan))


def test_population_depth_and_conditioned_model_use_the_fitted_cells(control):
    from copy import deepcopy

    import numpy as np

    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.probe_measurements import (
        _aggregates,
        _check_measured_covariate,
        _same_conditioned_model,
        assay_source,
    )
    from devbench.mcp.review_evidence import cohort_assay, design_evidence, matrix_units

    data = _cohort()
    data.obs["donor_id"] = [f"d{i // 2}" for i in range(16)]
    data.obs["arm"] = ["A", "A", "B", "B"] * 4
    data.obs["population"] = ["selected", "background"] * 8
    x = np.ones((16, data.n_vars), dtype=np.int64)
    x[::4] *= 10
    x[3::4] *= 10
    data.X = x
    data.obs["measured_depth"] = [400, 400, 40, 40] * 4
    data.obs["irrelevant"] = 1.0
    path = control.input_root / "subset.h5ad"
    data.write_h5ad(path)
    reg = _ok(control, NAMES[2], _admission(path))
    ref = reg["artifact"]
    sid = reg["session_id"]
    kernel = "scrna_pseudobulk_dreamlet"
    params = {
        "donor_key": "donor_id",
        "condition_key": "arm",
        "population_key": "population",
        "population": "selected",
        "numerator": "B",
        "denominator": "A",
    }
    plan = {
        "session_id": sid,
        "review_design": {
            "metadata_artifact_id": ref["artifact_id"],
            "formula": "~arm",
            "biological_unit": "donor_id",
            "contrast": {"factor": "arm", "numerator": "B", "denominator": "A"},
        },
        "input_bindings": {
            "expression": {k: ref[k] for k in ("artifact_id", "sha256")}
        },
        "kernel": {"kernel_id": kernel, "version": "1", "parameters": params},
        "runtime_pin": {"steps": {"root": {"kernel_id": kernel, "version": "1"}}},
    }
    with control.authority.daemon_transaction() as db:
        mat = [(ref, control.artifact(sid, ref["artifact_id"], db=db)["detail"])]
        _, ratio = matrix_units(control, db, plan, mat)
        assert ratio == 10.0
        d, units = design_evidence(control, db, plan)
        assert d["design_identifiable"] and len(units) == 8
        with assay_source(control, db, plan) as source:
            observed = _aggregates(source, plan, [str(data.var_names[0])])
        _check_measured_covariate(
            control, db, plan, {"covariate": "measured_depth"}, observed, "FP-DEPTH"
        )
        with pytest.raises(OperationBlocked, match="probe_conditioning_unverified"):
            _check_measured_covariate(
                control, db, plan, {"covariate": "irrelevant"}, observed, "FP-DEPTH"
            )
        assay = "single-cell RNA sequencing"

        def matrix(label):
            return [(ref, {"provenance_declaration": {"assay": label}})]

        assert (
            cohort_assay({**plan, "review_assay": assay}, matrix(assay)) == "scrnaseq"
        )
        assert (
            cohort_assay({**plan, "review_assay": "unknown"}, matrix("unknown")) is None
        )
        adjusted = deepcopy(plan)
        adjusted["kernel"]["parameters"]["numeric_covariates"] = ["measured_depth"]
        _same_conditioned_model(plan, adjusted, {"covariate": "measured_depth"})
        adjusted["kernel"]["parameters"].update(numerator="A", denominator="B")
        with pytest.raises(OperationBlocked, match="probe_conditioning_unverified"):
            _same_conditioned_model(plan, adjusted, {"covariate": "measured_depth"})


def test_late_hold_blocks_queue_dispatch_and_same_plan_resume(control, monkeypatch):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.platform.plugin_jobs import require_execution_policy

    sid, _, plan, _ = _primary(control, monkeypatch)
    with control.authority.daemon_transaction() as db:
        enter_confirmatory(control.authority, db, plan, digest(plan))
        db.execute(
            "INSERT INTO mcp_holds VALUES (?,?,'flagged',?)",
            (
                sid,
                "late-hold",
                canonical(
                    {"aim_id": "aim", "aim_version": 1, "gate": critic.DESIGN}
                ).decode(),
            ),
        )
        with pytest.raises(OperationBlocked, match="awaiting_review"):
            enter_confirmatory(control.authority, db, plan, digest(plan))
        with pytest.raises(OperationBlocked, match="awaiting_review"):
            require_execution_policy(
                control.authority, plan, digest(plan), False, offline_only=True, db=db
            )


def test_dispatch_holds_ineligible_reviewer_and_starts_next_job(control, monkeypatch):
    import subprocess
    import sys

    from devbench.daemon.supervisor import Supervisor

    sid, _, primary, review = _primary(control, monkeypatch)
    assert review["status"] == "passed"
    expr = primary["input_bindings"]["expression"]
    other = _freeze(control, _audit_plan({"artifact": expr, "session_id": sid}))
    first, second = uuid4().hex, uuid4().hex
    children = []

    def spawn(_workspace, _rid):
        child = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(15)"],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
        )
        children.append(child)
        return child

    supervisor = Supervisor(control.workspace, worker_factory=spawn, offline_only=True)
    try:
        with control.authority.daemon_transaction() as db:
            enter_confirmatory(control.authority, db, primary, digest(primary))
            for rid, p in [(first, primary), (second, other)]:
                db.execute(
                    """INSERT INTO scientific_daemon_runs
                    (run_id,session_id,plan_id,plan_sha256,profile,pool,memory_mb,
                     deadline_sec,status,started_at,updated_at,cleanup_state)
                    VALUES(?,?,?,?,'standard','cpu',128,30,'queued',1,1,'pending')""",
                    (rid, sid, p["plan_id"], digest(p)),
                )
            db.execute(
                """INSERT INTO scientific_plan_approvals
                (session_id,plan_id,plan_sha256,actor_id,surface,auth_method,
                 granted_at_utc,rationale,offline_approval)
                VALUES(?,?,?,'deterministic_verifier','cli','local_operator',
                 '2026-11-27','Approved after enqueue',1)""",
                (sid, primary["plan_id"], digest(primary)),
            )
        assert supervisor._dispatch()
        held = supervisor.status(first)
        assert held["status"] == "awaiting_approval" and held["pid"] is None
        assert not children
        assert supervisor._dispatch()
        assert (
            len(children) == 1 and supervisor.status(second)["pid"] == children[0].pid
        )
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=5)


@pytest.mark.parametrize("classification", ["private", "clinical"])
def test_offline_probe_requires_matching_private_grant(control, classification):
    import json

    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.aim_evidence import verify_descriptive_evidence
    from devbench.mcp.probes import assess_probe
    from devbench.platform.thesis_aims import ThesisAimLifecycle

    reg, _, _, plan = _study(control, assess_retention=False)
    sid = reg["session_id"]
    sensitive = control.input_root / "additional.csv"
    sensitive.write_text("gene,s1,s2\na,1,2\n")
    _ok(
        control,
        NAMES[2],
        {
            **_admission(sensitive, classification),
            "session_id": sid,
            "expected_revision": control.session(sid)["revision"],
        },
    )
    assert control.protected(sid)
    lifecycle = ThesisAimLifecycle(control.authority.ledger, sid)
    with control.authority.daemon_transaction() as db:
        receipt = json.loads(
            db.execute(
                "SELECT receipt_json FROM scientific_daemon_runs "
                "WHERE session_id=? AND plan_id=?",
                (sid, plan["plan_id"]),
            ).fetchone()[0]
        )
        ref = {
            "step_id": "plugin-" + plan["plan_id"],
            "receipt_sha256": digest(receipt),
            "artifact_sha256": receipt["outputs"]["result"]["sha256"],
        }
        assessment = {
            "probe_id": "FP-COMP",
            "explanation_id": "retention",
            "evidence": ref,
        }
        with pytest.raises(
            OperationBlocked, match="thesis_aim_daemon_evidence_unverified"
        ):
            assess_probe(control, db, lifecycle, "aim", assessment)
    _grant(control, plan)
    with control.authority.daemon_transaction() as db:
        control.offline_only = False
        with pytest.raises(
            OperationBlocked, match="thesis_aim_daemon_evidence_unverified"
        ):
            assess_probe(control, db, lifecycle, "aim", assessment)
        control.offline_only = True
        result = assess_probe(control, db, lifecycle, "aim", assessment)
        assert (
            db.execute(
                "SELECT status FROM falsification_probes WHERE receipt_sha256=?",
                (result["probe_receipt_sha256"],),
            ).fetchone()[0]
            == "current"
        )
        with pytest.raises(
            OperationBlocked, match="thesis_aim_daemon_evidence_unverified"
        ):
            verify_descriptive_evidence(db, sid, "aim", 1, ref)


def test_prior_free_nb_split_requires_verified_inference_fold(control):
    import json

    from devbench.mcp.critic import _markers
    from rna_kernels.scrna_nb_countsplit import run_m2
    from tests.test_m2_2_e2e import _data, _plan, _register

    data = _data()
    counts = control.input_root / "counts.h5ad"
    data.write_h5ad(counts)
    reg = _ok(control, NAMES[2], _admission(counts))
    manifest = control.input_root / "split_dispersion.json"
    manifest.write_bytes(
        canonical(
            {
                "format": "devbench.nb-split-dispersion/1",
                "analysis_counts_sha256": reg["artifact"]["sha256"],
                "source_sha256": digest("generating theta"),
                "source_receipt_sha256": digest("generator"),
                "origin": "known",
                "prior_free": True,
                "feature_ids": data.var_names.tolist(),
                "theta": [4.0] * data.n_vars,
            }
        )
    )
    req = _plan(reg, "scrna_nb_countsplit")
    req["marker_policy"] = "prior_free_nb_split"
    req["input_bindings"]["split_dispersion"] = _register(
        control, reg, manifest, "reference_only"
    )
    split = _freeze(control, req)
    local = control.workspace / "split-fixture"
    local.mkdir()
    files = run_m2(
        "scrna_nb_countsplit",
        {"expression": counts, "split_dispersion": manifest},
        {},
        local,
    )
    receipt, _ = _output(
        control,
        split,
        json.loads(files["result"].read_bytes()),
        split_files={
            port: files[port] for port in ("inference_counts", "clustering_counts")
        },
    )
    consumer = {**split, "kernel": {"kernel_id": "downstream", "parameters": {}}}

    def bound(port):
        ref = receipt["outputs"][port]
        return {
            **consumer,
            "input_bindings": {
                "expression": {k: ref[k] for k in ("artifact_id", "sha256")}
            },
        }

    with control.authority.daemon_transaction() as db:
        assert _markers(db, split, []) == "prior_free_nb_split"
        assert (
            _markers(
                db,
                {
                    **split,
                    "input_bindings": {
                        "expression": req["input_bindings"]["expression"]
                    },
                },
                [],
            )
            == "unverified"
        )
        assert _markers(db, consumer, []) == "unverified"
        assert _markers(db, bound("clustering_counts"), []) == "unverified"
        assert _markers(db, bound("inference_counts"), []) == "prior_free_nb_split"
        for policy in ("unsplit", "naive_poisson_thinning"):
            assert (
                _markers(db, {**bound("inference_counts"), "marker_policy": policy}, [])
                == policy
            )
        db.execute(
            "UPDATE scientific_daemon_runs SET receipt_json='{}' WHERE run_id=?",
            (receipt["run_id"],),
        )
        assert _markers(db, bound("inference_counts"), []) == "unverified"


@pytest.mark.parametrize(
    "origin, rating", [("hybrid", "supports"), ("human_expert_panel", "veto")]
)
def test_panel_poll_updates_mcp_hold_projection(control, monkeypatch, origin, rating):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from devbench.analysis import independent_critic as ic
    from tests.test_adr29_independent_critic import signed_envelope

    sid, _, plan, _ = _primary(control, monkeypatch)
    keys = {name: Ed25519PrivateKey.generate() for name in ("one", "two")}
    public = {
        name: key.public_key().public_bytes_raw().hex() for name, key in keys.items()
    }
    directory = control.workspace / ".critic-panels" / digest(sid)
    control.config.update(
        critic_panel_public_keys=public, critic_panel_registry=str(directory.parent)
    )
    request = {
        "aim_id": "aim",
        "gate": 1,
        "plan_id": plan["plan_id"],
        "critic_origin": origin,
    }

    def poll():
        return _call(control, sid, "request_critic_review", **request)["status"]

    def holds():
        return control.authority.daemon_read(
            lambda db: dict(
                db.execute(
                    "SELECT hold_id,status FROM mcp_holds WHERE session_id=?", (sid,)
                )
            )
        )

    assert poll() == "needs_evidence"
    (waiting,) = holds()
    subject = next(directory.glob("*/subject.json")).parent.name
    ic.submit_signed_assessment(
        directory, public, signed_envelope(keys["one"], "one", subject)
    )
    assert poll() == "needs_evidence"
    assert holds() == {waiting: "flagged"}
    second = signed_envelope(keys["two"], "two", subject)
    if rating == "veto":
        assessment = second["assessment"]
        assessment["ratings"]["design"] = rating
        assessment["veto_codes"] = ["VETO_PANEL_DESIGN"]
        second["signature"] = keys["two"].sign(canonical(assessment)).hex()
    ic.submit_signed_assessment(directory, public, second)
    assert poll() == ("passed" if rating == "supports" else "vetoed")
    current = holds()
    assert current.pop(waiting) == "passed"
    assert list(current.values()) == ([] if rating == "supports" else ["flagged"])
