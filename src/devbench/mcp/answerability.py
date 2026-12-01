"""Evaluate registered measurements and biological-unit designs."""

from __future__ import annotations

import re
from typing import get_args

import numpy as np
import pandas as pd
import patsy

from devbench.core.rna_answerability import Assay, EntryPoint
from devbench.engine.workflow_operations import OperationBlocked

from ._sources import QUOTA, check_time, deadline
from .intake import verify_artifact_identity
from .query import authorized_artifact, table_source

_DESIGN_AXES = {"B1", "B3", "B4", "B6", "B8", "B9", "B10", "B11", "B12"}
_TECHNICAL = {
    "barcode",
    "cell_id",
    "cell",
    "library",
    "library_id",
    "capture",
    "capture_id",
    "observation_id",
    "sample",
    "sample_id",
    "replicate",
    "replicate_id",
}
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_MAX_UNITS = 20_000
_MAX_TERMS = 128


def _formula(formula):
    # Patsy's grammar parses signs, interactions and nesting. Only LookupFactor
    # objects reach dmatrix, so no Python expression or user function is evaluated.
    model = patsy.ModelDesc.from_formula(formula)
    if model.lhs_termlist or not model.rhs_termlist or len(model.rhs_termlist) > 32:
        raise ValueError("Expected a bounded one-sided design formula")
    terms = []
    names = []
    categorical = set()
    for term in model.rhs_termlist:
        members = []
        for factor in term.factors:
            token = factor.name()
            wrapped = re.fullmatch(r"C\(([a-zA-Z_]\w*)\)", token)
            name = wrapped.group(1) if wrapped else token
            if not _IDENTIFIER.fullmatch(name):
                raise ValueError("Use named metadata factors in design formulas")
            if wrapped:
                categorical.add(name)
            names.append(name)
            members.append(name)
        terms.append(members)
    return terms, list(dict.fromkeys(names)), categorical


def _consistent_parents(parent_maps, row, unit):
    for key, parents in parent_maps.items():
        if parents.setdefault(row[key], row[unit]) != row[unit]:
            return False
        if len(parents) > _MAX_UNITS * 8:
            raise OperationBlocked(QUOTA)
    return True


def _design_frame(
    ctx, sid, design, names, until, *, artifact=None, observation_ids=None
):
    internal = artifact is not None
    if artifact is None:
        artifact = authorized_artifact(ctx, sid, design["metadata_artifact_id"])
    unit = design["biological_unit"]
    sample_columns = [
        c for c in (design.get("capture_column"), design.get("specimen_column")) if c
    ]
    groups = design.get("batch_columns", [])
    columns = list(dict.fromkeys([unit, *names, *groups, *sample_columns]))
    annotated = artifact["ref"]["format"] in {"h5ad", "h5mu", "spatialdata_zarr"}
    slot = "obs" if annotated else "default"
    units = set()
    parent_maps = {name: {} for name in sample_columns}
    with table_source(ctx, artifact, slot, until, local_offline=internal) as source:
        if observation_ids is not None:
            columns = list(dict.fromkeys([source.fields[0], *columns]))
        if set(columns) - set(source.fields):
            return None, "Declared design columns are missing.", artifact
        for i, values in enumerate(source.rows(columns)):
            if i % 512 == 0:
                check_time(until)
            row = dict(zip(columns, values, strict=True))
            if (
                observation_ids is not None
                and str(row[source.fields[0]]) not in observation_ids
            ):
                continue
            if any(v is None or v == "" for v in values):
                return None, "Missing values prevent a complete design.", artifact
            if not _consistent_parents(parent_maps, row, unit):
                return (
                    None,
                    "The specimen or capture maps to conflicting biological units.",
                    artifact,
                )
            units.add(tuple(row[n] for n in dict.fromkeys([unit, *names, *groups])))
            if len(units) > _MAX_UNITS:
                raise OperationBlocked(QUOTA)
    keys = list(dict.fromkeys([unit, *names, *groups]))
    frame = pd.DataFrame.from_records(sorted(units, key=str), columns=keys)
    return frame, None, artifact


def _make_matrix(terms, frame, categorical):
    levels = {}
    for name in frame:
        if name in categorical:
            levels[name] = frame[name].nunique()
        else:
            numeric = pd.to_numeric(frame[name], errors="coerce")
            if numeric.notna().all():
                frame[name] = numeric
                levels[name] = 1
            else:
                categorical.add(name)
                levels[name] = frame[name].nunique()
    # Reject excessive expansion before allocating a one-hot matrix.
    if (
        sum(
            int(np.prod([levels[name] for name in term], dtype=object))
            for term in terms
        )
        > _MAX_TERMS
    ):
        raise OperationBlocked(QUOTA)
    model = patsy.ModelDesc(
        [],
        [
            patsy.Term(
                [
                    patsy.LookupFactor(n, force_categorical=n in categorical)
                    for n in term
                ]
            )
            for term in terms
        ],
    )
    return patsy.dmatrix(model, frame, NA_action="raise", return_type="dataframe")


def _contrast_checks(design, frame, formula_names):
    contrast = design.get("contrast")
    if not contrast:
        return {}, None
    factor = contrast["factor"]
    if factor not in formula_names:
        return {}, "The contrast factor is absent from the fitting formula."
    groups = frame.assign(_group=frame[factor].map(str)).groupby(
        "_group", observed=True
    )
    by_group = {
        str(k): int(n) for k, n in groups[design["biological_unit"]].nunique().items()
    }
    arms = [contrast["numerator"], contrast["denominator"]]
    if len(set(arms)) != 2 or not set(arms) <= by_group.keys():
        return by_group, "The requested contrast levels are absent or identical."
    if min(by_group[k] for k in arms) < 2:
        return by_group, "The contrast lacks independent biological replication."
    unit = design["biological_unit"]
    if frame.groupby(unit).size().max() > 1 and unit not in formula_names:
        return by_group, "Repeated biological units require a within-unit design."
    return by_group, None


def _diagnostics(ctx, sid, design, until):
    terms, names, categorical = _formula(design["formula"])
    frame, problem, artifact = _design_frame(ctx, sid, design, names, until)
    if problem or frame is None or frame.empty:
        return None, problem or "The design table is empty.", []
    contrast = design.get("contrast") or {}
    unit = design["biological_unit"]
    categorical.update([unit, *design.get("batch_columns", [])])
    if contrast:
        categorical.add(contrast["factor"])
    counts, reason = _contrast_checks(design, frame, names)
    # Declared nuisance variables remain in the diagnostic even when an input
    # formula omits them; dropping a confounded batch cannot identify an effect.
    assessed = [
        *terms,
        *([b] for b in design.get("batch_columns", []) if b not in names),
    ]
    design_matrix = _make_matrix(assessed, frame.copy(), categorical)
    columns = design_matrix.shape[1]
    rank = int(np.linalg.matrix_rank(np.asarray(design_matrix)))
    residual = int(len(frame) - rank)
    diagnostics = {
        "full_rank": rank == columns,
        "rank": rank,
        "columns": columns,
        "residual_df": residual,
        "biological_units_per_group": counts,
        "confounded_terms": list(
            dict.fromkeys([*names, *design.get("batch_columns", [])])
        )
        if rank < columns
        else [],
    }
    if not diagnostics["full_rank"] or residual <= 0:
        reason = "The design is rank deficient or lacks residual degrees of freedom."
    missing = []
    provenance = artifact["detail"].get("provenance_declaration", {})
    declared = (provenance.get("biological_unit") or "").strip().casefold()
    source_unit = declared.removesuffix("_id")
    if not design.get(
        "forensics_verified"
    ) or source_unit != unit.casefold().removesuffix("_id"):
        missing.append(
            "Independent biological-unit identities and their source declaration."
        )
    if unit.casefold() in _TECHNICAL:
        missing.append(
            "A verified donor, subject, animal, or independent biological-unit key."
        )
    return diagnostics, reason, missing


def _recommendations(ctx, args, axis, records):
    from .registry import list_kernels_and_methods

    filters = {
        "session_id": args.get("session_id"),
        "axis_b_class": axis,
        "assay": args["assay"],
        "lane": "tier1_curated",
        "kernel_ids": args.get("candidate_kernels") or None,
    }
    from .registry_m4_bulk import splice_measurements_present

    representations = {r["ref"]["representation_class"] for r in records}
    if not any(r["detail"].get("count_1_verified") for r in records):
        representations -= {"count_1_raw_counts", "aggregated_unit_counts"}
    result = []
    for kernel in list_kernels_and_methods(ctx, filters)["kernels"]:
        if kernel["kernel_id"] == "bulk_splicing" and not splice_measurements_present(
            records
        ):
            continue
        from .registry_m4_spatial import NAMES

        if kernel["kernel_id"] in NAMES and not any(
            r["detail"].get("spatialdata", {}).get("masks") for r in records
        ):
            continue
        if kernel["kernel_id"] == "spatial_deconvolution" and not any(
            r["detail"].get("source_format") == "h5ad"
            and r["detail"].get("count_1_verified")
            and "cell_type" in r["detail"]["axes"]["obs_columns"]
            for r in records
        ):
            continue
        needs = kernel["required_representations"]
        assumptions = [f"Required representation: {n}." for n in needs]
        if needs and not set(needs) <= representations:
            continue
        result.append(
            {
                "kernel_id": kernel["kernel_id"],
                "assumptions": assumptions,
                "runtime_ready": kernel["runtime_ready"],
                "calibration_status": kernel["calibration_status"],
            }
        )
    return result


def _inputs(ctx, args):
    sid = args.get("session_id")
    if sid:
        ctx.session(sid)
        ctx.require_public(sid)
    design = args.get("design")
    records = []
    if (args.get("artifact_ids") or design) and not sid:
        raise OperationBlocked("input_scope_violation")
    ids = list(args.get("artifact_ids", []))
    if design and design["metadata_artifact_id"] not in ids:
        ids.append(design["metadata_artifact_id"])
    for aid in ids:
        record = authorized_artifact(ctx, sid, aid)
        verify_artifact_identity(ctx, record)
        records.append(record)
    return records


def _conflicted_design(design, axis, records):
    return (design or axis in _DESIGN_AXES) and any(
        record["detail"].get("donor_conflict_halted")
        or (
            record["ref"]["representation_class"] == "count_1_raw_counts"
            and record["detail"]
            .get("count_1_forensics", {})
            .get("suspected_transformed")
        )
        for record in records
    )


def _answerability_status(problem, missing, axis):
    if problem:
        status, reason = "refused", problem
    elif missing:
        status, reason = (
            "awaiting_information",
            "Additional evidence is required for this question.",
        )
    elif axis == "B_OPEN":
        status, reason = (
            "tier2_exploratory_only",
            "The open question requires a governed exploratory plan.",
        )
    else:
        status, reason = (
            "ready",
            "The registered measurements, design and runtime support this analysis.",
        )
    return status, reason


def _missing_spatial_measurements(args, records):
    if args["assay"] != "spatial_transcriptomics":
        return
    measurements = set(args.get("required_measurements", ()))
    details = [record["detail"] for record in records]
    if "gene_counts" in measurements and not any(
        detail.get("count_1_verified")
        and (detail.get("spatialdata") or {}).get("count_table")
        for detail in details
    ):
        yield "Raw spot-by-gene count matrix keyed by spot_id."
    if "spatial_coordinates" in measurements and not any(
        (detail.get("spatialdata") or {}).get("frames")
        or {"spot_id", "section_id", "x", "y"}
        <= set((detail.get("axes") or {}).get("obs_columns", ()))
        for detail in details
    ):
        yield "Section-aware spot x/y coordinates keyed by spot_id."


def _exploratory_route(records):
    if not records:
        return {
            "epistemic_state": "E2",
            "scope": "exploratory",
            "registration_required": True,
            "inferential_statistics_withheld": True,
            "p_value": None,
            "q_value": None,
            "next_step": (
                "Register public/synthetic inputs with register_investigation_input "
                "(E1) using their truthful representation_class (e.g. "
                "size_factor_normalized or derived_summary when COUNT-1 raw counts "
                "are absent), then run a governed E2 exploratory plan via "
                "freeze_analysis_plan(plan_kind='tier2_exploratory_code', "
                "epistemic_purpose='exploratory') with inferential p_value/q_value "
                "withheld."
            ),
        }
    return {
        "epistemic_state": "E2",
        "scope": "exploratory",
        "registration_required": False,
        "inferential_statistics_withheld": True,
        "p_value": None,
        "q_value": None,
        "next_step": (
            "Proceed on the registered inputs via list_kernels_and_methods("
            "lane='tier2_exploratory') and freeze_analysis_plan("
            "plan_kind='tier2_exploratory_code', epistemic_purpose='exploratory'), "
            "emitting a verified plot_sidecar.json for ledger-bound figures with "
            "inferential p_value/q_value withheld."
        ),
    }


def _assess_scope(
    ctx, args, records, diagnostics, problem, missing, *, invalid_declaration=False
):
    from devbench.engine.epistemic_graph import calibrated_abstention
    from devbench.platform.plugin_jobs import digest

    scope = args.get("requested_scope", "confirmatory")
    if problem in {
        "Declared design columns are missing.",
        "Missing values prevent a complete design.",
        "The design table is empty.",
    }:
        missing.append(problem)
        problem = None
    closed = args.get("inventory_complete") is True
    roles = {r["detail"].get("input", {}).get("investigation_role") for r in records}
    genotypes_missing = False
    if (
        "genotypes" in args.get("required_measurements", ())
        and "genotype_panel" not in roles
    ):
        genotypes_missing = True
        registered = ctx.authority.daemon_read(
            lambda db: db.execute(
                "SELECT 1 FROM investigation_inputs WHERE lineage_id=? "
                "AND investigation_role='genotype_panel' LIMIT 1",
                (args.get("session_id"),),
            ).fetchone()
        )
        if closed and records and not registered:
            problem = (
                "The registered cohort has no genotype measurements for this analysis."
            )
        else:
            missing.append("Genotype panel or verification of its availability.")
    if args.get("candidate_kernels") == ["bulk_splicing"]:
        from .registry_m4_bulk import splice_measurements_present

        if not splice_measurements_present(records):
            missing.append("missing_splicing_measurements")
    from .registry_m4_spatial import comparative_design_error

    problem = problem or comparative_design_error(args, records)
    count = (diagnostics or {}).get("biological_units_per_group") or {}
    small = bool(
        count
        and (
            sum(count.values()) <= 2
            or args.get("requested_scope") == "exploratory"
            and min(count.values()) <= 2
        )
    )
    descriptive = any(r["ref"]["kind"] == "expression_matrix" for r in records)
    limited = bool(records) and (
        small or args.get("label_origin") == "unsplit_post_clustering"
    )
    if limited and not problem:
        problem = "Replicate count or label selection precludes confirmatory inference."
    if not (missing or problem):
        return None, None
    missing_physical = (
        genotypes_missing
        or "missing_splicing_measurements" in missing
        or bool(list(_missing_spatial_measurements(args, records)))
    )
    if records:
        exploratory_valid = (
            descriptive
            and not invalid_declaration
            and not _conflicted_design(True, None, records)
            and not missing_physical
        )
        allow_provisional = True
    else:
        exploratory_valid = (
            not problem and not invalid_declaration and not missing_physical
        )
        allow_provisional = False
    proof = digest(
        {
            "artifacts": [r["ref"]["sha256"] for r in records],
            "design": args.get("design"),
            "diagnostics": diagnostics,
            "problem": problem,
            "missing": missing,
            "requested_scope": scope,
            "required_measurements": args.get("required_measurements", []),
            "inventory_complete": closed,
            "label_origin": args.get("label_origin"),
        }
    )
    issue = {
        "scope": scope,
        "hard": True,
        "irrecoverable": bool(problem),
        "evidence_sha256": proof,
        "reason": problem or missing[0],
    }
    assessment = calibrated_abstention(
        requested_scope=scope,
        blockers=[issue],
        inspected=True,
        exploratory_valid=exploratory_valid,
        diagnostic_valid=descriptive,
        exploratory_route=_exploratory_route(records) if exploratory_valid else None,
        allow_provisional=allow_provisional,
    )
    assessment["evidence_sha256"] = proof
    if problem:
        assessment.update(
            refusal_code="requested_inference_unidentifiable",
            experimental_remediation=(
                "Collect the missing measurement, independent units, "
                "or independently assigned labels for the contrast."
            ),
        )
    else:
        assessment.update(missing_fields=list(missing), unblocking_action=missing[0])
    return problem, assessment


def _status_with_exploratory_plan_b(problem, missing, axis, assessment):
    status, reason = _answerability_status(problem, missing, axis)
    if assessment and assessment["disposition"] == "provisional_exploratory":
        return (
            "tier2_exploratory_only",
            "Descriptive exploration is available; inferential statistics withheld.",
            "E2",
        )
    if assessment and assessment.get("exploratory_status") == "eligible":
        if status == "awaiting_information":
            reason = (
                "Confirmatory inference requires additional evidence; E2 "
                "descriptive/exploratory analysis (with inferential "
                "p_value/q_value withheld) is eligible inside DevHarness."
            )
        elif status == "refused":
            reason = (
                f"{reason} Descriptive E2 exploration (with inferential "
                "p_value/q_value withheld) remains eligible inside DevHarness."
            )
    return status, reason, "E_ABSTAIN" if problem else "E0"


def check_answerability(ctx, args):
    until = deadline()
    sid = args.get("session_id")
    design = args.get("design")
    axis = args.get("axis_b_class") or "B_OPEN"
    records = _inputs(ctx, args)
    modality = _open_modality(ctx, args, records)
    if modality is not None:
        return modality
    missing = list(_missing_spatial_measurements(args, records))
    invalid_declaration = False
    if args["assay"] not in {*get_args(Assay), "open", "custom"}:
        invalid_declaration = True
        missing.append("A supported assay or an explicit open/custom assay.")
    if args["entry_point"] not in {*get_args(EntryPoint), "open", "custom"}:
        invalid_declaration = True
        missing.append(
            "A supported entry point or an explicit open/custom entry point."
        )
    diagnostics = problem = None
    if design:
        diagnostics, problem, needed = _diagnostics(ctx, sid, design, until)
        missing.extend(needed)
    elif axis in _DESIGN_AXES:
        missing.append("A biological-unit design and estimable contrast.")
    if _conflicted_design(design, axis, records):
        problem = (
            "Unresolved donor or count-provenance conflict prevents "
            "biological-unit inference."
        )
    from .benchmark import method_assessments

    assessments = method_assessments(ctx, args, records, diagnostics)
    kernels = _recommendations(ctx, args, axis, records)
    if axis != "B_OPEN" and not records:
        missing.append("Registered measurement artifacts for the specified question.")
    if axis != "B_OPEN" and not any(k["runtime_ready"] for k in kernels):
        missing.append(
            "A compatible kernel, verified input representation and available runtime."
        )
        normalized_pre_e1 = (
            not records and args["entry_point"] == "normalized_expression"
        )
        unverified_counts_post_e1 = any(
            r["ref"]["kind"] == "expression_matrix" for r in records
        ) and not any(r["detail"].get("count_1_verified") for r in records)
        if axis in _DESIGN_AXES and (normalized_pre_e1 or unverified_counts_post_e1):
            missing.append(
                "Verified COUNT-1 raw-count provenance for count-based "
                "confirmatory inference."
            )
    problem, assessment = _assess_scope(
        ctx,
        args,
        records,
        diagnostics,
        problem,
        missing,
        invalid_declaration=invalid_declaration,
    )
    status, reason, epistemic_state = _status_with_exploratory_plan_b(
        problem, missing, axis, assessment
    )
    ctx.require_public(sid)
    return {
        "status": status,
        "reason": reason,
        "epistemic_state": epistemic_state,
        "assessment": assessment,
        "axis_b_class": axis,
        "design_diagnostics": diagnostics,
        "missing_evidence": missing,
        "recommended_kernels": kernels,
        "method_assessments": assessments,
    }


def _open_modality(ctx, args, records):
    from devbench.core.rna_answerability import (
        EXPLORATORY_A3_MODALITIES,
        AnswerabilityRequest,
        AttestedMeasurement,
        assess_answerability,
    )

    question = args.get("question_id") or args["question_text"].strip()
    if question not in EXPLORATORY_A3_MODALITIES:
        return None
    measurements = []
    for record in records:
        detail = record["detail"]
        ref = record["ref"]
        slots = list(detail.get("physical_assay_primitives", []))
        if detail.get("count_1_verified") and detail.get("contains_expression_matrix"):
            slots.append("gene_counts")
        for slot in slots:
            measurements.append(
                AttestedMeasurement(
                    kind=slot,
                    artifact_sha256=detail["source_sha256"],
                    receipt_sha256=ref["sha256"],
                    slot=slot,
                    representation_class=ref["representation_class"],
                )
            )
    decision = assess_answerability(
        AnswerabilityRequest(
            question=question,
            assay=args["assay"],
            entry_point=args["entry_point"],
            axis_b_class="B_OPEN",
        ),
        measurements=tuple(measurements),
    )
    ctx.require_public(args.get("session_id"))
    ok = decision.status == "tier2_exploratory_only"
    return {
        "status": decision.status,
        "reason": decision.reason,
        "epistemic_state": "E2" if ok else "E_ABSTAIN",
        "axis_b_class": "B_OPEN",
        "claim_tier_ceiling": decision.claim_tier_ceiling or "none",
        "route_disposition": decision.route_disposition or "deferred_post_m4",
        "missing_evidence": [
            " or ".join(group) for group in decision.missing_measurements
        ],
        "assessment": None,
        "design_diagnostics": None,
        "method_assessments": [],
        "recommended_kernels": [],
    }
