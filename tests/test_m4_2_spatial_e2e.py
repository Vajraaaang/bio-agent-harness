"""B8 intake, governed mounted execution, paired tracks and whole-donor evidence."""

import json
import time
from pathlib import Path

import anndata
import pandas as pd
import pyarrow.parquet as pq
import pytest
import zarr
from scipy import sparse

from devbench.core.spatial_reference_cohorts import (
    synthetic_mirror,
    synthetic_reference,
)
from devbench.daemon.supervisor import Supervisor
from devbench.engine.m4_images import SPATIAL_PLATFORMS
from devbench.mcp.runtime import available_images
from devbench.mcp.server import dispatch
from rna_kernels.spatial_io import _mask_arrow
from scripts.benchmark_m4_spatial_depth_null import generate
from tests.test_mcp_13_tool_control_plane import _ok, control
from tests.test_research_daemon import _admission

__all__ = ["control"]
pytestmark = pytest.mark.wal
SELECT = {
    "table": "spots",
    "mask_element": "tissue",
    "coordinate_frame": "atlas",
    "coordinate_units": "um",
}


def _store(root, data):
    pytest.importorskip("shapely")
    spots, counts, genes, masks = data
    path = root / "synthetic.zarr"
    group = zarr.open_group(str(path), mode="w")
    group.attrs["spatialdata_attrs"] = {
        "version": "0.1",
        "spatialdata_software_version": "0.8.0",
    }
    obs = pd.DataFrame(spots).set_index("spot_id")
    obs = obs[
        [
            k
            for k in [
                "x",
                "y",
                "donor_id",
                "section_id",
                "tissue_mask_id",
                "histology_label",
                "arm",
            ]
            if k in obs
        ]
    ]
    x = obs.pop("x")
    y = obs.pop("y")
    anndata.AnnData(
        sparse.csr_matrix(counts),
        obs=obs,
        var=pd.DataFrame(index=genes),
        obsm={"spatial": pd.concat([x, y], axis=1).to_numpy()},
    ).write_zarr(path / "tables" / "spots")
    shapes = group.require_group("shapes/tissue")
    axes = [{"name": k, "type": "space", "unit": "micrometer"} for k in ("x", "y")]
    shapes.attrs["coordinateTransformations"] = [
        {
            "type": "identity",
            "input": {"name": "local", "axes": axes},
            "output": {"name": "atlas", "axes": axes},
        }
    ]
    pq.write_table(_mask_arrow(masks), path / "shapes/tissue/shapes.parquet")
    return path


def _plan(ctx, name, data, params, reference=None):
    path = _store(ctx.input_root, data)
    profile = _ok(
        ctx,
        "inspect_inputs",
        {
            "inputs": [
                {
                    "path": str(path),
                    "file_kind": "expression",
                    "data_classification": "synthetic",
                }
            ]
        },
    )
    assert profile["inputs"][0]["spatialdata"]["masks"]
    body = _admission(path)
    body["provenance_declaration"]["biological_unit"] = "donor_id"
    result = _ok(ctx, "register_investigation_input", body)
    sid = result["session_id"]

    def ref(record):
        return {k: record["artifact"][k] for k in ("artifact_id", "sha256")}

    bindings = {"expression": ref(result)}
    if reference:
        cells, raw, genes = synthetic_reference(reference)
        h5 = ctx.input_root / "ref.h5ad"
        anndata.AnnData(
            raw,
            obs=pd.DataFrame(cells).set_index("cell_id"),
            var=pd.DataFrame(index=genes),
        ).write_h5ad(h5)
        result = _ok(
            ctx,
            "register_investigation_input",
            {
                **_admission(h5),
                "session_id": sid,
                "expected_revision": result["revision"],
            },
        )
        bindings["reference"] = ref(result)
    answer = _ok(
        ctx,
        "check_answerability",
        {
            "session_id": sid,
            "question_text": "Describe the spatial structure within these sections.",
            "requested_scope": "exploratory",
            "entry_point": "count_matrix",
            "axis_b_class": "B8",
            "assay": "spatial_transcriptomics",
            "candidate_kernels": [name],
            "artifact_ids": [r["artifact_id"] for r in bindings.values()],
        },
    )
    assert any(k["kernel_id"] == name for k in answer["recommended_kernels"]), answer
    discovered = _ok(
        ctx, "list_kernels_and_methods", {"session_id": sid, "kernel_ids": [name]}
    )["kernels"]
    assert discovered[0]["capability_axes"] == ["B8"]
    aim = {}
    if name == "spatial_svg":
        _ok(
            ctx,
            "manage_research_aim",
            {
                "action": "propose_aim",
                "session_id": sid,
                "expected_revision": result["revision"],
                "definition": {
                    "aim_id": "spatial-depth",
                    "kind": "exploratory",
                    "question": "Does capture depth explain the spatial calls?",
                    "estimand": "within-section spatial variation",
                },
            },
        )
        aim = {"aim_id": "spatial-depth"}
    return {
        **aim,
        "session_id": sid,
        "plan_kind": "tier1_kernel",
        "branch_id": "primary",
        "epistemic_purpose": "exploratory",
        "objective": "Evaluate synthetic spatial patterns",
        "kernel": {
            "kernel_id": name,
            "version": "1",
            "parameters": {**SELECT, **params},
        },
        "input_bindings": bindings,
    }


def _run(ctx, body):
    frozen = _ok(ctx, "freeze_analysis_plan", body)
    keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    if not SPATIAL_PLATFORMS.keys() & {
        r["image_id"] for r in available_images(ctx, backend="mounted")
    }:
        pytest.skip("digest-pinned Wave 2 image unavailable")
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
        run = _ok(ctx, "submit_reviewed_run", keys)
        ids = {"run_id": run["run_id"], "session_id": keys["session_id"]}
        until = time.monotonic() + 900
        while time.monotonic() < until:
            state = _ok(ctx, "get_run_status", ids)
            if state["status"] not in {"queued", "running"}:
                break
            time.sleep(0.25)
        receipt = _ok(ctx, "get_run_receipt", ids)
        assert receipt["status"] == "completed", (
            state,
            ctx.jobs.managed_run(ids["run_id"])["error_text"],
        )
        assert receipt["clinical_release_allowed"] is False
        if body.get("aim_id") == "spatial-depth":
            assert "capture_depth_confounded" in receipt["critic_audit"]["findings"]
            from devbench.analysis.independent_critic import RELEASE
            from devbench.mcp.critic import blocking_holds

            assert ctx.authority.daemon_read(
                lambda db: blocking_holds(
                    ctx.authority, db, keys["session_id"], "spatial-depth", 1, RELEASE
                )
            )

        return {
            k: Path(ctx.artifact(keys["session_id"], v["artifact_id"])["path"])
            for k, v in receipt["outputs"].items()
        }
    finally:
        supervisor.close()


@pytest.mark.parametrize("name", ["spatial_svg", "spatial_tissue_graph"])
def test_gradient_and_disconnected_masks(control, name):
    data = generate(0)
    outputs = _run(
        control,
        _plan(
            control,
            name,
            data,
            {"graph_mode": "delaunay", "max_radius": 15}
            if name == "spatial_tissue_graph"
            else {},
        ),
    )
    result = json.loads(outputs["result"].read_bytes())
    assert result["claim_scope"] == "within_section_spatial_pattern"
    if name == "spatial_svg":
        section = result["sections"][0]
        assert (
            len(section["sparkx_unadjusted"])
            == len(section["sparkx_depth_conditioned"])
            == 32
        )
        assert json.loads(outputs["probes"].read_bytes())["probes"][0][
            "hold_codes"
        ] == ["capture_depth_confounded"]
    else:
        masks = {s["spot_id"]: s["tissue_mask_id"] for s in data[0]}
        assert result["diagnostics"]["clipped_cross_gap_edges"] > 0
        assert all(
            masks[r["source"]] == masks[r["target"]]
            for r in pq.read_table(outputs["edges"]).to_pylist()
        )


def test_serial_sections_refuse_comparative_plan(control):
    spots, counts, genes, masks = synthetic_mirror("kuppe_2022")
    donor = next(s["donor_id"] for s in spots if s["donor_id"].endswith("_P3"))
    ix = [i for i, s in enumerate(spots) if s["donor_id"] == donor]
    subset = (
        [spots[i] for i in ix],
        counts[ix],
        genes,
        [m for m in masks if m["donor_id"] == donor],
    )
    body = _plan(control, "spatial_banksy", subset, {"comparative": True})
    denied = dispatch(control, "freeze_analysis_plan", body)
    assert (
        denied.isError and denied.structuredContent["category"] == "scientific_refusal"
    )


@pytest.mark.parametrize(
    "cohort,name",
    [("kuppe_2022", "spatial_banksy"), ("spatialDLPFC", "spatial_deconvolution")],
)
def test_nested_mirror_fits(control, cohort, name):
    data = synthetic_mirror(cohort)
    params = (
        {"comparative": True} if cohort == "kuppe_2022" else {"method": "cell2location"}
    )
    outputs = _run(
        control,
        _plan(
            control,
            name,
            data,
            params,
            reference=cohort if name == "spatial_deconvolution" else None,
        ),
    )
    result = json.loads(outputs["result"].read_bytes())
    assert result["clinical_release_allowed"] is False
    assert len(result["lodo_refits"]) == result["replication"]["n_donors"]
    if name == "spatial_banksy":
        assert len(result["assignments"]) == len(data[0])
        assert (
            json.loads(outputs["probes"].read_bytes())["probes"][0]["probe_id"]
            == "FP-LODO"
        )
    else:
        assert result["weights"] and result["cell2location_deferred_reason"]


def test_registered_spatial_axes_support_comparative_design(control):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp._sources import deadline
    from devbench.mcp.query import table_source
    from devbench.mcp.review_evidence import design_evidence

    data = synthetic_mirror("kuppe_2022")
    plan = _plan(control, "spatial_banksy", data, {"comparative": True})
    aid = plan["input_bindings"]["expression"]["artifact_id"]
    sid = plan["session_id"]
    design = {
        "metadata_artifact_id": aid,
        "formula": "~arm",
        "biological_unit": "donor_id",
        "contrast": {
            "factor": "arm",
            "numerator": "infarction",
            "denominator": "control",
        },
        "forensics_verified": True,
    }
    answer = _ok(
        control,
        "check_answerability",
        {
            "session_id": sid,
            "question_text": "Compare spatial domains across donor arms.",
            "entry_point": "count_matrix",
            "axis_b_class": "B8",
            "assay": "spatial_transcriptomics",
            "requested_scope": "exploratory",
            "artifact_ids": [aid],
            "design": design,
            "candidate_kernels": ["spatial_banksy"],
        },
    )
    assert answer["design_diagnostics"]["biological_units_per_group"] == {
        "infarction": 16,
        "control": 4,
    }
    plan["review_design"] = design
    _ok(control, "freeze_analysis_plan", plan)
    evidence, units = control.authority.daemon_read(
        lambda db: design_evidence(control, db, plan)
    )
    assert evidence["design_identifiable"] and len(units) == 20
    assert {(u["unit_id"], u["arm"]) for u in units} == {
        (s["donor_id"], s["arm"]) for s in data[0]
    }
    record = control.artifact(sid, aid)
    with table_source(control, record, "var", deadline()) as table:
        assert list(table.rows([table.fields[0]], 2, 2)) == [(g,) for g in data[2][2:4]]
    for slot in ("default", "X", "plot_sidecar"):
        with (
            pytest.raises(OperationBlocked, match="input_scope_violation"),
            table_source(control, record, slot, deadline()),
        ):
            pass
