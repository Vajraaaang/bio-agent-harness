"""Replay the B1 profile inventory and tested family against the staged count input."""

import numpy as np
import pandas as pd
from scipy.stats import false_discovery_control

from devbench.core.expression_io import open_h5ad
from devbench.engine.workflow_operations import OperationBlocked
from rna_kernels.bulk_solver_policy import freeze_bulk_solver
from rna_kernels.scrna_pseudobulk_de import OPERATIONS, Parameters


def _require(ok):
    if not ok:
        raise OperationBlocked("plan_identity_mismatch")


def _profile_inventory(source, p):
    obs = source.obs
    donor = obs[p.donor_key].astype(str)
    arm = obs[p.population_key if p.contrast_axis == "population" else p.condition_key]
    frame = pd.DataFrame(
        {
            "donor": donor,
            "condition": arm.astype(str),
            "sample": obs[p.sample_key].astype(str) if p.sample_key else donor,
        }
    )
    cols = ["donor", "condition", "sample"]
    roster = frame.drop_duplicates()
    if p.contrast_axis == "population":
        roster = (
            roster[["donor", "sample"]]
            .drop_duplicates()
            .merge(
                pd.DataFrame({"condition": [p.denominator, p.numerator]}), how="cross"
            )
        )
    selected = (
        obs[p.population_key].eq(p.population).to_numpy()
        if p.population is not None
        else np.ones(len(obs), dtype=bool)
    )
    ix = pd.MultiIndex.from_frame(roster[cols]).get_indexer(
        pd.MultiIndex.from_frame(frame[cols])
    )
    cells = np.bincount(ix[selected], minlength=len(roster))
    libraries = np.zeros(len(roster), dtype=np.float64)
    offset = 0
    for block in source.iter_rows():
        end = offset + block.n_obs
        use = selected[offset:end]
        totals = np.asarray(block.X.sum(axis=1, dtype=np.float64)).ravel()
        np.add.at(libraries, ix[offset:end][use], totals[use])
        offset = end
    _require(offset == len(obs) and (libraries < 2**53).all())
    roster = roster.copy()
    roster["cell_count"], roster["library_size"] = cells, libraries.astype(np.int64)
    roster["profile_status"] = np.select(
        [cells == 0, libraries == 0],
        ["absent_population", "measured_zero"],
        default="observed",
    )
    return roster


def _expected_method(p, name, observed):
    counts = pd.crosstab(observed.donor, observed.condition)
    design = (
        "independent"
        if (counts.sum(axis=1) == 1).all()
        else ("paired_fixed" if (counts == 1).all().all() else "mixed")
    )
    sizes = observed.groupby("condition").donor.nunique()
    _require(min(sizes.get(p.denominator, 0), sizes.get(p.numerator, 0)) >= 3)
    if p.contrast_axis == "population":
        _require(int((counts > 0).all(axis=1).sum()) >= 3)
    route = freeze_bulk_solver(
        measurement="raw_counts",
        runtime="bioconductor",
        comparison="coefficient",
        units=design,
        primary=True,
        single_factor=not (p.categorical_covariates or p.numeric_covariates),
        units_per_arm=(int(sizes[p.denominator]), int(sizes[p.numerator])),
        heterogeneous_independent=p.heterogeneous_independent,
    )
    if OPERATIONS[name]:
        return design, OPERATIONS[name], set()
    comparators = {route.sensitivity_solver} if route.sensitivity_solver else set()
    if route.rank_sensitivity_planned:
        comparators.add("rank_permutation")
    return design, "dreamlet" if route.solver == "dream" else route.solver, comparators


def verify_b1_source(path, result):
    p = Parameters.model_validate(result["parameters"])
    with open_h5ad(path) as source:
        _require(
            [r["gene_id"] for r in result["rows"]] == list(map(str, source.var.index))
        )
        roster = _profile_inventory(source, p)
    _require(result["profile_inventory"] == roster.to_dict("records"))
    observed = roster[roster.profile_status == "observed"]
    design, method, comparators = _expected_method(p, result["operation"], observed)
    _require((result["design"], result["method"]) == (design, method))
    _verify_comparators(result, comparators)
    _require(result["donor_count"] == observed.donor.nunique())


def verify_b1_statistics(result, rows):
    observed = {
        r["donor"]
        for r in result["profile_inventory"]
        if r["profile_status"] == "observed"
    }
    _require(len(observed) == result.get("donor_count") and len(observed) >= 3)
    fields = (
        "effect",
        "se",
        "standard_error",
        "ci_low",
        "ci_high",
        "p_value",
        "q_value",
    )
    family = []
    for r in rows:
        _require(r["estimate_status"] in {"estimated", "failed", "filtered"})
        _require(
            r["lodo_expected"] == len(observed)
            and 0 <= r["lodo_refits"] <= len(observed)
        )
        if r["estimate_status"] == "estimated":
            _require(
                all(type(r[k]) in (float, int) and np.isfinite(r[k]) for k in fields)
                and 0 <= r["p_value"] <= r["q_value"] <= 1
                and r["ci_low"] <= r["effect"] <= r["ci_high"]
                and r["standard_error"] == r["se"]
                and r["se"] >= 0
                and r["ci_level"] == 0.95
            )
            _require(
                set(r["lodo_sign_flip_donors"] + r["lodo_significance_change_donors"])
                <= observed
            )
            if r["lodo_refits"]:
                _require(
                    r["most_influential_donor"] in observed
                    and r["max_abs_effect_change"] >= 0
                )
            family.append(r)
        else:
            _require(all(r[k] is None for k in fields))
            if r["estimate_status"] != "filtered":
                family.append(r)
    _require(
        any(r["estimate_status"] == "estimated" for r in family)
        == (result["status"] == "completed")
    )
    _verify_bh(family)


def _verify_bh(family):
    if not family:
        return
    corrected = false_discovery_control(
        [1 if r["p_value"] is None else r["p_value"] for r in family]
    )
    _require(
        all(
            r["q_value"] is None or abs(r["q_value"] - q) <= 1e-14
            for r, q in zip(family, corrected, strict=True)
        )
    )


def _verify_comparators(result, comparators):
    genes = [r["gene_id"] for r in result["rows"]]
    sensitivity = result["sensitivity"]
    _require({r["solver"] for r in sensitivity} == comparators)
    for solver in comparators:
        rows = [r for r in sensitivity if r["solver"] == solver]
        _require([r["gene_id"] for r in rows] == genes)
        for row in rows:
            status = row["estimate_status"]
            values = [row[k] for k in ("effect", "p_value", "q_value")]
            if status == "estimated":
                _require(
                    all(type(v) in (float, int) and np.isfinite(v) for v in values)
                    and 0 <= row["p_value"] <= row["q_value"] <= 1
                )
            else:
                _require(
                    status in {"failed", "filtered"} and all(v is None for v in values)
                )
        _verify_bh([r for r in rows if r["estimate_status"] != "filtered"])
