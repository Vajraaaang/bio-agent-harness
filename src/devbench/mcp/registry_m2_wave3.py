"""Bind the M2 differential state and abundance methods to reviewed data ports."""

from importlib import import_module

from devbench.core._files import read_bounded_json
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp.plot_sidecars import verify_plot_sidecar
from rna_kernels.m2_contract import WAVE3_AXES, WAVE3_KERNELS, wave3_purpose_allowed

R1 = "count_1_raw_counts"
R4 = "integrated_latent_or_graph"
SUMMARY = "derived_summary"


def ports(name):
    if name in {"scrna_sccoda", "scrna_propeller"}:
        return {"composition": (SUMMARY, "json")}
    if name == "scrna_milo_da":
        return {"embedding": (R4, "h5ad")}
    if name == "scrna_milode":
        return {"embedding": (R4, "h5ad"), "expression": (R1, "h5ad")}
    return {"expression": (R1, "h5ad")}


def wave3_kernels(cell_assays, images, paired_pseudobulk_images=frozenset()):
    from .registry import Kernel

    kernels = {}
    for name, module in WAVE3_KERNELS.items():
        model = import_module(module).PARAMETERS[name]
        schema = model.model_json_schema()
        if name == "scrna_sccoda":
            # Expose both names accepted by the model at the MCP validation layer.
            schema["properties"]["chains"] = dict(schema["properties"]["num_chains"])
            schema["not"] = {"required": ["chains", "num_chains"]}
        kernels[name] = Kernel(
            (WAVE3_AXES[name],),
            tuple(rep for rep, _ in ports(name).values()),
            schema,
            images | paired_pseudobulk_images
            if name == "scrna_pseudobulk_dreamlet"
            else images,
            cell_assays,
        )
    return kernels


def validate_wave3(name, bindings, params, purpose):
    required = ports(name)
    if required.keys() != bindings.keys():
        raise OperationBlocked("awaiting_information")
    # These implementations have no independent, regime-matched L2 receipt.
    if not wave3_purpose_allowed(name, params, purpose):
        raise OperationBlocked("scientific_refusal")
    for port, (rep, fmt) in required.items():
        ref, detail = bindings[port]["ref"], bindings[port]["detail"]
        # A count H5AD can carry a compact obsm alongside X. Only its obsm
        # and observation metadata are consumed by the DA worker.
        eligible = {R1, R4} if port == "embedding" else {rep}
        if (
            ref["representation_class"] not in eligible
            or detail.get("source_format", ref["format"]) != fmt
        ):
            raise OperationBlocked("scientific_refusal")
        if port == "expression" and detail.get("count_1_verified") is not True:
            raise OperationBlocked("scientific_refusal")
        if detail.get("donor_conflict_halted"):
            raise OperationBlocked("scientific_refusal")


def verify_wave3(name, result, request, files):
    if result.get("status") in {"runtime_unavailable", "unavailable"}:
        raise OperationBlocked("runtime_prerequisite_missing")
    if (
        result.get("status") != "completed"
        and not diagnostic_only(name, result)
        or result.get("clinical_release_allowed") is not False
    ):
        raise OperationBlocked("scientific_refusal")
    if (
        set(files) != {"result", "plot_sidecar"}
        or result.get("operation") != name
        or result.get("calibration_status") != "uncalibrated_L1"
        or result.get("input_sha256")
        != {p: v["sha256"] for p, v in request["inputs"].items()}
    ):
        raise OperationBlocked("plan_identity_mismatch")
    verify_plot_sidecar(files["plot_sidecar"]["path"], "json")

    if name == "scrna_sccoda":
        _verify_sampling(result, request, files)
    elif name == "scrna_propeller":
        _verify_propeller(result, request, files)
    else:
        _verify_fit_table(name, result, request, files)


def _verify_fit_table(name, result, request, files):
    model = import_module(WAVE3_KERNELS[name]).PARAMETERS[name]
    expected = model.model_validate(request["parameters"]).model_dump(mode="json")
    if result.get("parameters") != expected:
        raise OperationBlocked("plan_identity_mismatch")
    rows = result.get("rows")
    if not isinstance(rows, list) or not rows:
        raise OperationBlocked("scientific_refusal")
    side = read_bounded_json(files["plot_sidecar"]["path"], 4 * 1024**2)
    if side["rows"] != [[r.get(c) for c in side["columns"]] for r in rows[:4096]]:
        raise OperationBlocked("plan_identity_mismatch")
    for row in rows:
        p, q = row.get("p_value"), row.get("q_value")
        if (p is None) != (q is None) or (p is not None and not 0 <= p <= q <= 1):
            raise OperationBlocked("scientific_refusal")
    if name == "scrna_milo_da":
        _verify_milo(result, expected, rows)
    elif WAVE3_AXES[name] == "B1":
        from .registry_m2_b1 import verify_b1_statistics

        verify_b1_statistics(result, rows)


def _verify_milo(result, expected, rows):
    modes = (
        {"pertpy-pydeseq2-E4"}
        if expected["method"] == "pertpy"
        else {"edgeR-QL", "NB-GLMM"}
    )
    if (
        result.get("milo_solver_mode") not in modes
        or result.get("n_nhoods") != len(rows)
        or result.get("n_donors", 0) < 2
        or any(
            result.get(key) != expected[key]
            for key in ("k", "d", "prop", "fdr_weighting")
        )
    ):
        raise OperationBlocked("plan_identity_mismatch")
    for row in rows:
        if row["p_value"] is not None and not 0 <= row["spatial_fdr"] <= 1:
            raise OperationBlocked("scientific_refusal")
        if result["milo_solver_mode"] == "NB-GLMM" and row["p_value"] is not None:
            if row.get("converged") is not True or row.get("singular") is not False:
                raise OperationBlocked("scientific_refusal")


def diagnostic_only(name, result):
    if name == "scrna_sccoda" and result.get("status") == "failed":
        return (
            result.get("reason")
            in {
                "primary_sampling_diagnostics_failed",
                "alternate_sampling_diagnostics_failed",
            }
            and result.get("effects") == []
            and not result.get("node_effects")
        )
    if (
        name in {"scrna_milo_da", "scrna_milode"}
        and result.get("status") == "no_estimable_neighborhoods"
    ):
        return result.get("n_estimated") == 0 and all(
            row.get("p_value") is None
            and row.get("effect") is None
            and row.get("missing_reason")
            for row in result.get("rows", [])
        )
    return (
        WAVE3_AXES.get(name) == "B1"
        and result.get("status") == "no_estimable_genes"
        and bool(result.get("rows"))
        and all(row.get("estimate_status") != "estimated" for row in result["rows"])
    )


def _verify_sampling(result, request, files):
    from devbench.core._hashing import canonical_sha256
    from devbench.core.scrna_composition import CompositionSpec, SamplingDiagnostics

    params = CompositionSpec.model_validate(request["parameters"])
    if result.get("spec_sha256") != canonical_sha256(params.model_dump(mode="json")):
        raise OperationBlocked("plan_identity_mismatch")
    if result.get("method") != (
        "tascCODA" if params.tree_parents is not None else "scCODA"
    ):
        raise OperationBlocked("plan_identity_mismatch")
    primary = SamplingDiagnostics.model_validate(result["sampling"])
    if (primary.chains, primary.draws, primary.warmup, primary.seed) != (
        params.num_chains,
        params.num_samples,
        params.num_warmup,
        params.seed,
    ):
        raise OperationBlocked("plan_identity_mismatch")
    primary_failed = primary.between_chain_convergence != "passed"
    if primary_failed != (
        result.get("reason") == "primary_sampling_diagnostics_failed"
    ) or (primary_failed and result.get("status") != "failed"):
        raise OperationBlocked("scientific_refusal")
    if primary_failed:
        return
    alternate = SamplingDiagnostics.model_validate(
        result["reference_sensitivity"]["sampling"]
    )
    if (alternate.between_chain_convergence == "passed") != (
        result["status"] == "completed"
    ):
        raise OperationBlocked("scientific_refusal")

    if result["status"] == "completed":
        if not result.get("effects") or not result["reference_sensitivity"].get(
            "comparisons"
        ):
            raise OperationBlocked("scientific_refusal")
        side = read_bounded_json(files["plot_sidecar"]["path"], 4 * 1024**2)
        points = [
            [
                r["condition"],
                r["cell_type"],
                r["posterior_median"],
                r["ci_low"],
                r["ci_high"],
            ]
            for r in result["effects"]
        ]
        if side["rows"] != points[:4096]:
            raise OperationBlocked("plan_identity_mismatch")


def _verify_propeller(result, request, files):
    from rna_kernels.scrna_propeller import Parameters

    expected = Parameters.model_validate(request["parameters"]).model_dump(mode="json")
    if (
        result.get("parameters") != expected
        or result.get("method") != "speckle::propeller.ttest"
    ):
        raise OperationBlocked("plan_identity_mismatch")
    rows = result["effects"]
    side = read_bounded_json(files["plot_sidecar"]["path"], 4 * 1024**2)
    if side["rows"] != [[row[k] for k in side["columns"]] for row in rows]:
        raise OperationBlocked("plan_identity_mismatch")
    if not all(0 <= row["p_value"] <= row["q_value"] <= 1 for row in rows):
        raise OperationBlocked("scientific_refusal")
