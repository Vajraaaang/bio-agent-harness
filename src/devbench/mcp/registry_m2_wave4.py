"""Freeze data ports and independently check M2 trajectory and signaling receipts."""

from importlib import import_module
from pathlib import Path

from devbench.core._files import read_bounded_file, read_bounded_json
from devbench.core._hashing import contract_json_bytes, decode_receipt_json
from devbench.engine.workflow_operations import OperationBlocked
from rna_kernels.m2_contract import WAVE4_AXES, WAVE4_KERNELS

from .plot_sidecars import verify_plot_sidecar

R1 = "count_1_raw_counts"
NORMALIZED = "size_factor_normalized"
SUMMARY = "derived_summary"
META = "metadata_only"
REFERENCE = "reference_only"


def ports(name):
    if name == "fit_donor_trajectory":
        return {"expression": (NORMALIZED, "h5ad"), "coordinates": (META, "csv")}
    if name == "rna_decoupler_consensus":
        return {"statistics": (SUMMARY, "parquet"), "reference": (REFERENCE, "json")}
    if name == "rna_scenic_plus":
        return {
            "expression": (NORMALIZED, "h5ad"),
            "accessibility": (NORMALIZED, "h5ad"),
            "reference": (REFERENCE, "json"),
        }
    if WAVE4_AXES[name] == "B9":
        matrix = (
            {"counts": (R1, "h5ad")}
            if name == "scrna_multinichenet"
            else {"expression": (NORMALIZED, "h5ad")}
        )
        return {**matrix, "reference": (REFERENCE, "json")}
    if WAVE4_AXES[name] == "B10":
        return {"expression": (R1, "h5ad"), "guides": (META, "json")}
    return {"expression": (R1, "h5ad")}


def wave4_kernels(cell_assays, images, scenic_images):
    from .registry import _BULK, Kernel

    kernels = {}
    for name, module in WAVE4_KERNELS.items():
        schema = import_module(module).PARAMETERS[name].model_json_schema()
        required = ports(name)
        schema["description"] = "Required artifact bindings: " + ", ".join(required)
        if name == "fit_donor_trajectory":
            schema["description"] += (
                ". The Gaussian spline uses normalized expression; exploratory "
                "tradeSeq requires a verified raw count matrix."
            )
        kernels[name] = Kernel(
            (WAVE4_AXES[name],),
            tuple(dict.fromkeys(rep for rep, _ in required.values())),
            schema,
            scenic_images if name == "rna_scenic_plus" else images,
            cell_assays | _BULK if name == "rna_decoupler_consensus" else cell_assays,
        )
    return kernels


def validate_wave4(name, bindings, params, purpose):
    required = ports(name)
    allowed = _trajectory_ports(name, bindings, params, purpose, required)
    if purpose == "confirmatory" and name not in {
        "fit_donor_trajectory",
        "scrna_sceptre",
    }:
        raise OperationBlocked("scientific_refusal")
    if required.keys() - bindings.keys() or bindings.keys() - allowed.keys():
        raise OperationBlocked("awaiting_information")
    for port, binding in bindings.items():
        rep, fmt = allowed[port]
        ref, detail = binding["ref"], binding["detail"]
        if (
            ref["representation_class"] != rep
            or detail.get("source_format", ref["format"]) != fmt
            or (rep == R1 and detail.get("count_1_verified") is not True)
            or detail.get("donor_conflict_halted")
            or (
                rep == R1
                and detail.get("species_scope")
                in {"integrated", "pooled", "unresolved"}
            )
        ):
            raise OperationBlocked("scientific_refusal")
    if name == "rna_decoupler_consensus" and not bindings["statistics"].get(
        "producer_step_id"
    ):
        raise OperationBlocked("input_scope_violation")


def _trajectory_binding_digest(record):
    return record.get("detail", {}).get("source_sha256") or record["ref"]["sha256"]


def _read_trajectory_binding(record):
    from hashlib import sha256

    data = read_bounded_file(Path(record["path"]), 65536)
    if sha256(data).hexdigest() != _trajectory_binding_digest(record):
        raise OperationBlocked("plan_identity_mismatch")
    return decode_receipt_json(data)


def verify_trajectory_evidence(ctx, db, sid, bindings):
    """An uploaded review must match a prospectively attested record in this lineage."""
    from devbench.core.trajectory_evidence import DonorTrajectoryEvidence
    from devbench.platform.thesis_workflow import _records, _verified_proof

    if not {"trajectory_evidence", "orthogonal_corroboration"} & bindings.keys():
        return
    expr = (
        bindings["expression"]["detail"].get("source_sha256")
        or bindings["expression"]["ref"]["sha256"]
    )
    coord = bindings.get("coordinates", {})
    coord_sha = coord.get("detail", {}).get("source_sha256") or coord.get(
        "ref", {}
    ).get("sha256")
    evidence = (
        DonorTrajectoryEvidence.model_validate(
            _read_trajectory_binding(bindings["trajectory_evidence"])
        )
        if "trajectory_evidence" in bindings
        else None
    )
    orthogonal = (
        _read_trajectory_binding(bindings["orthogonal_corroboration"])
        if "orthogonal_corroboration" in bindings
        else None
    )
    if "orthogonal_corroboration" in bindings and not isinstance(orthogonal, dict):
        raise OperationBlocked("scientific_refusal")
    for row in _records(db, sid):
        proof, _ = _verified_proof(row)
        retained = proof.trajectory_evidence
        if (
            retained is None
            or expr
            not in {
                retained.normalized_expression_sha256,
                retained.original_counts_sha256,
            }
            or (coord_sha is not None and retained.coordinates_sha256 != coord_sha)
        ):
            continue
        if evidence is not None and retained != evidence:
            continue
        if orthogonal is not None and (
            orthogonal.get("kind")
            not in {"lineage_tracing", "experimental_time_series", "metabolic_labeling"}
            or orthogonal.get("expression_sha256") != expr
            or orthogonal.get("coordinates_sha256") != coord_sha
            or retained.independence_basis != "orthogonal_assay"
            or _trajectory_binding_digest(bindings["orthogonal_corroboration"])
            != retained.independence_receipt_sha256
        ):
            continue
        from devbench.platform.thesis_aims import ThesisAimLifecycle

        aims = ThesisAimLifecycle(ctx.authority.ledger, sid)
        try:
            current = aims.require_step_basis(
                {proof.aim.basis_id: {"sha256": proof.aim.basis_sha256}},
                input_sha256s={
                    expr,
                    retained.coordinates_sha256,
                    retained.specification_sha256,
                },
                confirmatory_fit=True,
                connection=db,
                hypotheses_sha256=retained.hypotheses_sha256(),
            )
        except OperationBlocked:
            continue
        if current == (proof.aim,):
            return
    raise OperationBlocked("scientific_refusal")


def verify_wave4(name, result, request, files):
    from rna_kernels.scrna_trajectories import uses_velocity_axis

    if result.get("status") in {"runtime_unavailable", "unavailable"}:
        raise OperationBlocked("runtime_prerequisite_missing")
    expected = (
        import_module(WAVE4_KERNELS[name])
        .PARAMETERS[name]
        .model_validate_json(contract_json_bytes(request["parameters"]))
        .model_dump(mode="json")
    )
    if (
        result.get("status") != "completed"
        or result.get("clinical_release_allowed") is not False
        or result.get("claim_tier") != "L1_execution_verified"
        or result.get("calibration_status") != "uncalibrated_L1"
    ):
        raise OperationBlocked("scientific_refusal")
    if (
        set(files) != {"result", "plot_sidecar"}
        or result.get("operation") != name
        or result.get("parameters") != expected
        or result.get("input_sha256")
        != {p: b["sha256"] for p, b in request["inputs"].items()}
    ):
        raise OperationBlocked("plan_identity_mismatch")
    sidepath = files["plot_sidecar"]["path"]
    verify_plot_sidecar(sidepath, "json")
    side = read_bounded_json(sidepath, 4 * 1024**2)
    _verify_plot_contract(name, result, side)
    rows = result.get("rows")
    if (
        not isinstance(rows, list)
        or not rows
        or side["rows"] != [[r[c] for c in side["columns"]] for r in rows[:4096]]
    ):
        raise OperationBlocked("plan_identity_mismatch")
    _verify_rows(name, result, side)
    if WAVE4_AXES[name] == "B6":
        inherited = request.get("velocity_derived") or uses_velocity_axis(
            name, expected
        )
        if inherited and result.get("velocity_derived") is not True:
            raise OperationBlocked("scientific_refusal")
        if (
            result.get("velocity_derived")
            and "orthogonal_corroboration" not in request["inputs"]
        ):
            if (
                result.get("evidence_ceiling") != "E2"
                or result.get("epistemic_purpose") != "exploratory"
                or result.get("velocity_corroboration_status")
                != "uncorroborated_exploratory_only"
                or request["epistemic_purpose"] != "exploratory"
            ):
                raise OperationBlocked("scientific_refusal")


def _verify_probabilities(name, rows):
    from collections import defaultdict
    from math import isclose

    from scipy.stats import false_discovery_control

    families = defaultdict(list)
    for row in rows:
        p = row.get("p_value", row.get("p"))
        q = row.get("q_value", row.get("q"))
        if (p is None) != (q is None) or (
            p is not None
            and not (
                type(p) in (int, float) and type(q) in (int, float) and 0 <= p <= q <= 1
            )
        ):
            raise OperationBlocked("scientific_refusal")
        if name == "rna_decoupler_consensus" or (
            "test" in row and WAVE4_AXES[name] == "B6"
        ):
            families[row.get("test")].append((p, q))
    for family in families.values():
        wanted = false_discovery_control([1.0 if p is None else p for p, _ in family])
        if any(
            q is not None and not isclose(q, v, abs_tol=1e-14, rel_tol=1e-13)
            for (_, q), v in zip(family, wanted, strict=True)
        ):
            raise OperationBlocked("scientific_refusal")


def _verify_rows(name, result, side):
    rows = result["rows"]
    _verify_probabilities(name, rows)
    if name in {"scrna_palantir", "scrna_cellrank2"}:
        if any(not 0 <= r["mean"] <= 1 for r in rows):
            raise OperationBlocked("scientific_refusal")
    if WAVE4_AXES[name] in {"B5", "B9"} and result.get("causal") is not False:
        raise OperationBlocked("scientific_refusal")
    if name == "scrna_ccc_liana":
        if any(
            not 2 <= r["donors_observed"] <= side["donor_count"]
            or not 0 <= r["score"] <= 1
            or not 0 <= r["specificity_rank"] <= 1
            for r in rows
        ):
            raise OperationBlocked("scientific_refusal")
    if WAVE4_AXES[name] == "B6" and side["donor_count"] != result.get("donor_count"):
        raise OperationBlocked("plan_identity_mismatch")


def _trajectory_ports(name, bindings, params, purpose, required):
    from rna_kernels.scrna_trajectories import uses_velocity_axis

    raw_tradeseq = (
        name == "fit_donor_trajectory"
        and params.get("specification", {}).get("method") == "tradeSeq"
    )
    if raw_tradeseq:
        required["expression"] = (R1, "h5ad")
        if purpose == "confirmatory":
            raise OperationBlocked("scientific_refusal")
    allowed = dict(required)
    if WAVE4_AXES[name] == "B6":
        allowed.update(
            coordinates=(META, "csv"), orthogonal_corroboration=(SUMMARY, "json")
        )
        if name == "fit_donor_trajectory":
            allowed["trajectory_evidence"] = (SUMMARY, "json")
        velocity = uses_velocity_axis(name, params) or any(
            b["detail"].get("velocity_derived") for b in bindings.values()
        )
        if (
            velocity
            and purpose != "exploratory"
            and "orthogonal_corroboration" not in bindings
        ):
            raise OperationBlocked("scientific_refusal")
        spec = params.get("specification", {})
        if name == "fit_donor_trajectory" and (
            (spec.get("intent") == "confirmatory") != (purpose == "confirmatory")
            or (
                purpose == "confirmatory"
                and (
                    spec.get("axis_selection") != "independent"
                    or "trajectory_evidence" not in bindings
                )
            )
        ):
            raise OperationBlocked("scientific_refusal")
    return allowed


def bind_wave4_evidence(ctx, plan, bindings, stage, request):
    from ._sources import canonical

    name = request["operation"]
    if WAVE4_AXES[name] == "B6":
        ctx.authority.daemon_read(
            lambda db: verify_trajectory_evidence(ctx, db, plan["session_id"], bindings)
        )
        request["velocity_derived"] = any(
            b["detail"].get("velocity_derived") for b in bindings.values()
        )
    if name == "rna_decoupler_consensus":
        from .registry_execution import _canonical_universe, _write

        binding = bindings["statistics"]
        universe = _canonical_universe(
            ctx,
            plan["session_id"],
            binding,
            {"tested_step_id": binding["producer_step_id"], "foreground_q_max": 0},
        )
        filename = "tested_universe.json"
        sha = _write(
            stage / "inputs" / filename, canonical(universe.model_dump(mode="json"))
        )
        request["inputs"]["tested_universe"] = {"filename": filename, "sha256": sha}


def verify_wave4_outcome(name, result, request, files):
    limits = []

    verify_wave4(name, result, request, files)
    if WAVE4_AXES[name] == "B6" and result.get("velocity_derived") is True:
        for spec in files.values():
            spec["velocity_derived"] = True
            spec["exploratory_ceiling"] = result.get("evidence_ceiling") == "E2"
    if name == "scrna_sceptre":
        for spec in files.values():
            spec["exploratory_ceiling"] = result["e5_promoted"] is False
            spec["failed_ntc_calibration"] = (
                result["ntc_calibration_status"] != "calibrated"
            )
    if name == "scrna_sceptre" and result["ntc_calibration_status"] != "calibrated":
        limits.append(
            "Non-targeting controls failed calibration. Results are exploratory."
        )
    limits.append("The receipt verifies execution in the frozen runtime (L1).")
    return limits


# Required quantitative and grouping axes for the bounded public projections.
_PLOT_COLUMNS = {
    "scrna_cellrank2": ("donor", "fate", "mean"),
    "scrna_palantir": ("donor", "fate", "mean"),
    "rna_decoupler_consensus": ("source", "score", "q_value"),
    "rna_scenic_plus": ("tf", "region", "gene", "score"),
    "scrna_ccc_liana": (
        "sender",
        "receiver",
        "ligand_complex",
        "receptor_complex",
        "score",
    ),
    "scrna_multinichenet": (
        "sender",
        "receiver",
        "ligand",
        "receptor",
        "target",
        "score",
    ),
    "scrna_mixscape": ("donor", "target", "classification", "count"),
    "scrna_cinema_ot": ("donor", "target", "gene", "effect"),
    "scrna_sceptre": ("role", "guide_target", "gene", "effect", "p_value", "q_value"),
}


def _expected_labels(name, params):
    labels = {
        "scrna_cellrank2": ("Fate", "Mean fate probability within donor"),
        "scrna_palantir": ("Fate", "Mean fate probability within donor"),
        "rna_decoupler_consensus": ("Regulatory source", "Consensus activity"),
        "rna_scenic_plus": ("Regulatory source", "Region-gene importance"),
        "scrna_ccc_liana": ("Sender–receiver interaction", "Median magnitude rank"),
        "scrna_multinichenet": (
            "Sender–receiver interaction",
            "MultiNicheNet prioritization",
        ),
    }
    if name == "fit_donor_trajectory":
        return (
            "Gene",
            "BH-adjusted cell-level probability"
            if params["specification"]["method"] == "tradeSeq"
            else "Donor curve contrast",
        )
    if WAVE4_AXES[name] == "B10":
        return "Perturbation", "Fitted measure"
    return labels.get(name, ("Tested feature or lineage", "BH-adjusted probability"))


def _verify_plot_contract(name, result, side):
    xlabel, ylabel = _expected_labels(name, result["parameters"])

    expected = _PLOT_COLUMNS.get(name, ("tested_id", "test", "p_value", "q_value"))
    if (
        name == "fit_donor_trajectory"
        and result["parameters"]["specification"]["method"] != "tradeSeq"
    ):
        expected = ("gene_id", "effect", "endpoint_delta", "p", "q")
    if (
        tuple(side["columns"]) != expected
        or result.get("sample_count") != side["sample_count"]
        or result.get("donor_count") != side["donor_count"]
        or side["axis_labels"] != {"x": xlabel, "y": ylabel}
        or result.get("plot_axis_labels") != side["axis_labels"]
        or not side["transformations"]
        or result.get("plot_transformations") != side["transformations"]
    ):
        raise OperationBlocked("plan_identity_mismatch")
