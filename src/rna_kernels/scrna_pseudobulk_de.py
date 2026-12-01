"""Mounted, contrast-directed B1 fits on declared biological units."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
import pandas as pd
from pydantic import Field, model_validator
from scipy import stats

from devbench.core.expression_io import open_h5ad
from rna_kernels.bulk_solver_policy import freeze_bulk_solver
from rna_kernels.canonical import canonical_json
from rna_kernels.m2_contract import B1_RESULT_MAX_BYTES, source_digest
from rna_kernels.scrna_primary_pseudobulk import population_profiles
from rna_kernels.scrna_qc_audit import run_r
from rna_kernels.scrna_upstream_contract import Column, _FrozenParameters


class Parameters(_FrozenParameters):
    donor_key: Column = "donor"
    condition_key: Column = "condition"
    contrast_axis: Literal["condition", "population"] = "condition"
    denominator: Column
    numerator: Column
    sample_key: Column | None = None
    population_key: Column | None = None
    population: Column | None = None
    categorical_covariates: list[Column] = Field(default_factory=list, max_length=8)
    numeric_covariates: list[Column] = Field(default_factory=list, max_length=8)
    heterogeneous_independent: bool = False
    seed: Annotated[int, Field(ge=0, lt=2**31)] = 0

    @model_validator(mode="after")
    def check_design(self):
        complete_selection = (self.population_key is None) == (self.population is None)
        if self.contrast_axis == "population":
            complete_selection = (
                self.population_key is not None and self.population is None
            )
        if self.denominator == self.numerator or not complete_selection:
            raise ValueError(
                "Expected a directed contrast and valid population selection"
            )
        fields = [
            self.donor_key,
            self.condition_key,
            *self.categorical_covariates,
            *self.numeric_covariates,
        ]
        if len(set(fields)) != len(fields):
            raise ValueError("Duplicate model covariate")
        return self


OPERATIONS = {
    "scrna_pseudobulk_dreamlet": None,
    "scrna_nebula_glmm": "nebula",
    "scrna_lemur_de": "lemur",
}
PARAMETERS = dict.fromkeys(OPERATIONS, Parameters)


def _labels(obs, key):
    v = obs[key]
    if v.isna().any() or not all(isinstance(x, str) and x.strip() for x in v.unique()):
        raise ValueError(f"Missing or invalid labels in {key}")
    return v.astype(str)


def _model_metadata(obs, p):
    donors = _labels(obs, p.donor_key)
    conditions = _labels(obs, p.condition_key)
    if p.contrast_axis == "population":
        if conditions.nunique() != 1:
            raise ValueError("A paired population contrast requires one condition")
        conditions = _labels(obs, p.population_key)
    if set(conditions.unique()) != {p.denominator, p.numerator}:
        raise ValueError("Expected exactly the two declared condition levels")
    # Without a declared specimen ID, each donor-condition is one aggregate.
    meta = pd.DataFrame(
        dict(
            donor=donors,
            condition=conditions,
            sample=_labels(obs, p.sample_key) if p.sample_key else donors,
        )
    )
    unique_within = (
        ["donor", "condition"] if p.contrast_axis == "condition" else ["donor"]
    )
    if (
        p.sample_key
        and (meta.groupby("sample")[unique_within].nunique() > 1).any().any()
    ):
        raise ValueError("A specimen must belong to one donor and condition")
    categorical_levels = {}
    for i, key in enumerate(p.categorical_covariates):
        name = f"cat{i}"
        values, levels = pd.factorize(_labels(obs, key), sort=True)
        # R's automatic CSV type conversion otherwise merges numeric-looking
        # labels and treats a literal "NA" as a missing observation.
        meta[name] = values + 1
        categorical_levels[name] = {
            "source_column": key,
            "levels_by_model_id": {str(j + 1): label for j, label in enumerate(levels)},
        }
    for i, key in enumerate(p.numeric_covariates):
        values = pd.to_numeric(obs[key], errors="raise").astype(float)
        if not np.isfinite(values).all():
            raise ValueError("Invalid numeric design covariate")
        meta[f"num{i}"] = values
    covs = [c for c in meta if c.startswith(("num", "cat"))]
    if (
        covs
        and (meta.groupby(["donor", "condition", "sample"])[covs].nunique() > 1)
        .any()
        .any()
    ):
        raise ValueError("Covariates must be constant within a biological profile")
    selected = (
        (_labels(obs, p.population_key) == p.population).to_numpy()
        if p.population is not None
        else np.ones(len(obs), dtype=bool)
    )
    return meta, covs, selected, categorical_levels


def _unsupported_pair_deletions(tab, units, contrast_axis):
    if contrast_axis != "population":
        return []
    paired = set(tab.index[(tab > 0).all(axis=1)])
    if len(paired) < 3:
        raise ValueError("At least three donors must have both measured populations")
    # Deleting any one donor can remove at most one complete population pair.
    if len(paired) > 3:
        return []
    return [
        i for i, donor in enumerate(sorted(units.donor.unique()), 1) if donor in paired
    ]


def _prepare(source, p, operation, root):
    meta, covs, selected, categorical_levels = _model_metadata(source.obs, p)
    cell_level = OPERATIONS[operation] is not None
    units, counts, codes = population_profiles(
        source,
        meta,
        selected,
        cell_level,
        root,
        population_arms=[p.denominator, p.numerator]
        if p.contrast_axis == "population"
        else None,
    )
    profile = units.merge(
        meta.drop_duplicates(),
        on=["donor", "condition", "sample"],
        validate="one_to_one",
        how="left",
        sort=False,
    )
    usable = profile.profile_status == "observed"
    sizes = (
        profile[usable]
        .groupby("condition")
        .donor.nunique()
        .reindex([p.denominator, p.numerator], fill_value=0)
    )
    if sizes.min() < 3:
        raise ValueError(
            "At least three measured donors in each condition are required"
        )
    observed = profile[usable]
    tab = pd.crosstab(observed.donor, observed.condition)
    design = (
        "independent"
        if (tab.sum(axis=1) == 1).all()
        else ("paired_fixed" if (tab == 1).all().all() else "mixed")
    )
    unsupported_deletions = _unsupported_pair_deletions(tab, units, p.contrast_axis)
    if source.shape[1] * (1 + observed.donor.nunique()) > 1_000_000:
        raise ValueError("B1 LODO fit table exceeds the memory budget")
    route = freeze_bulk_solver(
        measurement="raw_counts",
        runtime="bioconductor",
        comparison="coefficient",
        units=design,
        primary=True,
        single_factor=not covs,
        units_per_arm=tuple(map(int, sizes)),
        heterogeneous_independent=p.heterogeneous_independent,
    )
    method = OPERATIONS[operation] or (
        "dreamlet" if route.solver == "dream" else route.solver
    )
    if method == "lemur" and design == "mixed":
        raise ValueError(
            "LEMUR held-out DE requires independent or complete paired profiles"
        )
    profile["arm"] = (profile.condition == p.numerator).astype(int)
    profile["donor"] = pd.factorize(profile.donor, sort=True)[0] + 1
    profile.to_csv(root / "profiles.csv", index=False)
    counts.tofile(root / "profiles.bin")
    if cell_level:
        (codes[selected] + 1).astype("<i4").tofile(root / "membership.bin")
    genes = list(map(str, source.var.index))
    cfg = dict(
        method=method,
        design=design,
        sensitivity=route.sensitivity_solver if not cell_level else None,
        rank_sensitivity=route.rank_sensitivity_planned and not cell_level,
        covariates=covs,
        genes=len(genes),
        seed=p.seed,
        profiles=len(units),
        cells=int(selected.sum()),
    )
    if unsupported_deletions:
        cfg["unsupported_pair_deletions"] = unsupported_deletions
    if categorical_levels:
        cfg["categorical_levels"] = categorical_levels
    (root / "config.json").write_bytes(canonical_json(cfg))
    return cfg, genes, units, observed.donor.nunique()


def finite(x):
    return float(x) if pd.notna(x) and np.isfinite(x) else None


def _adjust_families(frame, method, gene_count):
    frame["q_value"] = np.nan
    for _, part in frame.groupby(["fit_id", "solver"]):
        if part.gene.duplicated().any() or set(part.gene) != set(
            range(1, gene_count + 1)
        ):
            raise ValueError("R result differs from the frozen gene axis")
        good = part.status == "estimated"
        finite = part.loc[good, ["effect", "p_value"]].to_numpy()
        if (
            not np.isfinite(finite).all()
            or not part.loc[good, "p_value"].between(0, 1).all()
        ):
            raise ValueError("Nonfinite fitted estimate or probability")
        if (
            method != "lemur"
            and not np.isfinite(part.loc[good, ["se", "lower", "upper"]]).all().all()
        ):
            raise ValueError("Nonfinite fitted interval")
        family = part[part.status != "filtered"]
        if len(family):
            q = stats.false_discovery_control(family.p_value.fillna(1).to_numpy())
            frame.loc[family.index, "q_value"] = np.where(
                family.status == "estimated", q, np.nan
            )


def _gene_result(gene, base, ok, roster, n_expected, method):
    flags, flip, sig, worst, shift = [], [], [], None, None
    se, low, high = base.se, base.lower, base.upper
    if base.status == "estimated":
        flip = [
            roster[int(k) - 1]
            for k in ok.loc[np.sign(ok.effect) != np.sign(base.effect), "fit_id"]
        ]
        sig = [
            roster[int(k) - 1]
            for k in ok.loc[(ok.q_value <= 0.05) != (base.q_value <= 0.05), "fit_id"]
        ]
        if len(ok):
            delta = (ok.effect - base.effect).abs()
            worst = roster[int(ok.loc[delta.idxmax(), "fit_id"]) - 1]
            shift = float(delta.max())
        if method == "lemur" and len(ok) == n_expected:
            se = float(
                np.sqrt(
                    (len(ok) - 1)
                    / len(ok)
                    * ((ok.effect - ok.effect.mean()) ** 2).sum()
                )
            )
            width = se * stats.t.ppf(0.975, len(ok) - 1)
            low, high = base.effect - width, base.effect + width
        if flip:
            flags.append("sign_flip")
        if sig:
            flags.append("significance_change")
        if shift is not None and np.isfinite(se) and shift > se:
            flags.append("shift_exceeds_full_fit_se")
        if len(ok) != n_expected:
            flags.append("incomplete_lodo")

    return dict(
        gene_id=gene,
        estimate_status=base.status,
        effect=finite(base.effect),
        standard_error=finite(se),
        se=finite(se),
        ci_level=0.95,
        ci_low=finite(low),
        ci_high=finite(high),
        p_value=finite(base.p_value),
        q_value=finite(base.q_value),
        lodo_refits=len(ok),
        lodo_expected=n_expected,
        lodo_sign_flip_donors=flip,
        lodo_significance_change_donors=sig,
        most_influential_donor=worst,
        max_abs_effect_change=shift,
        influence_flags=flags,
    )


def _summarize(root, cfg, genes, units):
    frame = pd.read_csv(root / "fits.tsv", sep="\t", float_precision="round_trip")
    roster = sorted(units.donor.unique())
    tested_donors = sorted(set(units.loc[units.profile_status == "observed", "donor"]))
    diagnostics = json.loads((root / "diagnostics.json").read_text())
    if diagnostics["lodo_errors"]:
        diagnostics["lodo_failures"] = [
            {"donor": roster[int(i) - 1], "reason": reason}
            for i, reason in diagnostics["lodo_errors"].items()
        ]
    if cfg["method"] == "lemur":
        full = (frame.fit_id == 0) & (frame.solver == "lemur")
        refits = frame[(frame.fit_id != 0) & (frame.solver == "lemur")]
        complete = refits[refits.status == "estimated"].groupby("gene").size()
        missing_interval = (
            full
            & (frame.status == "estimated")
            & ~frame.gene.isin(complete[complete == len(tested_donors)].index)
        )
        frame.loc[missing_interval, "status"] = "failed"
        frame.loc[missing_interval, ["effect", "p_value"]] = np.nan
    _adjust_families(frame, cfg["method"], len(genes))
    primary = frame[frame.solver == cfg["method"]]
    baseline = primary[primary.fit_id == 0].set_index("gene").sort_index()
    refits = primary[primary.fit_id != 0]
    expected = {roster.index(d) + 1 for d in tested_donors}
    if set(refits.fit_id) != expected:
        raise ValueError("LODO donor roster mismatch")
    indexed = {g: v for g, v in refits.groupby("gene")}
    rows = []
    for g, base in baseline.iterrows():
        fit = indexed[g]
        ok = fit[fit.status == "estimated"]
        rows.append(
            _gene_result(genes[g - 1], base, ok, roster, len(expected), cfg["method"])
        )
        # Preserve every actual frozen-solver refit for prospective ADR-30 scoring.
        rows[-1]["donor_refits"] = [
            {
                "omitted_unit": roster[int(r.fit_id) - 1],
                "log2fc": finite(r.effect),
                "p_value": finite(r.p_value),
                "q_value": finite(r.q_value),
                "estimate_status": r.status,
            }
            for r in fit.itertuples()
        ]
    sensitivity = []
    for r in frame[(frame.fit_id == 0) & (frame.solver != cfg["method"])].itertuples():
        sensitivity.append(
            dict(
                gene_id=genes[r.gene - 1],
                solver=r.solver,
                estimate_status=r.status,
                effect=finite(r.effect),
                p_value=finite(r.p_value),
                q_value=finite(r.q_value),
            )
        )
    return rows, sensitivity, diagnostics


def run_m2(op, paths, params, outputs):
    p = PARAMETERS[op].model_validate(params)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        with open_h5ad(paths["expression"]) as source:
            cfg, genes, units, donors = _prepare(source, p, op, root)
        run_r("scrna_dreamlet.R", root, root)
        rows, sensitivity, diagnostics = _summarize(root, cfg, genes, units)
    columns = [
        "gene_id",
        "effect",
        "standard_error",
        "ci_low",
        "ci_high",
        "p_value",
        "q_value",
    ]
    sidecar = dict(
        axis_labels={"x": "Gene", "y": "Log2 fold change"},
        sample_count=int((units.profile_status == "observed").sum()),
        donor_count=int(donors),
        transformations=[
            "Log2 fold change and 95% intervals, first 4096 genes in input order"
        ],
        columns=columns,
        rows=[[r[c] for c in columns] for r in rows[:4096]],
    )
    result = dict(
        operation=op,
        method=cfg["method"],
        status="completed"
        if any(r["estimate_status"] == "estimated" for r in rows)
        else "no_estimable_genes",
        input_sha256={"expression": source_digest(paths["expression"])},
        calibration_status="uncalibrated_L1",
        evidence_level="L1",
        clinical_release_allowed=False,
        parameters=p.model_dump(),
        design=cfg["design"],
        donor_count=int(donors),
        profile_inventory=units.to_dict("records"),
        donor_identity_basis="declared in supplied metadata",
        adjustment="BH within selected population",
        effect_scale="log2_fold_change",
        interval=diagnostics["interval"],
        diagnostics=diagnostics,
        rows=rows,
        sensitivity=sensitivity,
    )
    if "categorical_levels" in cfg:
        result["categorical_levels"] = cfg["categorical_levels"]
    files = {
        "result": outputs / "result.json",
        "plot_sidecar": outputs / "plot_sidecar.json",
    }
    files["result"].write_bytes(canonical_json(result, max_bytes=B1_RESULT_MAX_BYTES))
    files["plot_sidecar"].write_bytes(canonical_json(sidecar))
    return files
