"""M4 admission and reviewed execution through the research MCP control plane."""

import json
import time
from pathlib import Path

import anndata
import numpy as np
import pandas as pd
import pytest

from devbench.daemon.supervisor import Supervisor
from devbench.engine.m4_images import BULK_PLATFORMS
from devbench.mcp.registry_m4_bulk import COUNTS, META, NAMES, RAW, REF
from devbench.mcp.runtime import available_images
from devbench.mcp.server import dispatch
from tests.test_bulk_dtu import _dtu_inputs
from tests.test_m4_bulk_deconvolution_hardening import _mixtures
from tests.test_m4_nfcore_upstream import _run, arguments
from tests.test_m4_phenotype_prediction_v2 import _data, _spec
from tests.test_mcp_13_tool_control_plane import _ok, control
from tests.test_research_daemon import _admission

__all__ = ["control"]
pytestmark = pytest.mark.wal


def _register(ctx, files):
    sid = revision = None
    bindings = {}
    for port, (path, kind, rep) in files.items():
        body = _admission(path)
        body["input"].update(file_kind=kind)
        if port.startswith("external_"):
            body["input"]["investigation_role"] = "external_replication_cohort"
        body.update(
            representation_class=rep, session_id=sid, expected_revision=revision
        )
        reg = _ok(ctx, "register_investigation_input", body)
        sid, revision = reg["session_id"], reg["revision"]
        assert reg["artifact"], reg
        bindings[port] = {
            key: reg["artifact"][key] for key in ("artifact_id", "sha256")
        }
    return sid, bindings


def _plan(ctx, files, name, params):
    sid, bindings = _register(ctx, files)
    return {
        "session_id": sid,
        "plan_kind": "tier1_kernel",
        "branch_id": "primary",
        "epistemic_purpose": "exploratory",
        "objective": "Measure synthetic research endpoint",
        "kernel": {"kernel_id": name, "version": "1", "parameters": params},
        "input_bindings": bindings,
    }


def _admitted_params(spec):
    return {
        k: v
        for k, v in spec.model_dump(mode="json", exclude_unset=True).items()
        if not k.endswith("_sha256")
    }


def _matrix(path):
    frame = pd.read_csv(path, index_col=0)
    path = path.with_suffix(".h5ad")
    anndata.AnnData(frame).write_h5ad(path)
    return path


def _case(root, task):
    if task == "bulk_deconvolution":
        (bulk, ref, meta), spec = _mixtures(root)
        native = pd.read_csv(bulk, index_col=0).T
        path = bulk.with_suffix(".h5ad")
        anndata.AnnData(native).write_h5ad(path)
        return (
            task,
            _admitted_params(spec),
            {
                "bulk": (path, "expression", COUNTS),
                "reference": (ref, "expression", COUNTS),
                "metadata": (meta, "metadata", META),
            },
        )
    if task == "bulk_dtu":
        (counts, meta, mapping), spec = _dtu_inputs(root)
        return (
            task,
            {**_admitted_params(spec), "engine": "python_beta_binomial_ql"},
            {
                "counts": (_matrix(counts), "expression", COUNTS),
                "metadata": (meta, "metadata", META),
                "mapping": (mapping, "reference", REF),
            },
        )
    if task == "bulk_splicing":
        import gzip

        ids = [f"s{i}" for i in range(16)]
        meta = root / "donors.csv"
        meta.write_text(
            "sample_id,donor_id,condition\n"
            + "".join(f"{s},d{i},{'A' if i < 8 else 'B'}\n" for i, s in enumerate(ids))
        )
        rng = np.random.default_rng(791)
        rows = ["intron " + " ".join(ids)]
        for j in range(8):
            first = rng.binomial(150, [0.3] * 8 + [0.55] * 8)
            for k, values in enumerate((first, 150 - first)):
                rows.append(
                    f"chr1:{j * 1000 + 10}:{j * 1000 + 100 + k}:clu{j} "
                    + " ".join(map(str, values))
                )
        path = root / "perind_numers.counts.gz"
        path.write_bytes(gzip.compress(("\n".join(rows) + "\n").encode()))
        return (
            task,
            {"method": "leafcutter", "measurement": "junction_counts"},
            {
                "metadata": (meta, "metadata", META),
                "junction_counts": (path, "reference", RAW),
            },
        )
    counts, meta = _data(root, task)
    external = _data(root, task, "external")
    params = _admitted_params(_spec(counts, meta, task, external))
    return (
        "phenotype_prediction",
        params,
        {
            "counts": (_matrix(counts), "expression", COUNTS),
            "metadata": (meta, "metadata", META),
            "external_counts": (_matrix(external[0]), "expression", COUNTS),
            "external_metadata": (external[1], "metadata", META),
        },
    )


@pytest.mark.parametrize(
    "task",
    ["bulk_deconvolution", "bulk_dtu", "bulk_splicing", "survival", "multiclass"],
)
def test_real_reviewed_m4_run(control, task):
    ctx = control
    if not BULK_PLATFORMS.keys() & {
        r["image_id"] for r in available_images(ctx, backend="mounted")
    }:
        pytest.skip("Pinned M4 OCI image unavailable")
    name, params, files = _case(ctx.input_root, task)
    body = _plan(ctx, files, name, params)
    frozen = _ok(ctx, "freeze_analysis_plan", body)
    keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    ctx.jobs.approve(
        keys["session_id"],
        keys["plan_id"],
        keys["plan_sha256"],
        actor_id="test-operator",
        surface="cli",
        auth_method="local_os_user",
    )
    supervisor = Supervisor(ctx.workspace, offline_only=True)
    supervisor.start()
    ctx.supervisor = supervisor
    try:
        started = _ok(ctx, "submit_reviewed_run", keys)
        ids = {"run_id": started["run_id"], "session_id": keys["session_id"]}
        end = time.monotonic() + 120
        while time.monotonic() < end:
            state = _ok(ctx, "get_run_status", ids)
            if state["status"] not in {"queued", "running"}:
                break
            time.sleep(0.2)
        receipt = _ok(ctx, "get_run_receipt", ids)
        assert receipt["status"] == "completed", (
            state,
            ctx.jobs.managed_run(ids["run_id"])["error_text"],
        )
        outputs = receipt["outputs"]
        artifact = ctx.artifact(ids["session_id"], outputs["result"]["artifact_id"])
        result = json.loads(Path(artifact["path"]).read_bytes())
        assert result["clinical_release_allowed"] is False
        if name == "phenotype_prediction":
            assert result["external_transportability"] and outputs["calibration"]
        if name == "bulk_splicing":
            assert outputs["native_results"] and result["status"] == "completed"
    finally:
        supervisor.close()


def test_discovery_and_gene_only_splicing(control):
    rows = _ok(control, "list_kernels_and_methods", {"kernel_ids": sorted(NAMES)})[
        "kernels"
    ]
    assert {r["kernel_id"] for r in rows} == NAMES
    assert all(r["calibration_status"] == "uncalibrated_L1" for r in rows)
    path = control.input_root / "counts.csv"
    path.write_text("gene_id,s1,s2\ng,5,8\n")
    body = _plan(
        control,
        {"counts": (path, "expression", COUNTS)},
        "bulk_splicing",
        {"method": "leafcutter", "measurement": "junction_counts"},
    )
    refusal = dispatch(control, "freeze_analysis_plan", body)
    assert (
        refusal.isError
        and refusal.structuredContent["reason"] == "missing_splicing_measurements"
    )


@pytest.mark.parametrize("route", ["starsolo", "alevin-fry", "salmon"])
def test_upstream_freeze_and_custody_projection(control, tmp_path, monkeypatch, route):
    from devbench.mcp.registry_m4_bulk import _publish_upstream

    root = control.input_root
    args = arguments(route, root)
    files = {}
    for role in args["inputs"]:
        path = root / role
        raw = role.endswith(".gz")
        if not raw:
            suffix = {
                "fasta": ".fa",
                "gtf": ".gtf",
                "barcode_whitelist": ".txt.gz",
            }.get(role, ".txt")
            path = path.rename(path.with_suffix(suffix))
        files[role] = (path, "expression" if raw else "reference", RAW if raw else REF)
    name = "nfcore_rnaseq" if route == "salmon" else "nfcore_scrnaseq"
    body = _plan(
        control,
        files,
        name,
        {k: args[k] for k in ("samples", "resources", "inventory", "route")},
    )
    res = args["resources"]
    body["resource_override"] = {
        "cpus": res["cpu"],
        "memory_mb": res["memory_mb"],
        "timeout_sec": res["timeout_seconds"],
    }
    frozen = _ok(control, "freeze_analysis_plan", body)
    assert frozen["runtime_pin"]["oci_image_digest"] is None
    keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    supervisor = Supervisor(control.workspace, offline_only=True)
    control.supervisor = supervisor
    try:
        blocked = dispatch(control, "submit_reviewed_run", keys)
        assert (
            blocked.isError
            and blocked.structuredContent["category"] == "runtime_prerequisite_missing"
        )
    finally:
        supervisor.close()
    plan, out, receipt, sha = _run(tmp_path, monkeypatch, route)
    dest = tmp_path / "published"
    dest.mkdir()
    bound = {
        port: control.artifact(body["session_id"], ref["artifact_id"])
        for port, ref in body["input_bindings"].items()
    }
    published = _publish_upstream(plan, out, sha, dest, bound)
    assert published["evidence"]["path"].is_file()
    if route == "salmon":
        lineage = published["counts"]["upstream_lineage"]
        assert (
            lineage["count_1_verified"]
            and lineage["derived_investigation_role"] == "primary_cohort"
        )
        from devbench.mcp.registry_m4_bulk import _read_roles, _solver_port

        count_ref = {
            "ref": {
                "representation_class": COUNTS,
                "format": "tsv",
                "sha256": "0" * 64,
            },
            "detail": lineage,
            "producer_step_id": "synthetic-upstream",
        }
        _solver_port("phenotype_prediction", "counts", count_ref, {})
        mixed = dict(bound)
        port = plan["samples"][0]["fastq_1"]
        mixed[port] = {
            "detail": {"input": {"investigation_role": "external_replication_cohort"}}
        }
        assert _read_roles(plan["samples"], mixed) == {}
        assert published["estimated_counts"]["representation_class"] != COUNTS
    else:
        assert published["capture_0_R0"]["upstream_lineage"]["raw_unfiltered_declared"]
        assert published["capture_0_R1"]["upstream_lineage"]["count_1_verified"]


def _e4_panel(path):
    import csv

    from scripts.benchmark_m4_dtu_calibration import generate

    with path.open("x", newline="") as stream:
        out = csv.writer(stream)
        donors = [f"{arm}_{i}" for arm in ("control", "treated") for i in range(6)]
        out.writerow(["item_id", "unit_id", "partition", "truth", "parent", *donors])
        for part in ("fit", "training", "target"):
            for unit in range(2):
                job, truth = generate(
                    "equal_depth",
                    "planted",
                    870_000 + unit + 10 * ("fit", "training", "target").index(part),
                )
                for i, counts in enumerate(zip(*job["counts"], strict=True)):
                    out.writerow(
                        [
                            f"{part}_{unit}_{i}",
                            f"{part}_{unit}",
                            part,
                            int(truth[i]),
                            job["parents"][i],
                            *counts,
                        ]
                    )


def _e4_admit(ctx, sid, path):
    body = _admission(path)
    body["input"]["file_kind"] = "metadata"
    body.update(
        representation_class=META,
        session_id=sid,
        expected_revision=ctx.session(sid)["revision"],
    )
    ref = _ok(ctx, "register_investigation_input", body)["artifact"]
    return {k: ref[k] for k in ("artifact_id", "sha256")}


def _e4_arms(ctx, base):
    from devbench.engine import benchmark_protocol as bp
    from devbench.mcp.planning import _settings
    from rna_kernels.bulk_dtu_mounted import ENGINES

    code = {
        "language": "python",
        "source_code": bp.LINEAR_BASELINE_SOURCE,
        "base_image_id": bp.EXPLORATORY_IMAGE_ID,
        "parameters": {"output_mode": "binary"},
        "expected_outputs": [
            {
                "port": "predictions",
                "kind": "table",
                "format": "json",
                "path": "predictions.json",
                "representation_class": "derived_summary",
            }
        ],
    }
    arms = [
        ("ridge", {"plan_kind": "tier2_exploratory_code", "exploratory_code": code})
    ]
    arms.extend(
        (
            m,
            {
                "plan_kind": "tier1_kernel",
                "kernel": {
                    "kernel_id": "bulk_dtu",
                    "version": "1",
                    "parameters": {
                        "engine": m,
                        "evaluation_layout": "synthetic_dtu_donor_columns",
                    },
                },
            },
        )
        for m in ENGINES
    )
    roster = []
    for name, arm in arms:
        params = (arm.get("kernel") or arm["exploratory_code"])["parameters"]
        pins, _ = _settings(ctx, {**base, **arm})
        roster.append(
            {
                "method_id": name,
                "method_class": "classical",
                "parameters": params,
                "executable_sha256": bp.executable_digest({**arm, "runtime_pin": pins}),
                "parameter_origins": {k: {"origin": "fixture_default"} for k in params},
                "input_views": {"features": "combined"}
                if name == "ridge"
                else {"panel": "evaluation"},
            }
        )
    return arms, roster


def _run_benchmark_arm(ctx, request):
    frozen = _ok(ctx, "freeze_analysis_plan", request)
    keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    ctx.jobs.approve(
        keys["session_id"],
        keys["plan_id"],
        keys["plan_sha256"],
        actor_id="test-operator",
        surface="cli",
        auth_method="local_os_user",
    )
    started = _ok(ctx, "submit_reviewed_run", keys)
    ids = {"run_id": started["run_id"], "session_id": keys["session_id"]}
    end = time.monotonic() + 120
    while time.monotonic() < end:
        state = _ok(ctx, "get_run_status", ids)
        if state["status"] not in {"queued", "running"}:
            break
        time.sleep(0.2)
    receipt = _ok(ctx, "get_run_receipt", ids)
    assert receipt["status"] == "completed", (
        state,
        ctx.jobs.managed_run(ids["run_id"])["error_text"],
    )
    assert "predictions" in receipt["outputs"]
    return ctx.jobs.plan(keys["session_id"], keys["plan_id"])["benchmark_basis"], {
        "run_id": ids["run_id"],
        "output_port": "predictions",
    }


def test_e4_native_arms_use_sealed_evaluation_and_independent_scorer(control):
    import hashlib

    from devbench.engine import benchmark_protocol as bp
    from devbench.platform.adaptive_workflow import AdaptiveWorkflow
    from tests.test_m3_2_e2e import _call, _study

    ctx = control
    live = {r["image_id"] for r in available_images(ctx)}
    if not BULK_PLATFORMS.keys() & live or bp.EXPLORATORY_IMAGE_ID not in live:
        pytest.skip("M4 and classical baseline images required")
    reg, base, _, _ = _study(ctx, "B4")
    del base["kernel"]
    sid = reg["session_id"]
    flow = AdaptiveWorkflow(ctx.authority.ledger, sid)
    branch = "compare-dtu"
    _call(
        ctx,
        sid,
        "fork_branch",
        parent_branch_id="primary",
        branch_id=branch,
        branch_kind="method_benchmark",
        aim_id=base["aim_id"],
    )
    source = ctx.workspace / "synthetic-panel.csv"
    _e4_panel(source)
    with ctx.authority.daemon_transaction() as db:
        split = bp.stage_benchmark_split(
            flow,
            db,
            source=source,
            source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            actor="fixture-operator",
        )
    refs = {}
    for view in ("features", "evaluation_features"):
        dest = ctx.input_root / (view + ".csv")
        dest.write_bytes(Path(split[view + "_path"]).read_bytes())
        refs[view] = _e4_admit(ctx, sid, dest)
    base.update(branch_id=branch, epistemic_purpose="method_benchmark")
    arms, roster = _e4_arms(ctx, base)
    protocol = {
        "protocol_id": "m4-public-panel",
        "axis_b_class": "B4",
        "evaluation_purpose": "sensitivity_check",
        "evaluation_partition": "training",
        "split_sha256": split["split_sha256"],
        "evaluator_sha256": bp.EVALUATOR_SHA256,
        "mandatory_baselines": ["ridge"],
        "selection_rule": "lexicographic",
        "criteria": [
            {"metric": "null_fpr", "direction": "minimize", "threshold": 0.05},
            {"metric": "power", "direction": "maximize", "threshold": 0.2},
        ],
        "candidates": roster,
    }
    supervisor = Supervisor(ctx.workspace, offline_only=True)
    supervisor.start()
    ctx.supervisor = supervisor
    outputs = {}
    try:
        for (name, arm), entry in zip(arms, roster, strict=True):
            binding = (
                {"features": refs["features"]}
                if name == "ridge"
                else {"panel": refs["evaluation_features"]}
            )
            basis, outputs[name] = _run_benchmark_arm(
                ctx,
                {
                    **base,
                    **arm,
                    "benchmark_protocol": protocol,
                    "input_bindings": binding,
                    "parameter_origins": {
                        k: "fixture_default" for k in entry["parameters"]
                    },
                },
            )
        # This low-count panel produces unestimated DRIMSeq children. Their
        # native receipt and the other candidates stay available for inspection.
        ref = ctx.jobs.managed_run(outputs["DRIMSeq"]["run_id"])
        assert ref["status"] == "completed"
        with (
            ctx.authority.daemon_transaction() as db,
            pytest.raises(
                ValueError, match="Invalid or duplicate benchmark prediction"
            ),
        ):
            bp.select_benchmark(
                flow,
                db,
                basis_id=basis["basis_id"],
                evidence={"candidate_outputs": outputs},
                branch_id=branch,
            )
    finally:
        supervisor.close()


def test_external_role_cannot_train_or_supply_unauthorized_locked_json(control):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.registry_m4_bulk import validate_m4

    name, params, files = _case(control.input_root, "multiclass")
    sid, pins = _register(control, files)
    bound = {k: control.artifact(sid, v["artifact_id"]) for k, v in pins.items()}
    with pytest.raises(OperationBlocked, match="input_scope_violation"):
        validate_m4(
            name,
            {
                "counts": bound["external_counts"],
                "metadata": bound["external_metadata"],
            },
            params,
            "exploratory",
        )
    with pytest.raises(OperationBlocked):
        validate_m4(
            name,
            {**bound, "independent_evaluation_partition": bound["metadata"]},
            params,
            "exploratory",
        )


def test_confirmed_swap_blocks_descendants_of_bound_reads(control):
    import gzip
    import hashlib

    from devbench.mcp.context import roots_query
    from devbench.mcp.receipts import _upstream_holds

    path = control.input_root / "reads.fastq.gz"
    path.write_bytes(gzip.compress(b"@synthetic\nACGT\n+\nIIII\n"))
    sid, refs = _register(control, {"mate": (path, "expression", RAW)})
    ref = refs["mate"]
    assert control.artifact(sid, ref["artifact_id"])["ref"]["kind"] == "raw_reads"
    unit = {
        "session_id": sid,
        "kernel": {
            "parameters": {"samples": [{"fastq_1": "mate", "fastq_2": "mate2"}]}
        },
        "input_bindings": refs,
    }
    conflict = {
        "upstream_conflicts": {"mate": hashlib.sha256(path.read_bytes()).hexdigest()}
    }
    with control.authority.daemon_transaction() as db:
        _upstream_holds(db, unit, conflict)
        assert roots_query(
            db,
            None,
            [ref["sha256"]],
            "SELECT 1 FROM ancestry JOIN mcp_donor_conflicts USING(sha256)",
        ).fetchone()
    assert control.artifact(sid, ref["artifact_id"])["detail"]["donor_conflict_halted"]


def test_gene_level_tsv_cannot_become_a_junction_primitive(control):
    gene = control.input_root / "counts.tsv"
    gene.write_text("gene_id\ts1\ts2\ngeneA\t2\t3\n")
    meta = control.input_root / "metadata.csv"
    meta.write_text("sample_id,donor_id,condition\ns1,d1,A\ns2,d2,B\n")
    body = _plan(
        control,
        {
            "junction_counts": (gene, "reference", RAW),
            "metadata": (meta, "metadata", META),
        },
        "bulk_splicing",
        {"method": "leafcutter", "measurement": "junction_counts"},
    )
    packet = dispatch(control, "freeze_analysis_plan", body)
    assert (
        packet.isError
        and packet.structuredContent["reason"] == "missing_splicing_measurements"
    )


@pytest.mark.parametrize("fmt", ["h5ad", "parquet", "tsv"])
def test_deconvolution_projection_preserves_annotated_gene_axis(tmp_path, fmt):
    from hashlib import sha256

    from devbench.core.bulk_deconvolution import fit_bulk_deconvolution
    from rna_kernels.mounted_m4_bulk import _project

    (bulk, reference, metadata), spec = _mixtures(tmp_path)
    frame = pd.read_csv(reference)
    frame.insert(1, "chromosome", ["1", "1", "2", "2", "3", "MT"])
    frame.to_csv(reference, index=False)
    options = spec.model_copy(
        update={"reference_sha256": sha256(reference.read_bytes()).hexdigest()}
    )
    expected = fit_bulk_deconvolution(bulk, reference, metadata, options)
    native = tmp_path / ("native." + fmt)
    if fmt == "h5ad":
        genes = frame.set_index("gene_id")
        matrix = anndata.AnnData(genes.drop(columns="chromosome").T)
        matrix.var["chromosome"] = genes["chromosome"]
        matrix.write_h5ad(native)
    elif fmt == "parquet":
        frame.to_parquet(native, index=False)
    else:
        frame.to_csv(native, index=False, sep="\t")
    converted = _project(
        tmp_path, native, "projected", {"format": fmt, "gzip": False}, False
    )
    options = options.model_copy(
        update={"reference_sha256": sha256(converted.read_bytes()).hexdigest()}
    )
    actual = fit_bulk_deconvolution(bulk, converted, metadata, options)
    for key in (
        "samples",
        "omitted_cell_type_sensitivity",
        "reference_donor_uncertainty",
        "retained_shared_gene_ids",
    ):
        assert actual[key] == expected[key]


@pytest.mark.parametrize(
    ("engine", "scale", "rep", "lengths", "reason"),
    [
        ("python_beta_binomial_ql", "scaledTPM", "size_factor_normalized", False, None),
        (
            "python_beta_binomial_ql",
            "raw_counts",
            "size_factor_normalized",
            False,
            "adaptive_COUNT-1_measurement_history",
        ),
        ("satuRn", "raw_counts", COUNTS, True, "scientific_refusal"),
        ("satuRn", "scaledTPM", "size_factor_normalized", False, "scientific_refusal"),
    ],
)
def test_dtu_scale_freeze_and_binding(control, engine, scale, rep, lengths, reason):
    from devbench.mcp.execution import _bind

    name, params, files = _case(control.input_root, "bulk_dtu")
    path, kind, _ = files["counts"]
    files["counts"] = (path, kind, rep)
    if lengths:
        offsets = control.input_root / "lengths.csv"
        offsets.write_text("transcript_id,effective_length\nt1,100\n")
        files["effective_lengths"] = (offsets, "reference", REF)
    body = _plan(
        control, files, name, {**params, "engine": engine, "count_scale": scale}
    )
    packet = dispatch(control, "freeze_analysis_plan", body)
    if reason:
        assert packet.isError and packet.structuredContent["reason"] == reason
    else:
        assert not packet.isError, packet
        plan = control.jobs.plan(
            body["session_id"], packet.structuredContent["plan_id"]
        )
        assert _bind(control, plan)["counts"]["ref"]["representation_class"] == rep
        held = dispatch(control, "freeze_analysis_plan", {**body, "held_out": True})
        assert held.isError
        assert held.structuredContent["reason"] == (
            "adaptive_held_out_full_cohort_or_unknown_learned_state"
        )


def test_m4_image_architectures_and_dtu_discovery(monkeypatch):
    from devbench.mcp import registry
    from devbench.mcp.registry_m4_bulk import NORM, discovery_details

    optional = "sha256:" + "a" * 64
    monkeypatch.setenv("DEVBENCH_M4_MAJIQ_V2_IMAGE", optional)
    registry.catalog.cache_clear()
    try:
        images = registry.registered_image_ids()
        for image, platform in BULK_PLATFORMS.items():
            assert images[image]["architecture"] == platform
        assert images[optional]["architecture"] == "operator_pinned"
        assert discovery_details("bulk_dtu", {})["optional_representations"] == [NORM]
    finally:
        registry.catalog.cache_clear()


def test_dtu_scale_sweep_admits_only_uniform_python_scaled_tpm(control):
    from devbench.mcp.registry_m4_bulk import NORM

    name, params, files = _case(control.input_root, "bulk_dtu")
    path, kind, _ = files["counts"]
    files["counts"] = (path, kind, NORM)
    body = _plan(control, files, name, {**params, "count_scale": "scaledTPM"})
    body["sweep_spec"] = {
        "kind": "parameter_grid",
        "parameter_sets": [{"target_ofdr": 0.04}, {"target_ofdr": 0.05}],
    }
    _ok(control, "freeze_analysis_plan", body)
    body["sweep_spec"]["parameter_sets"][1]["count_scale"] = "raw_counts"
    refusal = dispatch(control, "freeze_analysis_plan", body)
    assert refusal.isError
    assert refusal.structuredContent["reason"] == "adaptive_COUNT-1_measurement_history"
