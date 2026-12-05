"""Resolve gate inputs from the same versioned scientific ledger as the frozen fit."""

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from devbench.core._files import read_bounded_file
from devbench.core._hashing import decode_receipt_json
from devbench.engine.scientific_authority import verify_frozen_plan
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import digest

from . import approval
from ._sources import deadline
from .aim_evidence import _event
from .answerability import _contrast_checks, _design_frame, _formula, _make_matrix
from .receipts import verified_receipt


def frozen(db, sid, pid, aim, version):
    row = db.execute(
        "SELECT plan_json,plan_sha256 FROM mcp_frozen_plans WHERE session_id=? "
        "AND plan_id=?",
        (sid, pid),
    ).fetchone()
    if row is None:
        raise OperationBlocked("plan_identity_mismatch")
    plan = json.loads(row[0])
    verify_frozen_plan(plan, sid, pid, row[1])
    if (plan.get("aim_id"), plan.get("aim_version")) != (aim, version):
        raise OperationBlocked("plan_identity_mismatch")
    approval._current_basis(db, plan)
    return plan


def primary_fit(ctx, db, sid, aid, version):
    transition = _event(
        db,
        sid,
        "epistemic_transition",
        {"aim_id": aid, "aim_version": version, "from": "E5", "to": "E3"},
    )
    binding = transition["record"]["state"]["evidence"]
    sealed = _event(
        db,
        sid,
        "mcp_terminal_receipt",
        {"receipt_sha256": binding["receipt_sha256"], "status": "completed"},
    )
    receipt = verified_receipt(
        ctx, sid, sealed["record"]["state"]["run_id"], db, local_offline=True
    )
    plan = frozen(db, sid, receipt["plan_id"], aid, version)
    if (
        receipt["plan_sha256"] != binding["plan_sha256"]
        or plan["epistemic_purpose"] != "confirmatory"
        or plan["branch_kind"] != "primary"
        or digest(receipt) != binding["receipt_sha256"]
    ):
        raise OperationBlocked("plan_identity_mismatch")
    return plan, receipt


def read_output(ctx, db, sid, ref):
    item = ctx.artifact(sid, ref["artifact_id"], ref["sha256"], db)
    raw = read_bounded_file(
        Path(item["path"]), min(ref["size_bytes"], 32 * 1024 * 1024)
    )
    if hashlib.sha256(raw).hexdigest() != ref["sha256"]:
        raise OperationBlocked("plan_identity_mismatch")
    return raw


_FIT_COLUMNS = {
    "hypothesis_id": (
        "hypothesis_id",
        "gene_id",
        "feature_id",
        "tested_id",
        "gene",
        "id",
    ),
    "p_value": ("p_value", "pvalue", "p"),
    "q_value": ("q_value", "padj", "adjusted_p_value", "q"),
    "log2fc": (
        "log2fc",
        "log2FC",
        "log2FoldChange",
        "log2_fold_change",
        "effect",
    ),
    "estimate_status": ("estimate_status",),
    "dispersion": ("dispersion",),
    "variance": ("variance",),
    "donor_refits": ("donor_refits",),
}


def inferential_rows(stream, fmt):
    """Read the bounded, ordered native hypothesis table from a verified member."""
    if fmt == "json":
        raw_bytes = stream.read(32 * 1024**2 + 1)
        if len(raw_bytes) > 32 * 1024**2:
            raise OperationBlocked("resource_quota_exceeded")
        doc = decode_receipt_json(raw_bytes)
        rows = doc.get("rows") if isinstance(doc, dict) else None
        if not rows or not isinstance(rows, list) or not isinstance(rows[0], dict):
            return None
        if len(rows) > 100_000:
            raise OperationBlocked("resource_quota_exceeded")
        if doc.get("operation") == "scrna_sceptre":
            rows = [
                {
                    **r,
                    "hypothesis_id": digest([r["role"], r["guide_target"], r["gene"]]),
                }
                for r in rows
            ]
        names = _fit_names(set(rows[0]))
        return _project_rows(rows, names) if names else None
    if fmt != "parquet":
        return None
    with pq.ParquetFile(
        stream,
        thrift_string_size_limit=65536,
        thrift_container_size_limit=16384,
        arrow_extensions_enabled=False,
    ) as table:
        names = _fit_names(set(table.schema_arrow.names))
        if not names:
            return None
        if (
            table.metadata.num_rows > 100_000
            or sum(
                table.metadata.row_group(i).total_byte_size
                for i in range(table.num_row_groups)
            )
            > 256 * 1024**2
        ):
            raise OperationBlocked("resource_quota_exceeded")
        return [
            row
            for batch in table.iter_batches(
                batch_size=2048, columns=list(names.values())
            )
            for row in _project_rows(batch.to_pylist(), names)
        ]


def _fit_names(columns):
    keys = {
        key: next((name for name in alternatives if name in columns), None)
        for key, alternatives in _FIT_COLUMNS.items()
    }
    return (
        {key: name for key, name in keys.items() if name}
        if all(keys[k] for k in ("hypothesis_id", "p_value", "q_value"))
        else {}
    )


def _project_rows(rows, names):
    return [{k: r[name] for k, name in names.items()} for r in rows]


def _primary_tables(ctx, db, receipt):
    from .intake import verify_artifact_file

    for ref in receipt["outputs"].values():
        if ref["kind"] != "table" or ref["format"] not in {"json", "parquet"}:
            continue
        artifact = ctx.artifact(
            receipt["session_id"], ref["artifact_id"], ref["sha256"], db
        )
        with verify_artifact_file(
            ctx, artifact, allow_private=ctx.offline_only
        ) as stream:
            rows = inferential_rows(stream, ref["format"])
        if rows is not None:
            yield ref, rows


def primary_table(ctx, db, receipt):
    from .joint_multiplicity import pooled_ref

    plan = ctx.jobs.plan(receipt["session_id"], receipt["plan_id"])
    if plan.get("joint_family_id"):
        ref, _ = pooled_ref(ctx, db, plan, receipt)
        receipt = {**receipt, "outputs": {"pooled": ref}}
    tables = list(_primary_tables(ctx, db, receipt))
    if len(tables) != 1:
        raise OperationBlocked("thesis_aim_primary_evidence_required")
    return tables[0]


def native_profile_mask(source, plan):
    """Use exactly the population and nonzero profiles admitted by the B1 solver."""
    import pandas as pd

    from rna_kernels.scrna_pseudobulk_de import OPERATIONS, Parameters, _model_metadata

    from .registry_m2_b1 import _profile_inventory

    kernel = plan.get("kernel") or {}
    if kernel.get("kernel_id") not in OPERATIONS:
        return None
    params = Parameters.model_validate(kernel["parameters"])
    meta, _, selected, _ = _model_metadata(source.obs, params)
    roster = _profile_inventory(source, params)
    cols = ["donor", "condition", "sample"]
    observed = roster.loc[roster.profile_status == "observed", cols]
    effective = pd.MultiIndex.from_frame(meta[cols]).isin(
        pd.MultiIndex.from_frame(observed)
    )
    return np.asarray(selected, dtype=bool) & effective


def design_evidence(ctx, db, plan):
    design = plan.get("review_design")
    if not design:
        return {}, []
    sid = plan["session_id"]
    meta = next(
        (
            b
            for b in plan["input_bindings"].values()
            if b["artifact_id"] == design["metadata_artifact_id"]
        ),
        None,
    )
    if meta is None or not design.get("contrast"):
        return {}, []
    item = ctx.artifact(sid, meta["artifact_id"], meta["sha256"], db)
    terms, names, categorical = _formula(design["formula"])
    if design["contrast"]["factor"] not in names:
        return {}, []
    from rna_kernels.scrna_pseudobulk_de import OPERATIONS

    native = (plan.get("kernel") or {}).get("kernel_id") in OPERATIONS
    ids = None
    if native:
        from .probe_measurements import assay_source

        if meta != plan["input_bindings"].get("expression"):
            return {}, []
        with assay_source(ctx, db, plan) as source:
            ids = set(source.obs.index[native_profile_mask(source, plan)].astype(str))
    frame, error, _ = _design_frame(
        ctx, sid, design, names, deadline(), artifact=item, observation_ids=ids
    )
    if error or frame is None or frame.empty:
        return {}, []
    counts, reason = _contrast_checks(design, frame, names)
    unit, contrast = design["biological_unit"], design["contrast"]
    nuisance = design.get("batch_columns", [])
    matrix = _make_matrix(
        [*terms, *([n] for n in nuisance if n not in names)],
        frame.copy(),
        categorical | {unit, contrast["factor"], *nuisance},
    )
    rank = int(np.linalg.matrix_rank(np.asarray(matrix)))
    groups = frame[[unit, contrast["factor"]]].drop_duplicates()
    units = [
        {"unit_id": str(u), "arm": str(a)}
        for u, a in groups.itertuples(index=False, name=None)
    ]
    return {
        "design_rank": rank,
        "design_columns": matrix.shape[1],
        "design_identifiable": not reason and len(frame) > rank and bool(counts),
        "units_sha256": digest(sorted({r["unit_id"] for r in units})),
    }, units


def read_probe_payload(ctx, db, sid, ref):
    data = decode_receipt_json(read_output(ctx, db, sid, ref))
    if not isinstance(data, dict):
        raise ValueError("Probe output requires a measured JSON object")
    return data


def _figure_step_prefix(receipt, pair):
    outputs = receipt.get("outputs") or {}
    image = pair.get("artifact") or {}
    fig_ports = [
        port
        for port, ref in outputs.items()
        if isinstance(ref, dict)
        and ref.get("artifact_id") == image.get("artifact_id")
        and ref.get("sha256") == image.get("sha256")
    ]
    if len(fig_ports) == 1 and "." in fig_ports[0]:
        step_prefix = fig_ports[0].rsplit(".", 1)[0] + "."
        if any(
            port.startswith(step_prefix) and port != fig_ports[0] for port in outputs
        ):
            return step_prefix
    return None


def _table_matches_step(outputs, step_prefix, table_ref):
    if not isinstance(table_ref, dict):
        return False
    return any(
        port.startswith(step_prefix)
        and isinstance(ref, dict)
        and ref.get("artifact_id") == table_ref.get("artifact_id")
        and ref.get("sha256") == table_ref.get("sha256")
        for port, ref in outputs.items()
    )


_EXCLUDED_TABLE_PORTS = frozenset(
    {"render_report", "figure_report", "replay", "probes", "plot_sidecar"}
)


def _resolve_scoped_table(outputs, *, step_prefix: str = ""):
    for name in ("statistics", "result", "custody", "summary"):
        ref = outputs.get(step_prefix + name)
        if isinstance(ref, dict) and ref.get("kind") == "table":
            return ref
    candidates = []
    for port, ref in outputs.items():
        if step_prefix and not port.startswith(step_prefix):
            continue
        if not (isinstance(ref, dict) and ref.get("kind") == "table"):
            continue
        tail = port[len(step_prefix) :] if step_prefix else port.rsplit(".", 1)[-1]
        if tail in _EXCLUDED_TABLE_PORTS or port.endswith("_render_report"):
            continue
        candidates.append(ref)
    return candidates[0] if len(candidates) == 1 else None


def _pair_sidecar(receipt, pair):
    if pair is not None and isinstance(pair.get("sidecar"), dict):
        return pair["sidecar"]
    for item in receipt.get("figure_artifacts") or ():
        sidecar = item.get("sidecar")
        if isinstance(sidecar, dict):
            return sidecar
    return None


def resolve_figure_table(receipt, pair=None, primary=None):
    pair_sidecar = pair.get("sidecar") if isinstance(pair, dict) else None
    if receipt.get("execution_lane") == "tier2_exploratory" and isinstance(
        pair_sidecar, dict
    ):
        return pair_sidecar
    outputs = receipt.get("outputs") or {}
    step_prefix = _figure_step_prefix(receipt, pair) if pair is not None else None
    if step_prefix is not None:
        if primary is not None and _table_matches_step(outputs, step_prefix, primary):
            return primary
        resolved = _resolve_scoped_table(outputs, step_prefix=step_prefix)
        if resolved is not None:
            return resolved
        return pair_sidecar if isinstance(pair_sidecar, dict) else None
    if primary is not None:
        return primary
    resolved = _resolve_scoped_table(outputs)
    return resolved if resolved is not None else _pair_sidecar(receipt, pair)


def figure_render_report(receipt, pair):
    """Resolve the sole host report scoped to this figure's output port or step."""
    outputs = receipt["outputs"]
    image = pair["artifact"]
    ports = [port for port, ref in outputs.items() if ref == image]
    if len(ports) != 1:
        return None
    specific = outputs.get(ports[0] + "_render_report")
    if specific is not None:
        return specific if specific.get("format") == "json" else None
    prefix = _figure_step_prefix(receipt, pair) or ""
    reports = [
        outputs[prefix + name]
        for name in ("render_report", "figure_report")
        if prefix + name in outputs and outputs[prefix + name].get("format") == "json"
    ]
    return reports[0] if len(reports) == 1 else None


def host_render_matches(plot, pair):
    if not isinstance(plot, dict) or not isinstance(plot.get("plot_state"), dict):
        return False
    return (
        plot.get("status") == "rendered"
        and plot.get("clinical_release_allowed") is False
        and plot["plot_state"].get("render_verified") is True
        and plot.get("image_sha256") == pair["artifact"]["sha256"]
        and plot.get("data_sha256") == pair["sidecar"]["sha256"]
    )


def figure_producer_lanes(plan):
    """Frozen graph unit directories disambiguate dotted step and port names."""
    steps = (plan, *(plan.get("graph_steps") or ()))
    variants = (plan.get("sweep_spec") or {}).get("parameter_sets") or [{}]
    if len(steps) * len(variants) <= 1:
        return {}
    return {
        f"{i}-{step.get('step_key', 'root')}": (
            "tier2_exploratory"
            if step["plan_kind"] == "tier2_exploratory_code"
            else "tier1_curated"
        )
        for i in range(len(variants))
        for step in steps
    }


def figure_receipt_scope(
    receipt,
    unit_lanes,
    run_root,
    image_path,
    *,
    sidecar_path=None,
    pair=None,
):
    if not unit_lanes:
        return receipt
    unit = Path(image_path).relative_to(run_root).parts[0]
    if unit not in unit_lanes:
        raise ValueError("Figure belongs to an unknown graph unit")
    if sidecar_path is not None:
        sidecar_unit = Path(sidecar_path).relative_to(run_root).parts[0]
        if sidecar_unit not in unit_lanes:
            raise ValueError("Sidecar belongs to an unknown graph unit")
        if unit_lanes[sidecar_unit] != unit_lanes[unit]:
            raise ValueError("Figure and sidecar belong to different execution lanes")
        if sidecar_unit != unit and isinstance(pair, dict):
            sidecar_prefix = sidecar_unit + "."
            if any(
                port.startswith(sidecar_prefix) and ref == pair.get("artifact")
                for port, ref in receipt["outputs"].items()
            ):
                unit = sidecar_unit
    prefix = unit + "."
    return {
        **receipt,
        "execution_lane": unit_lanes[unit],
        "outputs": {
            port[len(prefix) :]: ref
            for port, ref in receipt["outputs"].items()
            if port.startswith(prefix)
        },
    }


def rendered_source_table(receipt, pair, source_sha):
    side = pair["sidecar"]
    if source_sha == side["sha256"]:
        return side
    if receipt["execution_lane"] == "tier2_exploratory":
        return None
    preferred = resolve_figure_table(receipt, pair)
    if preferred is not None and preferred["sha256"] == source_sha:
        return preferred
    prefix = _figure_step_prefix(receipt, pair) or ""
    matches = [
        ref
        for port, ref in receipt["outputs"].items()
        if port.startswith(prefix)
        and ref["kind"] == "table"
        and ref["sha256"] == source_sha
    ]
    return matches[0] if len(matches) == 1 else None


def _render_report(ctx, db, receipt, pair):
    sid = receipt["session_id"]
    image = pair["artifact"]
    report_ref = figure_render_report(receipt, pair)
    lane = receipt["execution_lane"]
    if report_ref is None or lane not in {"tier1_curated", "tier2_exploratory"}:
        raise ValueError("Figure lacks a current trusted renderer report")
    if lane == "tier2_exploratory":
        fig_record = ctx.artifact(sid, image["artifact_id"], image["sha256"], db)
        rep_record = ctx.artifact(
            sid, report_ref["artifact_id"], report_ref["sha256"], db
        )
        if not (
            fig_record["detail"].get("host_rendered") is True
            and rep_record["detail"].get("host_rendered") is True
        ):
            raise ValueError("Figure lacks a current trusted renderer report")
    report = read_output(ctx, db, sid, report_ref)
    plot_doc = decode_receipt_json(report).get("plot") or {}
    if lane == "tier2_exploratory" and (
        not host_render_matches(plot_doc, pair)
        or plot_doc.get("source_table_sha256") != pair["sidecar"]["sha256"]
    ):
        raise ValueError("Renderer report does not verify this figure and sidecar")
    return report, plot_doc


def _parquet_sidecar_matches(ctx, db, sid, table_ref, columns, sidecar_rows) -> bool:
    from devbench.platform.plugin_jobs import canonical

    from .intake import verify_artifact_file

    # Replay the sidecar's declared columns against the actual retained result table.
    record = ctx.artifact(sid, table_ref["artifact_id"], table_ref["sha256"], db)
    with verify_artifact_file(ctx, record, allow_private=ctx.offline_only) as stream:
        pf = pq.ParquetFile(
            stream,
            thrift_string_size_limit=65536,
            thrift_container_size_limit=16384,
            arrow_extensions_enabled=False,
        )
        if not set(columns) <= set(pf.schema_arrow.names):
            return False
        batch = next(pf.iter_batches(batch_size=4096, columns=columns), None)
        expected = (
            [
                [
                    None if isinstance(v, float) and not math.isfinite(v) else v
                    for v in (r[c] for c in columns)
                ]
                for r in batch.to_pylist()
            ]
            if batch
            else []
        )
        return bool(expected) and canonical(expected) == canonical(sidecar_rows)


def _json_sidecar_matches(ctx, db, sid, table_ref, columns, data) -> bool:
    from devbench.platform.plugin_jobs import canonical

    from .plot_sidecars import validate_plot_sidecar_json

    try:
        validate_plot_sidecar_json(data)
    except OperationBlocked as exc:
        raise ValueError("Invalid plot_sidecar payload") from exc
    table_raw = read_output(ctx, db, sid, table_ref)
    if table_ref["format"] != "json":
        return True
    doc = decode_receipt_json(table_raw)
    if not isinstance(doc, dict):
        return True
    for key in ("rows", "results", "effects"):
        items = doc.get(key)
        if (
            isinstance(items, list)
            and items
            and isinstance(items[0], dict)
            and set(columns) <= set(items[0])
        ):
            expected = [[r.get(c) for c in columns] for r in items[:4096]]
            return bool(expected) and canonical(expected) == canonical(data["rows"])
    return True


def _sidecar_matches_source(ctx, db, sid, table_ref, columns, data) -> bool:
    if table_ref["format"] == "parquet":
        return _parquet_sidecar_matches(ctx, db, sid, table_ref, columns, data["rows"])
    return _json_sidecar_matches(ctx, db, sid, table_ref, columns, data)


def _figure_pair(ctx, db, receipt, pair, table_ref):
    import io

    from devbench.platform.adaptive_workflow_state import ArtifactVersion

    sid = receipt["session_id"]
    image, side = pair["artifact"], pair["sidecar"]
    image_raw, side_raw = (read_output(ctx, db, sid, ref) for ref in (image, side))
    data = decode_receipt_json(side_raw)
    columns = data["columns"]
    if not columns or len(columns) > 32 or len(set(columns)) != len(columns):
        raise ValueError("Unverified figure dimensions")
    report, plot = _render_report(ctx, db, receipt, pair)
    if table_ref is None:
        table_ref = rendered_source_table(
            receipt, pair, plot.get("source_table_sha256")
        )
    if table_ref is None or table_ref["sha256"] != plot.get("source_table_sha256"):
        raise ValueError("Figure lacks its attested numerical source table")
    equal = _sidecar_matches_source(ctx, db, sid, table_ref, columns, data)
    blobs = {
        image["sha256"]: image_raw,
        side["sha256"]: side_raw,
        hashlib.sha256(report).hexdigest(): report,
    }

    def version(sha, kind, fmt):
        return ArtifactVersion(
            version_id=sha,
            sha256=sha,
            kind=kind,
            representation=fmt,
            biological_unit="figure",
            unit_membership_sha256=table_ref["sha256"],
        )

    return {
        "reference": {
            "step_id": receipt["run_id"],
            "figure_port": "image",
            "numeric_port": "sidecar",
            "report_port": "report",
            "figure_suffix": "." + image["format"],
            "numeric_suffix": ".json",
        },
        "figure": version(image["sha256"], "figure", image["format"]),
        "numeric": version(side["sha256"], "table", "json"),
        "report": version(hashlib.sha256(report).hexdigest(), "table", "json"),
        "opener": lambda a: io.BytesIO(blobs[a.sha256]),
        "expected_numeric_sha256": side["sha256"] if equal else None,
    }


def figures(ctx, db, receipt, table_ref=None):
    pairs = []
    sid = receipt["session_id"]
    lanes = figure_producer_lanes(ctx.jobs.plan(sid, receipt["plan_id"]))
    run_root = ctx.workspace / "runs" / receipt["run_id"] / "control-plane"
    for idx, pair in enumerate(receipt["figure_artifacts"]):
        try:
            if callable(table_ref):
                resolved = table_ref(pair)
            elif isinstance(table_ref, (list, tuple)):
                resolved = table_ref[idx]
            else:
                resolved = table_ref
            scope = receipt
            if lanes:
                image = pair["artifact"]
                art = ctx.artifact(sid, image["artifact_id"], image["sha256"], db)
                sidecar = pair.get("sidecar")
                sidecar_path = (
                    ctx.artifact(sid, sidecar["artifact_id"], sidecar["sha256"], db)[
                        "path"
                    ]
                    if isinstance(sidecar, dict) and "artifact_id" in sidecar
                    else None
                )
                scope = figure_receipt_scope(
                    receipt,
                    lanes,
                    run_root,
                    art["path"],
                    sidecar_path=sidecar_path,
                    pair=pair,
                )
            pairs.append(_figure_pair(ctx, db, scope, pair, resolved))
        except (
            KeyError,
            ValueError,
            TypeError,
            StopIteration,
            OSError,
            pa.ArrowException,
        ):
            pairs.append({})  # Unverifiable rendering is itself a veto.
    return pairs


def matrix_units(ctx, db, plan, matrices):
    """Read the actual donor and arm mapping and library sizes from the bound assay."""
    import h5py

    from devbench.core.expression_io import BackedExpression

    from .intake import verify_artifact_file

    design = plan.get("review_design", {})
    if len(matrices) != 1 or not design.get("contrast"):
        return set(), None
    ref, detail = matrices[0]
    unit = design["biological_unit"]
    if ref["format"] != "h5ad" or unit.casefold() not in {
        "donor",
        "donor_id",
        "subject",
        "subject_id",
        "animal_id",
        "individual",
    }:
        return set(), None
    record = ctx.artifact(plan["session_id"], ref["artifact_id"], ref["sha256"], db)
    with (
        verify_artifact_file(ctx, record, allow_private=ctx.offline_only) as stream,
        h5py.File(stream, "r") as file,
    ):
        matrix = BackedExpression(file, None)
        factor = design["contrast"]["factor"]
        if unit not in matrix.obs or factor not in matrix.obs:
            return set(), None
        if matrix.obs[[unit, factor]].isna().any().any():
            return set(), None
        layout = matrix.obs[[unit, factor]].astype(str).copy()
        layout["depth"] = np.concatenate(
            [
                np.asarray(block.X.sum(axis=1)).ravel()
                for block in matrix.iter_rows(block_rows=256, max_bytes=16 << 20)
            ]
        )
        effective = native_profile_mask(matrix, plan)
        if effective is not None:
            layout = layout.loc[effective]
        depths = (
            layout.groupby([unit, factor], observed=True)["depth"].sum().reset_index()
        )
        medians = depths.groupby(factor, observed=True)["depth"].median()
        arms = [design["contrast"][k] for k in ("numerator", "denominator")]
        if not set(arms) <= set(medians.index):
            return set(), None
        arm_depths = medians.loc[arms]
        ratio = (
            float(arm_depths.max() / arm_depths.min()) if arm_depths.min() > 0 else None
        )
        return set(layout[[unit, factor]].itertuples(index=False, name=None)), ratio


def executed_design(plan):
    """Normalize the actual Tier 1 solver arguments for comparison with its review."""
    kernel = plan.get("kernel") or {}
    params = kernel.get("parameters", {})
    from rna_kernels.scrna_pseudobulk_de import OPERATIONS, Parameters

    if kernel.get("kernel_id") in OPERATIONS:
        params = Parameters.model_validate(params).model_dump()
    unit = params.get("biological_unit_column", params.get("donor_key"))
    factor = params.get("condition_column", params.get("condition_key"))
    if (
        not unit
        or not factor
        or not params.get("numerator")
        or not params.get("denominator")
    ):
        return None
    if params.get("contrast_axis") == "population":
        factor = params.get("population_key")
    covariates = [
        *params.get("technical_factors", ()),
        *params.get("continuous_covariates", ()),
        *params.get("categorical_covariates", ()),
        *params.get("numeric_covariates", ()),
    ]
    terms = [factor, *covariates]
    if params.get("unit_design") == "paired_fixed":
        terms.append(unit)
    return (
        unit,
        {
            "factor": factor,
            "numerator": params["numerator"],
            "denominator": params["denominator"],
        },
        set(terms),
        covariates,
    )


def admitted_design(plan, units=()):
    executed = executed_design(plan)
    declared = plan.get("review_design") or {}
    if not executed or not declared:
        return False
    unit, contrast, terms, covariates = executed
    from rna_kernels.scrna_pseudobulk_de import OPERATIONS

    if plan["kernel"]["kernel_id"] in OPERATIONS and len(
        {r["unit_id"] for r in units}
    ) < len(units):
        terms.add(unit)
    formula, _, _ = _formula(declared["formula"])
    return (
        declared["biological_unit"] == unit
        and declared.get("contrast") == contrast
        and frozenset(tuple(t) for t in formula)
        == frozenset([(), *((t,) for t in terms)])
        and set(declared.get("batch_columns", ())) <= set(covariates)
        and not plan.get("graph_steps")
        and not plan.get("sweep_spec")
    )


def cohort_assay(plan, matrices):
    from devbench.analysis.falsification_probes import _assay

    assays = {
        _assay(d["provenance_declaration"]["assay"])
        for _, d in matrices
        if d.get("provenance_declaration", {}).get("assay")
    }
    kernel = (plan.get("kernel") or {}).get("kernel_id", "")
    if kernel.startswith(("scrna_", "snrna_")) and not assays:
        assays.add("snrnaseq" if kernel.startswith("snrna_") else "scrnaseq")
    if not assays or len(assays) != 1:
        return None
    assay = assays.pop()
    if assay not in {"scrnaseq", "snrnaseq", "pseudobulk", "p1", "bulk", "spatial"}:
        return None
    if kernel.startswith(("scrna_", "snrna_")) and assay not in {
        "scrnaseq",
        "snrnaseq",
        "pseudobulk",
        "p1",
    }:
        return None
    return assay if assay == _assay(plan.get("review_assay", "")) else None
