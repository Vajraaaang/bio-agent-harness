"""Mounted trajectory solvers with frozen axes, explicit biological units and scope."""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from scipy import sparse
from scipy.io import mmwrite
from scipy.stats import false_discovery_control

from devbench.analysis.singlecell import validate_counts
from devbench.core._files import read_bounded_file, read_bounded_json
from devbench.core._hashing import canonical_sha256
from devbench.core.design import require_design_condition
from devbench.core.expression_io import open_h5ad
from devbench.core.scrna_donor_trajectory import (
    DonorTrajectorySpec,
    TradeSeqTrajectoryResult,
    fit_donor_trajectory,
)
from devbench.core.trajectory_evidence import DonorTrajectoryEvidence
from rna_kernels.m2_contract import source_digest, write_wave4_outputs

Name = Annotated[str, Field(min_length=1, max_length=200)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
View = Literal["real_time", "pseudotime", "cytotrace", "velocity"]
Axis = Literal["inferred_pseudotime", "experimental_time_series", "velocity"]


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    axis_source: Axis = "inferred_pseudotime"


class SplineOptions(Options):
    specification: DonorTrajectorySpec

    @field_validator("specification", mode="before")
    @classmethod
    def decode_specification(cls, value):
        if isinstance(value, dict):
            return DonorTrajectorySpec.model_validate_json(json.dumps(value))
        return value


class CellOptions(Options):
    donor_key: Name = "donor_id"
    sample_key: Name | None = None
    seed: int = Field(0, ge=0, le=2**31 - 1)


class FateOptions(CellOptions):
    terminal_cells: dict[Name, Name] = Field(min_length=2, max_length=32)
    n_neighbors: int = Field(15, ge=3, le=128)
    n_components: int = Field(10, ge=3, le=100)

    @model_validator(mode="after")
    def unique_terminals(self):
        if len(set(self.terminal_cells.values())) != len(self.terminal_cells):
            raise ValueError("Terminal states require distinct frozen cell identifiers")
        return self


class CellRankOptions(FateOptions):
    kernels: list[View] = Field(default=["pseudotime"], min_length=1, max_length=4)
    pseudotime_key: Name = "pseudotime"
    time_key: Name = "collection_age"

    @model_validator(mode="after")
    def unique_kernels(self):
        if len(self.kernels) != len(set(self.kernels)):
            raise ValueError("Duplicate CellRank kernel")
        return self


class PalantirOptions(FateOptions):
    root_cell: Name
    num_waypoints: int = Field(500, ge=10, le=3000)


class DifferentialOptions(CellOptions):
    condition_key: Name = "condition"
    numerator: Name
    denominator: Name
    pseudotime_key: Name = "pseudotime"

    @model_validator(mode="after")
    def distinct_arms(self):
        if self.numerator == self.denominator:
            raise ValueError("Two distinct conditions are required")
        return self


class LamianOptions(DifferentialOptions):
    test: Literal["topology", "expression"] = "expression"
    branch_key: Name = "lineage"


class GamOptions(DifferentialOptions):
    n_knots: int = Field(5, ge=3, le=10)


class TradeseqOptions(GamOptions):
    lineage_key: Name | None = None
    fixed_factors: list[Name] = Field(default_factory=list, max_length=5)


class CondimentsOptions(GamOptions):
    test: Literal["progression", "expression"] = "progression"


class Corroboration(BaseModel):
    """The host authenticates the independent evidence and the artifact's producer."""

    model_config = ConfigDict(extra="forbid")
    format: Literal["devbench.trajectory-corroboration/1"]
    kind: Literal["experimental_time_series", "metabolic_labeling", "lineage_tracing"]
    expression_sha256: Digest
    coordinates_sha256: Digest | None
    evidence_receipt_sha256: Digest


PARAMETERS = {
    "fit_donor_trajectory": SplineOptions,
    "scrna_cellrank2": CellRankOptions,
    "scrna_palantir": PalantirOptions,
    "scrna_lamian": LamianOptions,
    "scrna_condiments": CondimentsOptions,
    "scrna_tradeseq": TradeseqOptions,
}


def _velocity_field(name):
    if not isinstance(name, str):
        return False
    compact = re.sub(r"[^a-z0-9]", "", name.casefold())
    return (
        compact == "vpt"
        or "velocity" in compact
        or "latenttime" in compact
        or compact.startswith("scvelo")
    )


def uses_velocity_axis(operation: str, parameters: dict) -> bool:
    """Identify velocity evidence consumed by a frozen B6 method declaration.

    The host separately propagates artifact ancestry, including renamed axes.
    Column names identify common scVelo outputs even without an ancestry label.
    """
    if parameters.get("axis_source") == "velocity":
        return True
    if operation == "scrna_cellrank2":
        kernels = parameters.get("kernels", ["pseudotime"])
        return (
            "velocity" in kernels
            or (
                "pseudotime" in kernels
                and _velocity_field(parameters.get("pseudotime_key"))
            )
            or ("real_time" in kernels and _velocity_field(parameters.get("time_key")))
        )
    if operation == "fit_donor_trajectory":
        fields = parameters.get("specification", {}).get("technical_factors", ())
    elif operation == "scrna_lamian" and parameters.get("test") == "topology":
        fields = [parameters.get("branch_key")]
    elif operation in {"scrna_condiments", "scrna_lamian", "scrna_tradeseq"}:
        fields = [
            parameters.get("pseudotime_key"),
            parameters.get("lineage_key"),
            *parameters.get("fixed_factors", ()),
        ]
    else:
        fields = []
    return any(_velocity_field(field) for field in fields)


def _guard(op, paths, p, purpose, inherited_velocity=False):
    velocity = inherited_velocity or uses_velocity_axis(op, p.model_dump(mode="json"))
    orthogonal = None
    if "orthogonal_corroboration" in paths:
        orthogonal = Corroboration.model_validate_json(
            read_bounded_file(paths["orthogonal_corroboration"], 8192)
        )
        coord_sha = (
            source_digest(paths["coordinates"]) if "coordinates" in paths else None
        )
        if (orthogonal.expression_sha256, orthogonal.coordinates_sha256) != (
            source_digest(paths["expression"]),
            coord_sha,
        ):
            raise ValueError("trajectory_corroboration_subject_mismatch")
    if velocity and orthogonal is None and purpose != "exploratory":
        raise ValueError("uncorroborated_velocity_exploratory_only")
    if purpose == "confirmatory" and op != "fit_donor_trajectory":
        raise ValueError(
            "trajectory_confirmatory_donor_test_and_independent_axis_required"
        )
    return {
        "velocity_derived": velocity,
        "velocity_corroboration_status": (
            "orthogonally_corroborated"
            if orthogonal
            else "uncorroborated_exploratory_only"
        )
        if velocity
        else "not_applicable",
        "corroboration_kind": orthogonal.kind if orthogonal else None,
        "evidence_ceiling": "E2" if velocity and not orthogonal else None,
    }


def _declared_trajectory(paths, p, purpose, count_admitted):
    spec = p.specification
    if (spec.intent == "confirmatory") != (purpose == "confirmatory"):
        raise ValueError("trajectory_intent_purpose_mismatch")
    if (spec.axis_kind == "collection_age") != (
        p.axis_source == "experimental_time_series"
    ):
        raise ValueError("trajectory_collection_age_source_mismatch")
    evidence = None
    if "trajectory_evidence" in paths:
        evidence = DonorTrajectoryEvidence.model_validate_json(
            read_bounded_file(paths["trajectory_evidence"], 16384)
        )
    # Only the host can admit this mounted port. The core checks every subject
    # digest (including the full feature axis) against the verified evidence.
    result = fit_donor_trajectory(
        paths["expression"],
        paths["coordinates"],
        spec,
        verify_inference=lambda frozen: evidence is not None
        and evidence.specification_sha256
        == canonical_sha256(frozen.model_dump(mode="json")),
        verify_counts=lambda frozen: (
            count_admitted is True
            and frozen.layer is None
            and frozen.expression_sha256 == frozen.original_counts_sha256
        ),
        evidence=evidence,
        observed_time=spec.axis_kind == "collection_age",
    )
    if result["format"] == "devbench.tradeseq-trajectory-result/1":
        return (
            dict(result, donor_count=result["n_donors"]),
            ["tested_id", "test", "p_value", "q_value"],
            "Gene",
            "BH-adjusted cell-level probability",
            result["transformations"],
        )
    rows = result.pop("gene_statistics")
    return (
        dict(result, rows=rows, donor_count=result["n_donors"], sample_count=None),
        ["gene_id", "effect", "endpoint_delta", "p", "q"],
        "Gene",
        "Donor curve contrast",
        [result["test_definition"]],
    )


def _read_counts(path, layer=None):
    with open_h5ad(path, layer=layer) as source:
        cells, genes = source.shape
        if cells < 3 or genes < 2 or cells > 50000 or genes * cells > 16_000_000:
            raise ValueError("trajectory_matrix_outside_solver_budget")
        if not source.obs.index.is_unique or not source.var.index.is_unique:
            raise ValueError("duplicate_trajectory_axis_identifiers")
        source.validate_sparse_storage()
        data = source.subset(max_bytes=256 * 1024**2)
    validate_counts(data.X)
    if np.any(np.asarray(data.X.sum(axis=1, dtype=np.float64)) <= 0):
        raise ValueError("trajectory_empty_library")
    return data


def _metadata(data, paths, *, expected_sha=None):
    if "coordinates" not in paths:
        return []
    raw = read_bounded_file(paths["coordinates"], 16 * 1024**2)
    if expected_sha is not None and hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("trajectory_coordinates_digest_mismatch")
    frame = pd.read_csv(io.BytesIO(raw), dtype=str, keep_default_na=False).set_index(
        "cell_id"
    )
    if not frame.index.is_unique or set(frame.index) != set(data.obs_names):
        raise ValueError("trajectory_coordinate_ids_must_match_expression")
    aligned = frame.loc[data.obs_names]
    for key in aligned:
        if key in data.obs and not np.array_equal(
            aligned[key], data.obs[key].astype(str)
        ):
            raise ValueError("conflicting_trajectory_coordinate_metadata")
        data.obs[key] = aligned[key]
    return list(aligned.columns)


def _labels(obs, name):
    if name not in obs or obs[name].isna().any():
        raise ValueError(f"trajectory_missing_labels: {name}")
    values = obs[name].astype(str)
    if (values == "").any() or not values.str.strip().equals(values):
        raise ValueError(f"trajectory_invalid_labels: {name}")
    return values


def _numeric(obs, name):
    if name not in obs:
        raise ValueError(f"trajectory_missing_coordinates: {name}")
    vals = pd.to_numeric(obs[name], errors="raise").to_numpy(dtype=float)
    if not np.isfinite(vals).all() or np.ptp(vals) == 0:
        raise ValueError("trajectory_axis_requires_variable_finite_coordinates")
    return vals


def _fate_rows(data, probs, names, pseudotime=None):
    matrix = np.asarray(probs, dtype=float)
    # Palantir's PResults explicitly zeros branch probabilities below 0.01.
    # Preserve its reported probabilities and identify the suppressed mass.
    omitted = 1 - matrix.sum(axis=1)
    allowance = 0 if pseudotime is None else 0.01 * (matrix == 0).sum(axis=1)
    if (
        matrix.shape != (data.n_obs, len(names))
        or not np.isfinite(matrix).all()
        or matrix.min() < -1e-8
        or matrix.max() > 1 + 1e-8
        or np.any(omitted < -1e-5)
        or np.any(omitted > allowance + 1e-5)
    ):
        raise ValueError("invalid_fate_probabilities")
    if pseudotime is not None and (
        not np.isfinite(pseudotime).all()
        or len(pseudotime) != data.n_obs
        or min(pseudotime) < 0
        or max(pseudotime) > 1
    ):
        raise ValueError("invalid_palantir_pseudotime")
    rows = []
    for i, cell in enumerate(data.obs_names):
        for j, state in enumerate(names):
            row = {
                "cell_id": str(cell),
                "fate": str(state),
                "probability": float(np.clip(matrix[i, j], 0, 1)),
            }
            if pseudotime is not None:
                row["thresholded_probability_mass"] = float(max(0, omitted[i]))
                row["pseudotime"] = float(pseudotime[i])
            rows.append(row)
    return rows


def _velocity(data, path):
    import scvelo as scv

    for layer in ("spliced", "unspliced"):
        source = _read_counts(path, layer)
        if not source.obs_names.equals(data.obs_names) or not source.var_names.equals(
            data.var_names
        ):
            raise ValueError("velocity_layer_axes_changed")
        scv.pp.normalize_per_cell(source, enforce=True)
        data.layers[layer] = source.X
    scv.pp.moments(data, n_neighbors=None, n_pcs=None)
    scv.tl.velocity(data, mode="deterministic")


def _cellrank_view(data, p, view, path):
    import cellrank as cr

    if view == "real_time":
        from moscot.problems.time import TemporalProblem

        time = _numeric(data.obs, p.time_key)
        data.obs[p.time_key] = pd.Categorical(
            time, categories=sorted(set(time)), ordered=True
        )
        # Adjacent-time OT couplings and the terminal block can each be dense.
        sizes = data.obs[p.time_key].value_counts(sort=False).to_numpy(dtype=np.int64)
        if np.sum(sizes[1:] * sizes[:-1]) + sizes[-1] ** 2 > 8_000_000:
            raise ValueError("trajectory_temporal_coupling_exceeds_budget")
        problem = (
            TemporalProblem(data)
            .prepare(time_key=p.time_key, joint_attr="X_pca")
            .solve(epsilon=0.15, max_iterations=2000)
        )
        if not all(solution.converged for solution in problem.solutions.values()):
            raise ValueError("trajectory_time_transport_failed_to_converge")
        return cr.kernels.RealTimeKernel.from_moscot(
            problem
        ).compute_transition_matrix()
    if view == "velocity":
        _velocity(data, path)
        kernel = cr.kernels.VelocityKernel(data)
    elif view == "cytotrace":
        kernel = cr.kernels.CytoTRACEKernel(data).compute_cytotrace(
            layer="X", n_genes=min(200, data.n_vars)
        )
    else:
        data.obs[p.pseudotime_key] = _numeric(data.obs, p.pseudotime_key)
        kernel = cr.kernels.PseudotimeKernel(data, time_key=p.pseudotime_key)
    return kernel.compute_transition_matrix(n_jobs=1, show_progress_bar=False)


def _fate(op, data, path, p):
    import scanpy as sc

    if (
        p.n_neighbors >= data.n_obs
        or p.n_components >= min(data.shape)
        or data.n_obs * len(p.terminal_cells) > 80_000
    ):
        raise ValueError("trajectory_fate_dimensions_or_output_budget")
    if not set(p.terminal_cells.values()) <= set(data.obs_names):
        raise ValueError("trajectory_terminal_cell_missing")
    sc.pp.normalize_total(data, target_sum=10000)
    sc.pp.log1p(data)
    sc.pp.pca(data, n_comps=p.n_components, random_state=p.seed)
    if op == "scrna_cellrank2":
        import cellrank as cr

        sc.pp.neighbors(
            data, n_neighbors=p.n_neighbors, use_rep="X_pca", random_state=p.seed
        )
        # Compute non-velocity kernels first; scVelo operates on working layers.
        ordered = sorted(p.kernels, key=lambda view: view == "velocity")
        views = [_cellrank_view(data, p, v, path) for v in ordered]
        combined = views[0] * (1.0 / len(views))
        for view in views[1:]:
            combined = combined + view * (1.0 / len(views))
        estimator = cr.estimators.GPCCA(combined)
        estimator.set_terminal_states(
            {state: [cell] for state, cell in p.terminal_cells.items()}
        )
        estimator.compute_fate_probabilities(
            use_petsc=False, n_jobs=1, show_progress_bar=False, tol=1e-10
        )
        probs = estimator.fate_probabilities
        if set(probs.names) != set(p.terminal_cells):
            raise ValueError("cellrank_terminal_states_changed")
        return (
            _fate_rows(data, probs, probs.names),
            {"cellrank": version("cellrank")},
            [
                "Equal-weight transition kernels: " + ", ".join(p.kernels),
                "Absorption probabilities for frozen terminal cells.",
            ],
        )
    import palantir

    if p.root_cell not in data.obs_names or p.root_cell in p.terminal_cells.values():
        raise ValueError("palantir_requires_distinct_observed_root_cell")
    palantir.utils.run_diffusion_maps(
        data, n_components=p.n_components, knn=p.n_neighbors, seed=p.seed
    )
    palantir.utils.determine_multiscale_space(data)
    palantir.core.run_palantir(
        data,
        p.root_cell,
        terminal_states=list(p.terminal_cells.values()),
        use_early_cell_as_start=True,
        knn=p.n_neighbors,
        num_waypoints=min(p.num_waypoints, data.n_obs),
        n_jobs=1,
        seed=p.seed,
        save_as_df=True,
    )
    probs = data.obsm["palantir_fate_probabilities"]
    cells = list(p.terminal_cells.values())
    if set(probs.columns) != set(cells):
        raise ValueError("palantir_terminal_states_changed")
    rows = _fate_rows(
        data,
        probs.loc[data.obs_names, cells],
        p.terminal_cells,
        data.obs["palantir_pseudotime"].to_numpy(),
    )
    return (
        rows,
        {"palantir": version("palantir")},
        [
            "Multiscale diffusion coordinates; frozen root and terminal cells.",
            "Pseudotime is an inferred ordering.",
            "Suppressed Palantir probability mass below 0.01 is recorded per cell.",
        ],
    )


def _gam_design(data, meta, p):
    lineage = getattr(p, "lineage_key", None)
    meta["lineage"] = (
        pd.factorize(_labels(data.obs, lineage), sort=True)[0] + 1 if lineage else 1
    )
    if meta["lineage"].nunique() * len(meta) > 2_000_000:
        raise ValueError("trajectory_lineage_weight_matrix_exceeds_budget")
    factors = getattr(p, "fixed_factors", [])
    nuisance = []
    for key in factors:
        labels = _labels(data.obs, key)
        if len(nuisance) + labels.nunique() - 1 > 64:
            raise ValueError("trajectory_fixed_factors_exceed_model_budget")
        for _, col in pd.get_dummies(labels, drop_first=True, dtype=float).items():
            name = f"fixed{len(nuisance)}"
            meta[name] = col
            nuisance.append(name)
    # Each condition has its own smooth within each lineage. A fixed factor
    # cannot have a separately identifiable coefficient if it aliases those groups.
    curve_ids = meta.groupby(["lineage", "arm"], sort=False).ngroup()
    curve_means = pd.get_dummies(curve_ids, drop_first=True, dtype=float)
    require_design_condition(
        np.column_stack((np.ones(len(meta)), curve_means, meta[nuisance]))
    )
    for _, subset in meta.groupby("lineage"):
        support = subset.groupby("arm")["axis"].agg(["nunique", "min", "max"])
        if (
            len(support) != 2
            or support["nunique"].min() < p.n_knots
            or support["min"].max() >= support["max"].min()
        ):
            raise ValueError("trajectory_condition_curves_lack_shared_support")


def _r_inputs(op, data, p, root):
    donor = _labels(data.obs, p.donor_key)
    group = _labels(data.obs, p.condition_key)
    if set(group) != {p.denominator, p.numerator}:
        raise ValueError("trajectory_condition_contrast_mismatch")
    # Integer model IDs preserve literal labels such as "001" and "NA" in R.
    meta = pd.DataFrame(
        {
            "donor": pd.factorize(donor, sort=True)[0] + 1,
            "arm": (group == p.numerator).astype(int),
        }
    )
    test = getattr(p, "test", "association_and_condition")
    topology = op == "scrna_lamian" and test == "topology"
    ids = ["shared_lineage"] if test == "progression" else data.var_names.tolist()
    if topology:
        meta["branch"], levels = pd.factorize(
            _labels(data.obs, p.branch_key), sort=True
        )
        meta["branch"] += 1
        ids = list(levels)
        if len(ids) < 2:
            raise ValueError("lamian_requires_multiple_branches")
    else:
        meta["axis"] = _numeric(data.obs, p.pseudotime_key)
        if op == "scrna_lamian":
            coverage = meta.groupby("donor")["axis"].nunique()
            if coverage.min() < 4:
                raise ValueError("lamian_insufficient_within_donor_axis_coverage")
        if isinstance(p, GamOptions) and test != "progression":
            _gam_design(data, meta, p)
    if op == "scrna_lamian" and (
        (meta.groupby("donor").arm.nunique() != 1).any()
        or meta.groupby("arm").donor.nunique().min() < 3
    ):
        raise ValueError("lamian_independent_replicated_donors_required")
    config = dict(
        operation=op, test=test, knots=getattr(p, "n_knots", None), seed=p.seed
    )
    (root / "config.json").write_text(json.dumps(config))
    meta.to_csv(root / "metadata.csv", index=False)
    if not topology and test != "progression":
        mmwrite(root / "counts.mtx", sparse.coo_matrix(data.X.T))
    return ids, test


def _r_model(op, data, p, root):
    ids, test = _r_inputs(op, data, p, root)
    script = Path(__file__).with_name("r") / "scrna_trajectories.R"
    proc = subprocess.run(
        ["Rscript", "--vanilla", str(script), str(root)],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if proc.returncode == 42:
        raise RuntimeError("trajectory_solver_package_unavailable")
    if proc.returncode:
        raise RuntimeError("trajectory_solver_failed: " + proc.stderr[-1400:])
    raw = read_bounded_json(root / "fit.json", 16 * 1024**2)
    expected = {"association", "condition"} if op == "scrna_tradeseq" else {test}
    frame = pd.DataFrame(raw["rows"])
    if set(frame["test"]) != expected:
        raise ValueError("trajectory_solver_test_family_changed")
    rows = []
    for name, family in frame.groupby("test", sort=False):
        if sorted(family["index"]) != list(range(1, len(ids) + 1)):
            raise ValueError("trajectory_solver_result_axis_changed")
        probs = family["p_value"].to_numpy(dtype=float)
        if np.any(np.isinf(probs)) or np.any((probs < 0) | (probs > 1)):
            raise ValueError("invalid_trajectory_solver_probability")
        estimated = np.isfinite(probs)
        adjusted = false_discovery_control(np.where(estimated, probs, 1))
        for ident, ok, prob, q in zip(
            family["index"], estimated, probs, adjusted, strict=True
        ):
            rows.append(
                {
                    "tested_id": str(ids[ident - 1]),
                    "test": name,
                    "p_value": float(prob) if ok else None,
                    "q_value": float(q) if ok else None,
                    "estimate_status": "estimated" if ok else "not_estimable",
                }
            )
    if not any(r["estimate_status"] == "estimated" for r in rows):
        raise ValueError("trajectory_no_estimable_results")
    return rows, raw["package_versions"], raw["transformations"]


def _fit_admitted_tradeseq(
    expression_path, coordinates_path, spec
) -> TradeSeqTrajectoryResult:
    """Execute the count-admitted branch of the core trajectory entry point."""
    if source_digest(expression_path) != spec.expression_sha256:
        raise ValueError("trajectory_expression_digest_mismatch")
    data = _read_counts(expression_path, spec.layer)
    if source_digest(expression_path) != spec.expression_sha256:
        raise ValueError("trajectory_expression_digest_mismatch")
    columns = _metadata(
        data, {"coordinates": coordinates_path}, expected_sha=spec.coordinates_sha256
    )
    axis = "collection_age" if spec.axis_kind == "collection_age" else "pseudotime"
    required = {"donor_id", "condition", axis, *spec.technical_factors}
    if not required <= set(columns) or set(columns) - required - {"lineage"}:
        raise ValueError("trajectory_coordinate_fields_mismatch")
    values = _numeric(data.obs, axis)
    if axis == "pseudotime" and (np.min(values) < 0 or np.max(values) > 1):
        raise ValueError("pseudotime_outside_frozen_shared_support")
    donors = _labels(data.obs, "donor_id")
    groups = _labels(data.obs, "condition")
    member = pd.crosstab(donors, groups) > 0
    n_arms = member.sum(axis=1)
    if (spec.design == "paired" and not n_arms.eq(2).all()) or (
        spec.design == "independent" and not n_arms.eq(1).all()
    ):
        raise ValueError("trajectory_design_does_not_match_observed_donors")
    factors = list(spec.technical_factors)
    if spec.design == "paired":
        factors.append("donor_id")
    p = TradeseqOptions(
        numerator=spec.numerator,
        denominator=spec.denominator,
        n_knots=spec.knot_count,
        pseudotime_key=axis,
        fixed_factors=factors,
        seed=0,
        lineage_key="lineage" if "lineage" in columns else None,
    )
    with TemporaryDirectory() as tmp:
        rows, versions, transforms = _r_model(
            "scrna_tradeseq", data, p, Path(tmp).resolve()
        )
    return {
        "format": "devbench.tradeseq-trajectory-result/1",
        "specification_sha256": canonical_sha256(spec.model_dump(mode="json")),
        "status": "completed",
        "method": "tradeSeq",
        "claim_scope": "exploratory_only",
        "clinical_release_allowed": False,
        "axis_kind": spec.axis_kind,
        "axis_selection": spec.axis_selection,
        "test_unit": "cell",
        "n_cells": data.n_obs,
        "n_donors": len(member),
        "donors_per_condition": member.sum().astype(int).to_dict(),
        "conditions": {"numerator": p.numerator, "denominator": p.denominator},
        "lineages": sorted(_labels(data.obs, p.lineage_key).unique())
        if p.lineage_key
        else ["shared_lineage"],
        "lineage_source": "frozen_coordinate_membership"
        if p.lineage_key
        else "one_shared_lineage",
        "n_knots": p.n_knots,
        "bh_families": {"association": data.n_vars, "condition": data.n_vars},
        "input_sha256s": {
            "expression": spec.expression_sha256,
            "coordinates": spec.coordinates_sha256,
            "original_counts": spec.original_counts_sha256,
        },
        "input_receipts": {"axis": spec.axis_receipt_sha256},
        "package_versions": versions,
        "transformations": [
            *transforms,
            "Separate BH families retain every gene, including failed fits.",
        ],
        "rows": rows,
    }


def run_m2(
    op,
    paths,
    params,
    outputs,
    *,
    epistemic_purpose,
    velocity_derived=False,
    primary_count_admitted=False,
):
    p = PARAMETERS[op].model_validate_json(json.dumps(params))
    scope = _guard(op, paths, p, epistemic_purpose, velocity_derived)
    if op == "fit_donor_trajectory":
        result, columns, xlabel, ylabel, transforms = _declared_trajectory(
            paths, p, epistemic_purpose, primary_count_admitted
        )
        result["sample_count"] = sum(result["donors_per_condition"].values())
        result["sample_count_basis"] = "donor-condition profiles"
    else:
        data = _read_counts(paths["expression"])
        _metadata(data, paths)
        donor = _labels(data.obs, p.donor_key)
        sample = _labels(data.obs, p.sample_key) if p.sample_key else donor
        if (
            not pd.DataFrame({"donor": donor, "sample": sample})
            .groupby("sample")
            .donor.nunique()
            .eq(1)
            .all()
        ):
            raise ValueError("sample_identity_spans_multiple_donors")
        result = {
            "status": "completed",
            "method": op.removeprefix("scrna_"),
            "sample_count": sample.nunique(),
            "donor_count": donor.nunique(),
            "sample_count_basis": "declared_samples"
            if p.sample_key
            else "donor profiles",
            "n_cells": data.n_obs,
            "claim_scope": "exploratory_only",
        }
        if isinstance(p, FateOptions):
            cells, versions, transforms = _fate(op, data, paths["expression"], p)
            frame = pd.DataFrame(cells)
            frame["donor"] = frame.cell_id.map(donor)
            measures = ["probability"] + (
                ["pseudotime"] if "pseudotime" in frame else []
            )
            means = (
                frame.groupby(["donor", "fate"], sort=False)[measures]
                .mean()
                .reset_index()
            )
            result["rows"] = means.rename(columns={"probability": "mean"}).to_dict(
                "records"
            )
            result["cell_fates"] = cells
            columns = ["donor", "fate", "mean"]
            xlabel, ylabel = "Fate", "Mean fate probability within donor"
            transforms += ["Arithmetic mean of cell fate probabilities within donor."]
        else:
            with TemporaryDirectory() as tmp:
                rows, versions, transforms = _r_model(op, data, p, Path(tmp).resolve())
            result["rows"] = rows
            result["test_unit"] = "donor" if op == "scrna_lamian" else "cell"
            columns = ["tested_id", "test", "p_value", "q_value"]
            xlabel, ylabel = "Tested feature or lineage", "BH-adjusted probability"
            transforms += [
                "BH across each frozen test family; failed tests retain their place."
            ]
        result["package_versions"] = versions
    result.update(**scope, epistemic_purpose=epistemic_purpose)
    sidecar = {
        "axis_labels": {"x": xlabel, "y": ylabel},
        "transformations": transforms,
        "sample_count": result["sample_count"],
        "donor_count": result["donor_count"],
        "columns": columns,
        "rows": [[r[c] for c in columns] for r in result["rows"][:4096]],
    }
    return write_wave4_outputs(
        op, paths, p.model_dump(mode="json"), outputs, result, sidecar
    )
