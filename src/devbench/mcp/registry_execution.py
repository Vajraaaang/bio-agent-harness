"""Stage curated kernel inputs and validate outputs from the retained OCI workers."""

from __future__ import annotations

import csv
import json
import math
from collections import Counter
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import numpy as np

from devbench.core._files import read_bounded_file
from devbench.core._hashing import contract_json_bytes
from devbench.core.rna_pathway_analysis import (
    CameraInput,
    GeneSet,
    PathwayPlan,
    PathwayResult,
    admit_pathway_request,
)
from devbench.engine.mounted_kernel_oci import run_mounted_container
from devbench.engine.workflow_operations import OperationBlocked
from rna_kernels.pathways import MAX_MATRIX_BYTES, MAX_RESULT_BYTES

from ._sources import pinned_file, text_input
from .failure_diagnostics import classify_container_failure, make_diagnostics
from .registry import catalog
from .resource_sizing import (
    docker_engine_memory_mb,
    resolve_plan_memory_mb,
    stage_input_sizes_bytes,
    worker_memory_ceiling_mb,
)

_PATHWAY_WORKER = "devharness_server.tools_rna_pathways"


def _input_bytes(binding, limit):
    with pinned_file(
        Path(binding["path"]), math.inf, expected=binding["ref"]["sha256"]
    ) as (stream, _, size):
        if size > limit:
            raise OperationBlocked("resource_quota_exceeded")
        return stream.read(limit + 1)


def _ports(bindings, expected):
    if bindings.keys() != expected.keys():
        raise OperationBlocked("awaiting_information")
    for port, rep in expected.items():
        if bindings[port]["ref"]["representation_class"] != rep:
            raise OperationBlocked("scientific_refusal")


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
    return sha256(data).hexdigest()


def _bounded_table_lines(reader, limit):
    remaining_chars = limit
    while line := reader.readline(remaining_chars + 1):
        # The decoder's binary offset includes the BOM and multibyte characters.
        # For gzip this is the uncompressed offset, including buffered read-ahead.
        if reader.buffer.tell() > limit:
            raise OperationBlocked("resource_quota_exceeded")
        remaining_chars -= len(line)
        yield line


def _table_rows(binding, limit):
    fmt = binding["ref"]["format"]
    if fmt not in ("csv", "tsv"):
        raise OperationBlocked("scientific_refusal")
    path = Path(binding["path"])
    with pinned_file(path, math.inf, expected=binding["ref"]["sha256"]) as (
        stream,
        _,
        size,
    ):
        if size > limit:
            raise OperationBlocked("resource_quota_exceeded")
        with text_input(stream, path.suffix == ".gz") as reader:
            yield from csv.reader(
                _bounded_table_lines(reader, limit),
                delimiter="," if fmt == "csv" else "\t",
            )


def _camera_expression(binding, inputs):
    iterator = iter(_table_rows(binding, MAX_MATRIX_BYTES))
    header = next(iterator, None)
    if not header or len(header) < 5:
        raise OperationBlocked("scientific_refusal")
    samples = header[1:]
    if len(samples) > 4096 or len(set(samples)) != len(samples):
        raise OperationBlocked("scientific_refusal")
    genes = []
    hasher = sha256()
    with (inputs / "expression.bin").open("xb") as stream:
        for row in iterator:
            if len(row) != len(header):
                raise OperationBlocked("scientific_refusal")
            values = np.asarray(row[1:], dtype="<f8")
            if not np.isfinite(values).all():
                raise OperationBlocked("scientific_refusal")
            raw = values.tobytes()
            stream.write(raw)
            hasher.update(raw)
            genes.append(row[0])
            if len(genes) * len(samples) * 8 > MAX_MATRIX_BYTES:
                raise OperationBlocked("resource_quota_exceeded")
    return tuple(genes), tuple(samples), hasher.hexdigest()


def _camera_design(binding, samples, params, inputs):
    iterator = iter(_table_rows(binding, 8 * 1024**2))
    header = next(iterator, [])
    unit, condition = params["biological_unit_column"], params["condition_column"]
    if (
        len(set(header)) != len(header)
        or unit == condition
        or not {"sample_id", unit, condition} <= set(header)
    ):
        raise OperationBlocked("awaiting_information")
    sample_col, unit_col, condition_col = map(
        header.index, ("sample_id", unit, condition)
    )
    rows = {}
    for row in iterator:
        if len(row) != len(header) or row[sample_col] in rows:
            raise OperationBlocked("scientific_refusal")
        rows[row[sample_col]] = row[unit_col], row[condition_col]
    if set(rows) != set(samples):
        raise OperationBlocked("scientific_refusal")
    units = tuple(rows[s][0] for s in samples)
    groups = [rows[s][1] for s in samples]
    counts = Counter(groups)
    num, den = params["numerator"], params["denominator"]
    if (
        num == den
        or set(counts) != {num, den}
        or min(counts.values()) < 2
        or len(set(units)) != len(units)
        or any(not u.strip() for u in units)
    ):
        raise OperationBlocked("scientific_refusal")
    matrix = np.asarray([(1, group == num) for group in groups], dtype="<f8")
    design_sha = _write(inputs / "design.bin", matrix.tobytes())
    receipt = {
        "metadata_sha256": binding["ref"]["sha256"],
        "samples": samples,
        "biological_units": units,
        "condition": condition,
        "groups": groups,
        "contrast": [num, den],
        "design_sha256": design_sha,
    }
    return units, design_sha, sha256(contract_json_bytes(receipt)).hexdigest()


def _collection_params(ref, params, method):
    return {
        "collection_id": "collection-" + ref["sha256"],
        "collection_version": ref["sha256"],
        "method": method,
        "min_set_size": params.get("min_set_size", 2),
        "max_set_size": params.get("max_set_size", 100_000),
    }


def _camera(bindings, inputs, params):
    _ports(
        bindings,
        {
            "expression": "size_factor_normalized",
            "metadata": "metadata_only",
            "reference": "reference_only",
        },
    )
    genes, samples, expression_sha = _camera_expression(bindings["expression"], inputs)
    units, design_sha, design_binding = _camera_design(
        bindings["metadata"], samples, params, inputs
    )
    camera = CameraInput(
        expression_sha256=expression_sha,
        design_sha256=design_sha,
        design_receipt_sha256=design_binding,
        genes=genes,
        samples=samples,
        biological_units=units,
        contrast=(0.0, 1.0),
    )
    collection = json.loads(_input_bytes(bindings["reference"], 8 * 1024**2))
    if not isinstance(collection, dict) or any(
        not isinstance(v, list) for v in collection.values()
    ):
        raise OperationBlocked("scientific_refusal")
    sets = tuple(GeneSet(set_id=k, genes=tuple(v)) for k, v in collection.items())
    plan = PathwayPlan(
        gene_sets=sets,
        **_collection_params(bindings["reference"]["ref"], params, "camera"),
    )
    return admit_pathway_request(
        plan, camera=camera, verify_design=lambda value: value == camera
    )


def _canonical_universe(ctx, sid, binding, params):
    import pyarrow.parquet as pq

    from devbench.core.rna_pathway_analysis import TestedGeneUniverse
    from devbench.platform.plugin_jobs import digest

    from .receipts import verified_receipt

    rid = binding["producer_step_id"]
    if ctx is None or rid != params["tested_step_id"]:
        raise OperationBlocked("input_scope_violation")
    receipt = ctx.authority.daemon_read(
        lambda db: verified_receipt(ctx, sid, rid, db, local_offline=ctx.offline_only)
    )
    plan = ctx.jobs.plan(sid, receipt["plan_id"])
    if (
        receipt["status"] != "completed"
        or receipt["outputs"].get("statistics") != binding["ref"]
        or plan["plan_kind"] != "tier1_kernel"
        or plan.get("graph_steps")
        or plan.get("sweep_spec")
        or plan["kernel"]["kernel_id"] not in {"bulk_de", "bulk_continuous_contrast"}
    ):
        raise OperationBlocked("input_scope_violation")
    rows, foreground = [], []
    sha = binding["ref"]["sha256"]
    with pinned_file(Path(binding["path"]), math.inf, expected=sha) as (stream, _, _):
        parquet = pq.ParquetFile(stream, arrow_extensions_enabled=False)
        if parquet.metadata.num_rows > 100_000:
            raise OperationBlocked("resource_quota_exceeded")
        for batch in parquet.iter_batches(
            batch_size=512, columns=["estimate_status", "gene_id", "p_value", "q_value"]
        ):
            for row in batch.to_pylist():
                if row["estimate_status"] == "estimated":
                    if not 0 <= row["p_value"] <= row["q_value"] <= 1:
                        raise OperationBlocked("scientific_refusal")
                    rows.append(row["gene_id"])
                    if row["q_value"] <= params["foreground_q_max"]:
                        foreground.append(row["gene_id"])
    return TestedGeneUniverse(
        result_receipt_sha256=digest(receipt),
        gene_statistics_sha256=sha,
        genes=tuple(rows),
        selected=tuple(foreground),
        filter_receipt_sha256=digest(
            {
                "artifact": sha,
                "q_max": params["foreground_q_max"],
                "tested": rows,
                "foreground": foreground,
            }
        ),
    )


def _tested_universe(jobs, sid, binding, params):
    # The DE step, accepted attempt, output version and receipt must all be
    # current in this lineage. Values in an uploaded gene list grant no custody.
    from devbench.engine.tier_a_executor import TierAExecutor
    from devbench.platform.adaptive_workflow import AdaptiveWorkflow
    from devbench.platform.plugin_mcp import _pathway_de_source, _pathway_universe

    ledger = jobs.authority.ledger
    flow = AdaptiveWorkflow(ledger, sid)
    with flow._read_connection() as db:
        state = flow._state(db)
        source = _pathway_de_source(flow, db, state, params["tested_step_id"])
        if source["artifact"]["sha256"] != binding["ref"]["sha256"]:
            raise OperationBlocked("input_scope_violation")
        executor = TierAExecutor(ledger)
        universe, _ = _pathway_universe(
            executor, source, q_max=params["foreground_q_max"], ranked=False
        )
    return universe


def _network(jobs, plan, bindings, stage, ctx):
    from rna_kernels.network import admit_verified_enrichment

    _ports(bindings, {"statistics": "derived_summary", "reference": "reference_only"})
    params = plan["kernel"]["parameters"]
    result = bindings["statistics"]
    universe = (
        _canonical_universe(ctx, plan["session_id"], result, params)
        if result.get("producer_step_id")
        else _tested_universe(jobs, plan["session_id"], result, params)
    )
    ref = bindings["reference"]
    kind = (
        "motif"
        if plan["kernel"]["kernel_id"] == "network_motif_enrichment"
        else "regulon"
    )
    reference = stage.parent / "reference.tsv"
    _write(reference, _input_bytes(ref, 20 * 1024**2))
    settings = _collection_params(ref["ref"], params, "ora")
    del settings["method"]
    return admit_verified_enrichment(
        universe,
        verify_universe=lambda value: value == universe,
        reference=reference,
        kind=kind,
        **settings,
    )


def _supervisor_memory_cap(jobs, rid, plan):
    if plan.get("format") != "devbench.control-plan/1" or rid is None:
        return None
    managed_fn = getattr(jobs, "managed_run", None)
    managed = managed_fn(rid) if callable(managed_fn) else None
    allocated = (
        managed["memory_mb"]
        if managed and type(managed.get("memory_mb")) is int
        else None
    )
    return allocated if allocated is not None and allocated >= 256 else None


def _resolve_dispatch_profile(jobs, rid, plan, stage, module, image, profile):
    from rna_kernels.m2_contract import WAVE3_KERNELS, WAVE4_KERNELS

    override = {
        k: v
        for k, v in (plan.get("resource_override") or {}).items()
        if v is not None
    }
    wave3 = plan["kernel"]["kernel_id"] in WAVE3_KERNELS | WAVE4_KERNELS
    default_memory_mb = override.get("memory_mb")
    supervisor_cap = _supervisor_memory_cap(jobs, rid, plan)
    if default_memory_mb is None and module != "devbench.analysis.nfcore_upstream":
        engine_mb = docker_engine_memory_mb()
        ceiling = worker_memory_ceiling_mb(plan=plan, module=module, image_id=image)
        estimated = resolve_plan_memory_mb(
            plan,
            input_sizes_bytes=stage_input_sizes_bytes(stage / "inputs"),
            supervisor_budget_mb=supervisor_cap,
            engine_memory_mb=engine_mb,
            module=module,
            image_id=image,
        )
        default_memory_mb = min(ceiling, estimated)
        if supervisor_cap is not None:
            default_memory_mb = min(default_memory_mb, supervisor_cap)
        if isinstance(engine_mb, int) and engine_mb > 0:
            usable = min(engine_mb, max(512, (int(engine_mb * 0.80) // 256) * 256))
            default_memory_mb = min(default_memory_mb, usable)
    if profile is None:
        scratch_modules = {
            "rna_kernels.mounted_m4_bulk",
            "rna_kernels.mounted_m4_spatial",
            "rna_kernels.mounted_m4_extensions",
        }
        return {
            "memory_mb": default_memory_mb or 2048,
            "timeout_sec": override.get("timeout_sec", 14_400),
            **({"scratch_mb": 1024} if wave3 or module in scratch_modules else {}),
            "gpu": override.get("gpu", False),
            "cpus": override.get("cpus", 2),
        }
    if (
        override.get("memory_mb") is None
        and default_memory_mb is not None
        and module != "devbench.analysis.nfcore_upstream"
    ):
        profile_mem = profile.get("memory_mb")
        if (
            type(profile_mem) is not int
            or (supervisor_cap is not None and profile_mem > supervisor_cap)
            or profile_mem < default_memory_mb
        ):
            return {**profile, "memory_mb": default_memory_mb}
    return profile


def _dispatch(
    jobs, rid, plan, stage, request, module, image, *, observed=None, profile=None
):
    attempt = uuid4().hex
    request_sha = _write(stage / "inputs/request.json", request)
    binding = {
        "stage": str(stage),
        "request_sha": request_sha,
        "image_id": image,
        "attempt_id": attempt,
    }
    jobs.stage(rid, step="curated_kernel", mounted_container=binding)
    profile = _resolve_dispatch_profile(jobs, rid, plan, stage, module, image, profile)
    result = run_mounted_container(
        stage,
        request_sha=request_sha,
        image_id=image,
        attempt_id=attempt,
        worker_module=module,
        timeout=profile["timeout_sec"],
        memory_mb=profile["memory_mb"],
        resource_profile=profile,
        data_classification=plan.get("data_classification", "unclassified"),
        epistemic_purpose=plan.get("epistemic_purpose", "exploratory"),
    )
    if result.get("cleanup_confirmed") is not True:
        raise OperationBlocked(
            "runtime_prerequisite_missing",
            diagnostics=make_diagnostics(
                error_code="runtime_prerequisite_missing",
                failure_kind="runtime_error",
                summary="Mounted kernel container cleanup could not be verified.",
                remediation=(
                    "Inspect container engine status and retry once container "
                    "cleanup succeeds."
                ),
                memory_limit_mb=profile.get("memory_mb"),
                timeout_sec=profile.get("timeout_sec"),
            ),
        )
    failure = result.get("container_failure")
    if isinstance(failure, dict):
        error_code, diag = classify_container_failure(
            state=failure.get("state"),
            stderr_text=failure.get("stderr_tail", ""),
            memory_limit_mb=failure.get("memory_limit_mb", profile.get("memory_mb")),
            timeout_sec=failure.get("timeout_sec", profile.get("timeout_sec")),
            elapsed_sec=failure.get("elapsed_sec"),
            lane="tier1_curated",
            timed_out_by_host=bool(failure.get("timed_out_by_host")),
            attach_exit_code=failure.get("attach_exit_code"),
            workspace=getattr(jobs, "workspace", None),
        )
        raise OperationBlocked(error_code, diagnostics=diag)
    if result.get("error_type") is not None:
        raise OperationBlocked(
            "runtime_prerequisite_missing",
            diagnostics=make_diagnostics(
                error_code="runtime_prerequisite_missing",
                failure_kind="runtime_error",
                summary=(
                    f"Mounted kernel failed before container start "
                    f"({result.get('error_type')})."
                ),
                remediation=(
                    "Check installed runtime capabilities and pinned container "
                    "image availability."
                ),
                memory_limit_mb=profile.get("memory_mb"),
                timeout_sec=profile.get("timeout_sec"),
                exception_type=str(result.get("error_type")),
            ),
        )
    if observed is not None:
        observed.update(platform=result["platform"], image_id=image)
    return request_sha


def _read_output(stage, request_sha, name, limit):
    root = stage / "outputs"
    if {p.name for p in root.iterdir()} != {"summary.json", name}:
        raise OperationBlocked("plan_identity_mismatch")
    summary = json.loads(read_bounded_file(root / "summary.json", 65536))
    raw = read_bounded_file(root / name, limit)
    actual = sha256(raw).hexdigest()
    if (
        summary["output_sha256"] != {name: actual}
        or summary["request_sha256"] != request_sha
    ):
        raise OperationBlocked("plan_identity_mismatch")
    if summary.get("status") != "completed":
        reason = summary.get("reason") or summary.get("status") or "scientific_refusal"
        raise OperationBlocked(
            "scientific_refusal",
            diagnostics=make_diagnostics(
                error_code="scientific_refusal",
                failure_kind="scientific_refusal",
                summary=f"Curated kernel returned non-completed status ({reason}).",
                remediation=(
                    "Review input eligibility, experimental design, and biological "
                    "replication requirements."
                ),
            ),
        )
    return raw, actual


def _pathway_results(stage, request_sha):
    raw, _ = _read_output(stage, request_sha, "results.json", MAX_RESULT_BYTES)
    result = PathwayResult.model_validate_json(raw)
    if result.status != "completed" or result.request_sha256 != request_sha:
        raise OperationBlocked("plan_identity_mismatch")
    metrics = {
        "tested_genes": result.tested_gene_count,
        "tested_sets": result.tested_set_count,
    }
    return raw, metrics, list(result.assumptions)


def execute_mounted_kernel(jobs, rid, plan, bindings, output_dir, *, ctx=None):
    name = plan["kernel"]["kernel_id"]
    kernel = catalog().get(name)
    image = plan["runtime_pin"].get("oci_image_digest")
    if kernel is None or image not in kernel.images:
        raise OperationBlocked("runtime_prerequisite_missing")
    stage = jobs.workspace / "runs" / rid / ("kernel-" + uuid4().hex) / "stage"
    inputs = stage / "inputs"
    inputs.mkdir(mode=0o700, parents=True)
    (stage / "outputs").mkdir(mode=0o700)
    params = plan["kernel"]["parameters"]
    from rna_kernels.m2_contract import KERNEL_AXES

    from .registry_m4_bulk import NAMES, execute_m4
    from .registry_m4_extensions import NAMES as extensions
    from .registry_m4_extensions import execute_extension
    from .registry_m4_spatial import NAMES as spatial
    from .registry_m4_spatial import execute_spatial

    if name in extensions:
        return execute_extension(jobs, rid, plan, bindings, output_dir, stage, image)
    if name in spatial:
        return execute_spatial(jobs, rid, plan, bindings, output_dir, stage, image)
    if name in NAMES:
        return execute_m4(jobs, rid, plan, bindings, output_dir, stage, image)
    if name in KERNEL_AXES:
        from .registry_m2 import execute_m2

        return execute_m2(ctx, jobs, rid, plan, bindings, output_dir, stage, image)
    if name in {"bulk_de", "bulk_continuous_contrast"}:
        from .registry_bulk import execute_bulk

        return execute_bulk(jobs, rid, plan, bindings, output_dir, stage, image)
    assay = (
        _camera(bindings, inputs, params)
        if name == "rna_pathway_camera"
        else _network(jobs, plan, bindings, stage, ctx)
    )
    request = contract_json_bytes(assay.model_dump(mode="json"))
    request_sha = _dispatch(jobs, rid, plan, stage, request, _PATHWAY_WORKER, image)
    raw, metrics, limits = _pathway_results(stage, request_sha)
    result = output_dir / "result.json"
    verified = PathwayResult.model_validate_json(raw)
    relations = {
        "network_regulon_enrichment": "curated_tf_target",
        "network_motif_enrichment": "motif_presence",
    }
    if name in relations:
        # Preserve the exact native worker bytes in stage/outputs and link the
        # daemon's semantic projection back to that validated result.
        projected = verified.model_copy(
            update={
                "evidence_relation": relations[name],
                "source_result_sha256": sha256(raw).hexdigest(),
            }
        )
        _write(result, contract_json_bytes(projected.model_dump(mode="json")))
    else:
        _write(result, raw)
    # Older immutable pathway images return the verified table. Derive the
    # companion directly from those accepted bytes rather than alter their ABI.
    from .kernel_figures import emit_kernel_figure_artifacts, enrich_sidecar
    from .plot_sidecars import verify_plot_sidecar

    side_path = output_dir / "plot_sidecar.json"
    samples = assay.camera.samples if assay.camera else ()
    units = assay.camera.biological_units if assay.camera else ()
    side = enrich_sidecar(
        {
            "axis_labels": {"x": "Gene set", "y": "Adjusted probability"},
            "transformations": ["Benjamini-Hochberg adjustment"],
            "sample_count": len(samples),
            "donor_count": len(set(units)),
            "columns": ["set_id", "p_value", "q_value"],
            "rows": [[r.set_id, r.p_value, r.q_value] for r in verified.results[:4096]],
        },
        name,
        plan=plan,
        tested_universe_size=metrics["tested_genes"],
    )
    _write(side_path, contract_json_bytes(side))
    verify_plot_sidecar(side_path, "json")
    files = {
        "plot_sidecar": {
            "path": side_path,
            "kind": "plot_sidecar",
            "format": "json",
            "representation_class": "derived_summary",
        },
        "result": {
            "path": result,
            "kind": "table",
            "format": "json",
            "representation_class": "derived_summary",
        },
    }
    files, tables = emit_kernel_figure_artifacts(
        name,
        output_dir,
        files,
        run_id=rid,
        metrics={**metrics, "tested": metrics["tested_genes"]},
        plan=plan,
        limitations=limits,
    )
    return {
        "metrics": metrics,
        "tables": tables,
        "files": files,
        "limitations": limits,
    }
