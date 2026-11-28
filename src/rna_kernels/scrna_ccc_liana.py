"""LIANA+ donor-wise complex ranks and MultiNicheNet differential activity."""

from __future__ import annotations

import json
import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field, model_validator
from scipy import sparse
from scipy.io import mmwrite

from devbench.core._files import read_bounded_file, read_bounded_json
from devbench.core.rna_pathway_analysis import Identifier
from devbench.core.scientific_types import FrozenContract
from devbench.core.scrna_ccc import read_bounded_assay
from rna_kernels.m2_contract import write_wave4_outputs


class LianaParameters(FrozenContract):
    donor_key: Identifier = "donor_id"
    cell_type_key: Identifier = "cell_type"
    normalization: Literal["library_size_log1p"] = "library_size_log1p"
    min_cells: int = Field(default=5, ge=2, le=10000)
    expr_prop: float = Field(default=0.1, gt=0, le=1)
    permutations: int = Field(default=1000, ge=10, le=10000)
    seed: int = Field(default=1337, ge=0, lt=2**31)


class MultiNicheNetParameters(FrozenContract):
    donor_key: Identifier = "donor_id"
    cell_type_key: Identifier = "cell_type"
    condition_key: Identifier = "condition"
    baseline_condition: str = Field(min_length=1, max_length=160)
    target_condition: str = Field(min_length=1, max_length=160)
    min_cells: int = Field(default=10, ge=2, le=10000)
    seed: int = Field(default=1, ge=0, lt=2**31)


PARAMETERS = {
    "scrna_ccc_liana": LianaParameters,
    "scrna_multinichenet": MultiNicheNetParameters,
}


class Interaction(FrozenContract):
    ligand_complex: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    receptor_complex: tuple[Identifier, ...] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def distinguish_subunits(self):
        for side in (self.ligand_complex, self.receptor_complex):
            if len(side) != len(set(side)) or any("_" in gene for gene in side):
                raise ValueError("Ambiguous or repeated LIANA complex subunit symbol")
        return self


class LRReference(FrozenContract):
    species: Identifier
    version: Identifier
    interactions: tuple[Interaction, ...] = Field(min_length=1, max_length=100000)


class TargetEdge(FrozenContract):
    ligand: Identifier
    target: Identifier
    weight: float = Field(gt=0)


class NicheReference(LRReference):
    ligand_targets: tuple[TargetEdge, ...] = Field(min_length=1, max_length=1000000)


def _resource(reference, features):
    live = []
    for edge in reference.interactions:
        if set(edge.ligand_complex + edge.receptor_complex) <= features:
            live.append(
                (
                    "_".join(sorted(edge.ligand_complex)),
                    "_".join(sorted(edge.receptor_complex)),
                )
            )
    if len(live) != len(set(live)) or not live:
        raise ValueError("Curated interactions must be distinct with measured subunits")
    return pd.DataFrame(live, columns=["ligand", "receptor"])


def _metadata(data, keys):
    if len(set(keys)) != len(keys) or not set(keys) <= set(data.obs):
        raise ValueError("Missing or aliased donor, cell-type or condition column")
    meta = data.obs.loc[:, keys].copy()
    if meta.isna().any().any() or not all(
        isinstance(value, str) and value.strip()
        for col in keys
        for value in meta[col].unique()
    ):
        raise ValueError("Missing or invalid biological-unit or category identity")
    if meta[keys[0]].nunique() < 2 or meta[keys[1]].nunique() < 2:
        raise ValueError(
            "Communication requires at least two donors and two cell types"
        )
    return meta


def _liana(data, spec, resource):
    import liana as li

    meta = _metadata(data, [spec.donor_key, spec.cell_type_key])
    frames = []
    skipped = 0
    for _, observations in meta.groupby(spec.donor_key, observed=True, sort=True):
        eligible = observations[spec.cell_type_key].value_counts()
        keep = observations[spec.cell_type_key].isin(
            eligible.index[eligible >= spec.min_cells]
        )
        if observations.loc[keep, spec.cell_type_key].nunique() < 2:
            skipped += 1
            continue
        subset = data[observations.index[keep]].copy()
        subset.obs[spec.cell_type_key] = (
            subset.obs[spec.cell_type_key]
            .astype("category")
            .cat.remove_unused_categories()
        )
        ranks = li.mt.rank_aggregate(
            subset,
            groupby=spec.cell_type_key,
            resource=resource.copy(),
            use_raw=False,
            min_cells=spec.min_cells,
            expr_prop=spec.expr_prop,
            n_perms=spec.permutations,
            seed=spec.seed,
            n_jobs=1,
            inplace=False,
            verbose=False,
        )
        identity = ["source", "target", "ligand_complex", "receptor_complex"]
        if ranks.duplicated(identity).any():
            raise ValueError("LIANA emitted duplicate within-donor candidates")
        frames.append(ranks[identity + ["magnitude_rank", "specificity_rank"]])
    rows = []
    if frames:
        for labels, ranks in pd.concat(frames).groupby(
            identity, observed=True, sort=True
        ):
            if len(ranks) < 2:
                continue
            values = ranks[["magnitude_rank", "specificity_rank"]].to_numpy()
            if not np.isfinite(values).all() or np.any((values < 0) | (values > 1)):
                raise ValueError("Nonfinite or invalid LIANA aggregate rank")
            rows.append(
                dict(
                    zip(
                        ["sender", "receiver", "ligand_complex", "receptor_complex"],
                        labels,
                        strict=True,
                    )
                )
                | {
                    "score": float(np.median(values[:, 0])),
                    "specificity_rank": float(np.median(values[:, 1])),
                    "donors_observed": len(ranks),
                }
            )
    return {
        "rows": rows,
        "package_version": version("liana"),
        "methods": [m.method_name for m in li.mt.rank_aggregate.methods],
        "donors_below_cell_threshold": skipped,
        "relation": "curated_complex_coexpression",
        "rank_definition": "Median donor-wise robust rank (lower is stronger).",
        "subunit_policy": "All subunits measured, LIANA limiting-subunit rule.",
    }


def _multinichenet(data, spec, resource, ref):
    keys = [spec.donor_key, spec.cell_type_key, spec.condition_key]
    meta = _metadata(data, keys)
    meta.columns = ["donor", "cell_type", "condition"]
    if {spec.baseline_condition, spec.target_condition} != set(
        meta.condition
    ) or spec.baseline_condition == spec.target_condition:
        raise ValueError("MultiNicheNet requires exactly the two declared conditions")
    if meta.groupby("donor", observed=True).condition.nunique().max() != 1:
        raise ValueError(
            "MultiNicheNet unpaired contrast requires donors unique to each condition"
        )
    sizes = meta.groupby(["condition", "cell_type", "donor"], observed=True).size()
    coverage = (
        sizes[sizes >= spec.min_cells]
        .groupby(level=["condition", "cell_type"], observed=True)
        .size()
    )
    coverage = coverage.reindex(
        pd.MultiIndex.from_product([meta.condition.unique(), meta.cell_type.unique()]),
        fill_value=0,
    )
    if coverage.min() < 3:
        raise ValueError(
            "MultiNicheNet needs three donors per condition for each analyzed cell type"
        )
    if any(
        len(side) > 1
        for e in ref.interactions
        for side in (e.ligand_complex, e.receptor_complex)
    ):
        raise ValueError(
            "MultiNicheNet requires a gene-resolved prior for ligands and receptors"
        )
    targets = pd.DataFrame([edge.model_dump() for edge in ref.ligand_targets])
    if targets.duplicated(["ligand", "target"]).any():
        raise ValueError("Duplicate ligand-target prior edge")
    targets = targets[
        targets.ligand.isin(resource.ligand) & targets.target.isin(data.var_names)
    ]
    if targets.empty or targets.ligand.nunique() * targets.target.nunique() > 8000000:
        raise ValueError(
            "No measured ligand-target prior or prior matrix exceeds budget"
        )
    # Use synthetic factor levels within R to avoid ambiguous contrast expressions.
    cells = sorted(meta.cell_type.unique())
    cell_names = {c: f"T{i}" for i, c in enumerate(cells)}
    donors = {d: f"D{i}" for i, d in enumerate(sorted(meta.donor.unique()))}
    meta = meta.assign(
        donor=meta.donor.map(donors),
        cell_type=meta.cell_type.map(cell_names),
        condition=meta.condition.map(
            {spec.baseline_condition: "Baseline", spec.target_condition: "Target"}
        ),
    )
    with tempfile.TemporaryDirectory() as scratch:
        tmp = Path(scratch).resolve()
        mmwrite(tmp / "counts.mtx", sparse.coo_matrix(data.X.T))
        # R receives fixed filenames and a fixed contrast. All labels are data.
        (tmp / "genes.json").write_text(json.dumps(list(data.var_names)))
        meta.to_csv(tmp / "metadata.csv", index=False)
        resource.to_csv(tmp / "lr.csv", index=False)
        targets.to_csv(tmp / "targets.csv", index=False)
        script = Path(__file__).with_name("r") / "scrna_multinichenet.R"
        proc = subprocess.run(
            [
                "Rscript",
                "--vanilla",
                str(script),
                scratch,
                str(spec.min_cells),
                str(spec.seed),
            ],
            stdin=subprocess.DEVNULL,
            timeout=3600,
        )
        if proc.returncode == 42:
            raise ImportError("multinichenetr_unavailable", name="multinichenetr")
        proc.check_returncode()
        fit = read_bounded_json(tmp / "fit.json", 32000000)
    names = {v: k for k, v in cell_names.items()}
    for row in fit["rows"]:
        row["sender"], row["receiver"] = names[row["sender"]], names[row["receiver"]]
        row["contrast"] = f"{spec.target_condition} versus {spec.baseline_condition}"
        if not all(
            isfinite_number(row[k])
            for k in ("score", "receiver_activity", "target_weight")
        ):
            raise ValueError("Nonfinite MultiNicheNet candidate score")
    return {
        **fit,
        "relation": "differential_candidate_signaling_with_receiver_target_activity",
        "replication": "edgeR donor pseudobulk by condition and cell type",
        "minimum_donors_per_condition_cell_type": int(coverage.min()),
    }


def isfinite_number(value):
    return type(value) in (float, int) and bool(np.isfinite(value))


def run_m2(op, paths, params, outputs, *, epistemic_purpose):
    if epistemic_purpose == "confirmatory":
        raise ValueError("Communication fits are exploratory")
    spec = PARAMETERS[op].model_validate(params)
    liana = op == "scrna_ccc_liana"
    obs_columns = [spec.donor_key, spec.cell_type_key]
    if not liana:
        obs_columns.append(spec.condition_key)
    data = read_bounded_assay(
        paths["expression" if liana else "counts"], obs_columns, raw_counts=not liana
    )
    ref = (LRReference if liana else NicheReference).model_validate_json(
        read_bounded_file(paths["reference"], 32000000)
    )
    resource = _resource(ref, set(data.var_names))
    method = "LIANA+" if liana else "MultiNicheNet"
    try:
        fit = (
            _liana(data, spec, resource)
            if liana
            else _multinichenet(data, spec, resource, ref)
        )
        status = "completed" if fit["rows"] else "no_estimable_results"
    except ImportError as err:
        fit, status = (
            {"rows": [], "reason": f"package_unavailable:{err.name}"},
            "unavailable",
        )
    columns = (
        ["sender", "receiver", "ligand_complex", "receptor_complex", "score"]
        if liana
        else ["sender", "receiver", "ligand", "receptor", "target", "score"]
    )
    result = {
        **fit,
        "method": method,
        "status": status,
        "epistemic_purpose": epistemic_purpose,
        "evidence_relation": "coexpression_association",
        "contact_established": False,
        "causal": False,
        "reference_version": ref.version,
        "species": ref.species,
        "excluded_unmeasured_interactions": len(ref.interactions) - len(resource),
    }
    side = {
        "columns": columns,
        "rows": [[r[k] for k in columns] for r in fit["rows"][:4096]],
        "axis_labels": {
            "x": "Sender–receiver interaction",
            "y": "Median magnitude rank" if liana else "MultiNicheNet prioritization",
        },
        "sample_count": data.n_obs,
        "donor_count": data.obs[spec.donor_key].nunique(),
        "transformations": ["Within-donor LIANA ranks and median"]
        if liana
        else ["Donor-level pseudobulk DE and receiver ligand-target activity"],
    }
    return write_wave4_outputs(
        op, paths, spec.model_dump(mode="json"), outputs, result, side
    )
