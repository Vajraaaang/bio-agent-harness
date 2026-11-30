"""Admission and custody for the registered B8 SpatialData kernels."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

from devbench.core._files import hash_bounded_file, read_bounded_json
from devbench.core._hashing import contract_json_bytes
from devbench.engine.m4_images import SPATIAL_PLATFORMS, installed_pins
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_rna_solvers import SPATIAL_MOUNTED_OPERATIONS as NAMES

from ._sources import DirectoryInventory, pinned_file, scoped_path
from .schemas import BOOL, enum, integer, obj

LIMIT = 32 << 20
MEMBER = {"type": "string", "pattern": "^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$"}
COUNT = "count_1_raw_counts"


def spatial_kernels():
    from .registry import Kernel

    base = {
        k: MEMBER
        for k in ("table", "mask_element", "coordinate_frame", "coordinate_units")
    }
    options = {
        "spatial_svg": {"include_nnsvg": BOOL, "allow_projection_recovery": BOOL},
        "spatial_banksy": {"k_neighbors": integer(1, 50), "comparative": BOOL},
        "spatial_tissue_graph": {
            "graph_mode": enum("radius", "delaunay"),
            "max_radius": {"type": "number", "exclusiveMinimum": 0},
        },
        "spatial_deconvolution": {
            "method": enum("auto", "rctd", "cell2location"),
            "comparative": BOOL,
            "rctd_mode": enum("full", "doublet", "multi"),
            "allow_cpu_cell2location": BOOL,
            "epochs": integer(1, 30000),
        },
        "spatial_giotto": {},
    }
    entries = {}
    for name, extra in options.items():
        required = list(base)
        if name == "spatial_tissue_graph":
            required.append("graph_mode")
        schema = obj({**base, "counts_layer": MEMBER, **extra}, required)
        images = frozenset(SPATIAL_PLATFORMS)
        if name == "spatial_deconvolution":
            images |= installed_pins("spatial_cuda")
        if name == "spatial_giotto":
            images = installed_pins("spatial_giotto")
        entries[name] = Kernel(
            ("B8",), (COUNT,), schema, images, frozenset({"spatial_transcriptomics"})
        )
    return entries


def validate(name, bound, params, purpose):
    ports = (
        {"expression", "reference"}
        if name == "spatial_deconvolution"
        else {"expression"}
    )
    if set(bound) != ports:
        raise OperationBlocked("awaiting_information")
    if purpose == "confirmatory" or not all(
        r["detail"].get("count_1_verified") is True
        and r["ref"]["representation_class"] == COUNT
        for r in bound.values()
    ):
        raise OperationBlocked("scientific_refusal")
    if name == "spatial_deconvolution":
        detail = bound["reference"]["detail"]
        if (
            detail.get("source_format") != "h5ad"
            or "cell_type" not in detail["axes"]["obs_columns"]
        ):
            raise OperationBlocked("awaiting_information")
    info = bound["expression"]["detail"].get("spatialdata") or {}
    if (
        params["table"] != info.get("count_table")
        or params.get("counts_layer", "X") != info.get("counts_layer")
        or params["mask_element"] not in {m["name"] for m in info.get("masks", ())}
        or params["coordinate_frame"] not in info.get("frames", ())
    ):
        raise OperationBlocked("scientific_refusal")
    if params.get("comparative") and not info.get("group_comparison_eligible"):
        raise OperationBlocked("scientific_refusal")


def _admit_design(design, expression, params):
    contrast = design.get("contrast") or {}
    arms = expression["detail"]["spatialdata"].get("arms", [])
    if (
        not params.get("comparative")
        or design["metadata_artifact_id"] != expression["ref"]["artifact_id"]
        or design.get("formula", "").replace(" ", "") != "~arm"
        or design.get("biological_unit") != "donor_id"
        or design.get("batch_columns")
        or contrast.get("factor") != "arm"
        or len(arms) != 2
        or {contrast.get("numerator"), contrast.get("denominator")} != set(arms)
    ):
        raise OperationBlocked("scientific_refusal")


def admit_spatial_plan(plan, kernel, bound):
    name = kernel.get("kernel_id")
    if name not in NAMES:
        return False
    design = plan.get("review_design")
    for variant in (plan.get("sweep_spec") or {}).get("parameter_sets", [{}]):
        params = {**kernel["parameters"], **variant}
        validate(name, bound, params, plan["epistemic_purpose"])
        if design:
            _admit_design(design, bound["expression"], params)
    return True


def _project(bound, params, inputs):
    source = Path(bound["expression"]["path"])
    inventory = DirectoryInventory(source, math.inf, index_spatial=True)
    expected = bound["expression"]["detail"]["source_sha256"]
    if inventory.sha256 != expected:
        raise OperationBlocked("plan_identity_mismatch")
    selected = (f"tables/{params['table']}/", f"shapes/{params['mask_element']}/")
    files = {}
    for key, sha in inventory.spatial_files.items():
        if "/" in key and not key.startswith(selected):
            continue
        dst = inputs / "store" / key
        dst.parent.mkdir(parents=True, exist_ok=True)
        with (
            pinned_file(scoped_path(source, key), math.inf, expected=sha) as (
                stream,
                _,
                _,
            ),
            dst.open("xb") as output,
        ):
            shutil.copyfileobj(stream, output, 1 << 20)
        files["store/" + key] = sha
    if "reference" in bound:
        ref = bound["reference"]
        sha = ref["detail"]["source_sha256"]
        with (
            pinned_file(Path(ref["path"]), math.inf, expected=sha) as (stream, _, _),
            (inputs / "reference.h5ad").open("xb") as output,
        ):
            shutil.copyfileobj(stream, output, 1 << 20)
        files["reference.h5ad"] = sha
    return files


def _readback(out, name, sha, req):
    summary = read_bounded_json(out / "summary.json", 65536)
    members = summary["output_sha256"]
    if (
        summary["request_sha256"] != sha
        or summary["status"] != "completed"
        or set(members) | {"summary.json"} != {p.name for p in out.iterdir()}
    ):
        raise OperationBlocked("plan_identity_mismatch")
    allowed = {"result.json"}
    if name == "spatial_tissue_graph":
        allowed.update(("edges.parquet", "spots.parquet"))
    if name == "spatial_giotto":
        allowed.update(k for k in members if k.endswith(".rds") or k == "masks.parquet")
    if set(members) != allowed or any(
        Path(k).name != k or hash_bounded_file(out / k, 512 << 20) != v
        for k, v in members.items()
    ):
        raise OperationBlocked("plan_identity_mismatch")
    result = read_bounded_json(out / "result.json", LIMIT)
    if (
        result["request_sha256"] != sha
        or result["source_sha256"] != req["source_sha256"]
        or result["clinical_release_allowed"] is not False
        or result["image_id"] != req["image_id"]
    ):
        raise OperationBlocked("plan_identity_mismatch")
    return summary, result, allowed


def execute_spatial(jobs, rid, plan, bound, directory, stage, image):
    from .registry_execution import _dispatch
    from .registry_m4_bulk import _archive, _file

    kernel = plan["kernel"]
    name, params = kernel["kernel_id"], kernel["parameters"]
    validate(name, bound, params, plan["epistemic_purpose"])
    contrast = (plan.get("review_design") or {}).get("contrast")
    if contrast and params.get("comparative"):
        if {contrast["numerator"], contrast["denominator"]} != set(
            bound["expression"]["detail"]["spatialdata"].get("arms", [])
        ):
            raise OperationBlocked("scientific_refusal")
        params = {**params, "numerator": contrast["numerator"]}
    raw = {
        p: {
            "source_sha256": r["detail"]["source_sha256"],
            "count_1_verified": r["detail"]["count_1_verified"],
        }
        for p, r in bound.items()
    }
    raw["expression"].update(
        table=params["table"], counts_layer=params.get("counts_layer", "X")
    )
    req = {
        "count_ancestry": raw,
        "operation": name,
        "parameters": params,
        "files": _project(bound, params, stage / "inputs"),
        "source_sha256": {
            port: r["detail"]["source_sha256"] for port, r in bound.items()
        },
        "image_id": image,
    }
    sha = _dispatch(
        jobs,
        rid,
        plan,
        stage,
        contract_json_bytes(req),
        "rna_kernels.mounted_m4_spatial",
        image,
    )
    out = stage / "outputs"
    summary, result, allowed = _readback(out, name, sha, req)
    members = summary["output_sha256"]
    # Retain missing or partial statistical estimates with the worker's exact reason.
    files = {}
    for key in sorted(allowed):
        if key.endswith(".rds"):
            continue
        dst = directory / key
        shutil.copyfile(out / key, dst)
        files[dst.stem] = _file(dst, fmt=dst.suffix[1:])
    native = sorted(out.glob("*.rds"))
    if native:
        files["giotto"] = _archive(native, directory / "giotto.zip")
    replay = directory / "replay.json"
    replay.write_bytes(contract_json_bytes({"request": req, "summary": summary}))
    files["replay"] = _file(replay)
    from devbench.analysis.falsification_probes import spatial_probes

    probes = spatial_probes(result)
    if probes:
        report = directory / "probes.json"
        report.write_text(
            json.dumps(
                {
                    "probes": probes,
                    "primary_result_sha256": members["result.json"],
                    "clinical_release_allowed": False,
                },
                allow_nan=False,
            )
        )
        files["probes"] = _file(report)
    limits = [
        f"B8 numerical worker status {result['status']}. Execution evidence only."
    ]
    from .kernel_figures import emit_kernel_figure_artifacts

    files, tables = emit_kernel_figure_artifacts(
        name,
        directory,
        files,
        run_id=rid,
        metrics={"output_artifacts": len(files)},
        plan=plan,
        limitations=limits,
    )
    return {
        "files": files,
        "metrics": {"output_artifacts": len(files)},
        "tables": tables,
        "limitations": limits,
    }


def discovery_details(name, profile, live):
    if name == "spatial_deconvolution":
        profile["gpu_supported"] = bool(installed_pins("spatial_cuda") & live)
    return (
        {"supports_plot_sidecar": True, "output_representations": ["derived_summary"]}
        if name in NAMES
        else {}
    )


def comparative_design_error(args, records):
    if args.get("axis_b_class") != "B8" or not (
        args.get("design")
        or args.get("requested_scope", "confirmatory") == "confirmatory"
    ):
        return None
    spatial = [
        r["detail"]["spatialdata"] for r in records if r["detail"].get("spatialdata")
    ]
    unit = (args.get("design") or {}).get("biological_unit", "donor_id")
    if spatial and (
        unit not in {"donor", "donor_id"}
        or not all(r.get("group_comparison_eligible") for r in spatial)
    ):
        return (
            "Comparative spatial inference requires nested sections and at least "
            "three independent donors per arm."
        )
    return None


def publish_spatial_gate(ctx, db, plan, receipt, files):
    """Apply Gate 2 to an exploratory fit without granting a confirmatory lane."""
    from .execution import _units

    units = list(_units(plan))
    for key, unit in units:
        if (
            unit["plan_kind"] != "tier1_kernel"
            or unit["kernel"]["kernel_id"] not in NAMES
        ):
            continue
        prefix = "" if len(units) == 1 else key + "."
        if prefix + "probes" in files:
            _hold_spatial_evidence(
                ctx,
                db,
                plan,
                receipt,
                files[prefix + "probes"],
                files[prefix + "result"][0]["sha256"],
            )


def _hold_spatial_evidence(ctx, db, plan, receipt, probe_artifact, primary):
    from devbench.analysis.independent_critic import RELEASE, VERIFIER
    from devbench.platform.plugin_jobs import digest

    probe_ref, path, _ = probe_artifact
    evidence = read_bounded_json(Path(path), LIMIT)
    if evidence["primary_result_sha256"] != primary:
        raise OperationBlocked("probe_fit_binding_required")
    probes = {
        p["probe_id"]: {**p, "receipt_sha256": probe_ref["sha256"]}
        for p in evidence["probes"]
    }
    codes = sorted(
        {code for p in probes.values() for code in p["hold_codes"]}
        | {
            "VETO_UNASSESSED_" + name[3:]
            for name, p in probes.items()
            if p["conclusion"] == "inconclusive" and p["infeasibility_reason"]
        }
    )
    if not codes:
        return
    receipt["critic_audit"] = {
        "status": "flagged",
        "critic_origin": VERIFIER,
        "findings": sorted(
            set(codes)
            | set(
                receipt["critic_audit"]["findings"]
                if receipt["critic_audit"]["status"] == "flagged"
                else ()
            )
        ),
    }
    aid = plan.get("aim_id")
    if not aid:
        return
    current = db.execute(
        "SELECT version,body FROM mcp_aims WHERE session_id=? AND aim_id=?",
        (plan["session_id"], aid),
    ).fetchone()
    if not current or current["version"] != plan["aim_version"]:
        raise OperationBlocked("stale_revision_conflict")
    from .probes import persist_hold

    subject = digest(
        {
            "plan_sha256": receipt["plan_sha256"],
            "aim_id": aid,
            "aim_version": current["version"],
            "primary_result_sha256": primary,
            "probe_sha256": probe_ref["sha256"],
        }
    )
    persist_hold(
        ctx,
        db,
        aid,
        RELEASE,
        {
            "status": "vetoed",
            "subject_sha256": subject,
            "masked_packet_sha256": probe_ref["sha256"],
            "assessments": [],
            "critic_origin": VERIFIER,
            "veto_codes": codes,
        },
        plan["session_id"],
    )


def route_spatial_device(ctx, plan, request, kernel):
    """A live operator GPU slot and compatible image can be frozen into a single run."""
    if request["kernel_id"] != "spatial_deconvolution" or plan.get("graph_steps"):
        return
    resource = plan.get("resource_override") or {}
    slots = getattr(getattr(ctx, "supervisor", None), "slots", {})
    if (
        "gpu" not in resource
        and slots.get("gpu", 0) > 0
        and kernel["resource_profile"].get("gpu_supported")
        and request["parameters"].get("method") != "rctd"
    ):
        plan["resource_override"] = {**resource, "gpu": True}
