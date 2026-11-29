"""Section-aware BANKSY domains, RCTD and Cell2location on staged raw counts."""

from __future__ import annotations

import importlib
import json
import math
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
from scipy import sparse
from scipy.io import mminfo, mmread
from scipy.spatial import cKDTree
from scipy.stats import t as student_t
from sklearn.metrics import adjusted_rand_score, normalized_mutual_info_score

Row = Mapping[str, Any]


def _label(row: Row, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing or invalid {key}")
    return value


def spatial_replication(
    spots: Sequence[Row], *, arm_key: str = "arm"
) -> dict[str, Any]:
    """Count declared biological donors, validate nesting and plan whole deletions."""
    section_owners: dict[str, str] = {}
    donor_arms: dict[str, str | None] = {}
    donor_sections: dict[str, set[str]] = defaultdict(set)
    identifiers: set[str] = set()
    for row in spots:
        donor, section = _label(row, "donor_id"), _label(row, "section_id")
        sid = _label(row, "spot_id")
        if sid in identifiers:
            raise ValueError("duplicate spot_id")
        identifiers.add(sid)
        if section_owners.setdefault(section, donor) != donor:
            raise ValueError("section_id assigned to multiple donors")
        arm = _label(row, arm_key) if row.get(arm_key) is not None else None
        if donor_arms.setdefault(donor, arm) != arm:
            raise ValueError("inconsistent arm within donor")
        donor_sections[donor].add(section)
    if not spots:
        raise ValueError("no spots")
    arms = Counter(arm for arm in donor_arms.values() if arm is not None)
    group_ready = (
        None not in donor_arms.values() and len(arms) == 2 and min(arms.values()) >= 3
    )
    deletions = (
        {d: sorted(donor_sections[d]) for d in sorted(donor_arms)}
        if len(donor_arms) >= 4
        else {}
    )
    return {
        "n_donors": len(donor_arms),
        "n_sections": len(section_owners),
        "donors_per_arm": dict(sorted(arms.items())),
        "donor_arms": donor_arms,
        "sections_by_donor": {d: sorted(v) for d, v in sorted(donor_sections.items())},
        "group_comparison_eligible": group_ready,
        "claim_ceiling": (
            "donor_level_exploratory_association"
            if group_ready
            else "within_section_spatial_pattern"
        ),
        "lodo_eligible": bool(deletions),
        "deletion_sections": deletions,
    }


def _safe_neighbors(spots: Sequence[Row], masks: Sequence[Row], requested: int) -> int:
    """Find a single legal BANKSY k, including all ties an R kNN may choose."""
    from shapely.geometry import LineString, shape
    from shapely.prepared import prep

    groups: dict[tuple[str, ...], list[tuple[float, float]]] = defaultdict(list)
    keys = ("donor_id", "section_id", "tissue_mask_id")
    geometry = {
        tuple(str(r[k]) for k in keys): prep(shape(r["geometry"])) for r in masks
    }
    for r in spots:
        groups[tuple(str(r[k]) for k in keys)].append((r["x"], r["y"]))
    k = min(requested, min(map(len, groups.values())) - 1)
    for key, coordinates in groups.items():
        if k < 1:
            break
        xy = np.asarray(coordinates, dtype=float)
        if len(set(coordinates)) != len(xy):
            raise ValueError("BANKSY requires distinct coordinates within each mask")
        tree = cKDTree(xy)
        distances, _ = tree.query(xy, k=k + 1)
        for i, (point, radii) in enumerate(zip(xy, distances, strict=True)):
            if k == 0:
                break
            radius = np.nextafter(radii[k], np.inf)
            for j in tree.query_ball_point(point, radius):
                if i != j and not geometry[key].covers(LineString([point, xy[j]])):
                    # Exclude every possible tie at the first illegal distance.
                    length = np.linalg.norm(xy[j] - point)
                    k = min(k, int(np.sum(radii[1:] < length * (1 - 1e-12))))
    if k < 1:
        raise ValueError("no mask-safe BANKSY neighborhood for every spot")
    return k


def _reference(reference: Path) -> tuple[Any, list[str], list[dict[str, Any]]]:
    for member in ("cells.parquet", "genes.parquet", "counts.mtx"):
        path = reference / member
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2**31:
            raise ValueError("unbounded or invalid spatial reference member")
    n_genes, n_cells, nnz, fmt, field, symmetry = mminfo(reference / "counts.mtx")
    if (
        not 1 <= n_cells <= 500000
        or not 1 <= n_genes <= 100000
        or nnz > 50_000_000
        or (fmt, field, symmetry) != ("coordinate", "integer", "general")
    ):
        raise ValueError("invalid or over-budget spatial reference header")
    for filename, n in (("cells.parquet", n_cells), ("genes.parquet", n_genes)):
        metadata = pq.ParquetFile(reference / filename).metadata
        if (
            metadata.num_rows != n
            or sum(
                metadata.row_group(i).total_byte_size
                for i in range(metadata.num_row_groups)
            )
            > 2**30
        ):
            raise ValueError("invalid spatial reference metadata dimensions or size")
    cells = pq.read_table(
        reference / "cells.parquet", columns=["cell_id", "cell_type"]
    ).to_pylist()
    genes = pq.read_table(reference / "genes.parquet")["gene_id"].to_pylist()
    ids = [_label(row, "cell_id") for row in cells]
    types = {_label(row, "cell_type") for row in cells}
    if len(set(ids)) != len(ids) or len(types) < 2:
        raise ValueError(
            "reference requires unique cell IDs and at least two cell types"
        )
    if (
        not genes
        or len(set(genes)) != len(genes)
        or not all(isinstance(g, str) and g.strip() for g in genes)
    ):
        raise ValueError("invalid reference gene identifiers")
    counts = sparse.csr_matrix(mmread(reference / "counts.mtx")).T.tocsr()
    if counts.shape != (len(cells), len(genes)) or (
        not np.isfinite(counts.data).all()
        or np.any(counts.data < 0)
        or np.any(counts.data != np.floor(counts.data))
    ):
        raise ValueError("reference must contain aligned nonnegative integer counts")
    if np.any(np.asarray(counts.sum(axis=1)).ravel() == 0):
        raise ValueError("empty reference library")
    return counts, genes, cells


def _cuda_available() -> bool:
    try:
        return bool(importlib.import_module("torch").cuda.is_available())
    except (ImportError, OSError):
        return False


def _cell2location(
    counts: Any,
    genes: list[str],
    spots: Sequence[Row],
    reference: Path,
    *,
    accelerator: str,
    epochs: int,
    expected_cells_per_spot: float,
    seed: int,
) -> dict[str, Any]:
    """Fit a spatial abundance model using observed reference type means."""
    import pandas as pd

    ad = importlib.import_module("anndata")
    model_class = importlib.import_module("cell2location.models").Cell2location
    scvi = importlib.import_module("scvi")
    scvi.settings.seed = seed
    ref_counts, ref_genes, cells = _reference(reference)
    ref_index = dict(zip(ref_genes, range(len(ref_genes)), strict=True))
    shared = [g for g in genes if g in ref_index]
    types = np.array([r["cell_type"] for r in cells])
    signatures = pd.DataFrame(
        {
            t: np.asarray(ref_counts[types == t].mean(axis=0)).ravel()
            for t in sorted(set(types))
        },
        index=ref_genes,
    ).loc[shared]
    spatial_index = pd.Index(genes)
    signatures = signatures.loc[signatures.sum(axis=1) > 0]
    if signatures.empty or (signatures.sum(axis=0) <= 0).any():
        raise ValueError("insufficient shared expressed reference genes")
    obs = pd.DataFrame(spots).set_index("spot_id")
    dataset = ad.AnnData(
        X=counts[:, spatial_index.get_indexer(signatures.index)].astype(np.float32),
        obs=obs,
        var=pd.DataFrame(index=signatures.index),
    )
    model_class.setup_anndata(dataset, batch_key="section_id")
    model = model_class(
        dataset,
        cell_state_df=signatures,
        N_cells_per_location=expected_cells_per_spot,
        detection_alpha=20,
    )
    model.train(
        max_epochs=epochs,
        batch_size=min(512, len(spots)),
        train_size=1,
        accelerator=accelerator,
        device="auto",
        logger=False,
        enable_checkpointing=False,
        enable_progress_bar=False,
    )
    fitted = model.export_posterior(
        dataset,
        sample_kwargs={
            "num_samples": 64,
            "batch_size": min(512, len(spots)),
            "accelerator": accelerator,
            "device": "auto",
        },
    )
    abundance = np.asarray(fitted.obsm["means_cell_abundance_w_sf"])
    if abundance.shape != (len(spots), len(signatures.columns)) or (
        not np.isfinite(abundance).all() or np.any(abundance < 0)
    ):
        raise ValueError("invalid Cell2location posterior abundance")
    return {
        "weights": {
            row["spot_id"]: dict(zip(signatures.columns, values.tolist(), strict=True))
            for row, values in zip(spots, abundance, strict=True)
        },
        "diagnostics": {
            "accelerator": accelerator,
            "epochs": epochs,
            "n_shared_genes": len(signatures),
            "weight_scale": "posterior_mean_cell_abundance",
            "reference_signatures": "type_mean",
            "expected_cells_per_spot": expected_cells_per_spot,
        },
    }


def _r_fit(stage: Path, config: dict[str, Any]) -> dict[str, Any]:
    r = shutil.which("Rscript")
    if r is None:
        raise RuntimeError("Rscript unavailable")
    driver = Path(__file__).with_name("r") / "spatial_banksy_rctd.R"
    with tempfile.TemporaryDirectory(prefix="spatial-domain-") as tempdir:
        temp = Path(tempdir)
        (temp / "request.json").write_text(json.dumps(config, allow_nan=False))
        proc = subprocess.run(
            [r, "--vanilla", str(driver), str(stage.resolve()), str(temp)],
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr[-1800:].strip() or "R worker failed")
        result_path = temp / "result.json"
        if result_path.stat().st_size > 250_000_000:
            raise RuntimeError("spatial worker output exceeds 250 MB budget")
        result = json.loads(result_path.read_text())
        if config["method"] == "rctd" and not result["weights"]:
            result.update(
                status="unavailable",
                reason="RCTD returned no estimable spots",
                weights={},
            )
        return result


def _agreement(
    spots: Sequence[Row],
    assignments: Mapping[str, str],
    key: str,
) -> dict[str, Any]:
    strata: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    truth, pred = [], []
    contingency: dict[str, Counter[str]] = defaultdict(Counter)
    for row in spots:
        if row["spot_id"] in assignments:
            strata[row["donor_id"], row["section_id"]][assignments[row["spot_id"]]] += 1
        if row.get(key) is not None and row["spot_id"] in assignments:
            label = str(row[key])
            domain = assignments[row["spot_id"]]
            truth.append(label)
            pred.append(domain)
            contingency[label][domain] += 1
    return {
        "donor_section_contingency": [
            {"donor_id": d, "section_id": s, "domain_counts": dict(v)}
            for (d, s), v in sorted(strata.items())
        ],
        "annotation_key": key,
        "n_annotated": len(truth),
        "contingency": {k: dict(v) for k, v in sorted(contingency.items())},
        "ari": float(adjusted_rand_score(truth, pred)) if len(truth) >= 2 else None,
        "nmi": float(normalized_mutual_info_score(truth, pred))
        if len(truth) >= 2
        else None,
    }


def _donor_endpoints(
    spots: Sequence[Row], fit: dict[str, Any]
) -> dict[str, dict[str, float]]:
    """Average within each section and then equally weight sections within donor."""
    assignments = fit.get("assignments", {})
    endpoints = sorted(set(assignments.values()))
    section_sums: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    section_n: Counter[tuple[str, str]] = Counter()
    for row in spots:
        sid = row["spot_id"]
        values = fit.get("weights", {}).get(sid)
        if sid in assignments:
            values = {k: float(assignments[sid] == k) for k in endpoints}
        if values:
            section_key = (row["donor_id"], row["section_id"])
            section_sums[section_key].update(values)
            section_n[section_key] += 1
    donor_sections: dict[str, list[dict[str, float]]] = defaultdict(list)
    for (donor, section), total in section_sums.items():
        donor_sections[donor].append(
            {k: x / section_n[donor, section] for k, x in total.items()}
        )
    return {
        d: {k: float(np.mean([s[k] for s in sections])) for k in sections[0]}
        for d, sections in donor_sections.items()
    }


def _fit_contrast(
    values: dict[str, dict[str, float]],
    arms: dict[str, str],
    donors: list[str],
    units: str,
    groups: list[str],
) -> dict[str, Any]:
    from rna_kernels.network_inputs import bh_adjust

    keys = sorted(values[donors[0]])
    by_arm = [
        np.array([[values[d][k] for k in keys] for d in donors if arms[d] == a])
        for a in groups
    ]
    # Center on the same donor so a constant endpoint gives exactly zero.
    by_arm = [m - by_arm[0][0] for m in by_arm]
    effects = by_arm[1].mean(axis=0) - by_arm[0].mean(axis=0)
    a, b = [
        np.where(np.ptp(m, axis=0) == 0, 0.0, m.var(axis=0, ddof=1) / len(m))
        for m in by_arm
    ]
    variance = a + b
    rows: list[dict[str, Any]] = []
    for idx, endpoint in enumerate(keys):
        var = float(variance[idx])
        p = None
        if var > 0 and np.isfinite(var):
            df = var**2 / (
                a[idx] ** 2 / (len(by_arm[0]) - 1) + b[idx] ** 2 / (len(by_arm[1]) - 1)
            )
            p = float(2 * student_t.sf(abs(effects[idx]) / np.sqrt(var), df))
        rows.append(
            {
                "endpoint": endpoint,
                "effect": float(effects[idx]),
                "units": units,
                "variance": var,
                "p": p,
                "q": None,
                "status": "fitted" if p is not None else "degenerate_variance",
            }
        )
    adjusted = bh_adjust([1.0 if row["p"] is None else row["p"] for row in rows])
    for row, q in zip(rows, adjusted, strict=True):
        if row["p"] is not None:
            row["q"] = q
    return {
        "group_effect": dict(zip(keys, effects.tolist(), strict=True)),
        "group_fit": rows,
    }


def _replicated_fit(
    spots: Sequence[Row],
    fit: dict[str, Any],
    replication: dict[str, Any],
    run_lodo: bool,
    comparative: bool = False,
    numerator: str | None = None,
) -> dict[str, Any]:
    values = _donor_endpoints(spots, fit)
    observed = [
        row
        for row in spots
        if row["spot_id"] in fit.get("assignments", {})
        or row["spot_id"] in fit.get("weights", {})
    ]
    if not observed:
        return {}
    observed_sections = {(r["donor_id"], r["section_id"]) for r in observed}
    result: dict[str, Any] = {
        "donor_endpoints": values,
        "n_sections_with_estimates": len(observed_sections),
        "lodo_refits": [],
    }
    arms = replication["donor_arms"]
    donors = sorted(values)
    if len(donors) >= 4 and run_lodo:
        for dropped in donors:
            retained = [d for d in donors if d != dropped]
            result["lodo_refits"].append(
                {
                    "omitted_donor": dropped,
                    "omitted_sections": replication["sections_by_donor"][dropped],
                    "retained_donors": retained,
                    "mean": {
                        k: float(np.mean([values[d][k] for d in retained]))
                        for k in values[retained[0]]
                    },
                }
            )
        result["lodo_fit_scope"] = (
            "donor-level endpoint refit, fitted spot representation held fixed"
        )
    observed_arms = Counter(arms[d] for d in donors)
    if (
        comparative
        and replication["group_comparison_eligible"]
        and min(observed_arms.values()) >= 3
        and len(observed_arms) == 2
    ):
        ordered = sorted(observed_arms)
        if numerator is not None:
            if numerator not in ordered:
                raise ValueError("comparative numerator absent")
            ordered.sort(key=lambda x: x == numerator)
        result["contrast"] = {"numerator": ordered[1], "denominator": ordered[0]}
        units = fit.get("diagnostics", {}).get("weight_scale", "domain_spot_proportion")
        result.update(_fit_contrast(values, arms, donors, units, ordered))
        for refit in result["lodo_refits"]:
            refit.update(
                _fit_contrast(values, arms, refit["retained_donors"], units, ordered)
            )
    return result


def _deconvolve(
    stage: Path,
    config: dict[str, Any],
    counts: Any,
    genes: list[str],
    spots: Sequence[Row],
    *,
    allow_cpu: bool,
    expected_cells: float,
    epochs: int,
) -> dict[str, Any]:
    method = config["method"]
    cuda = _cuda_available() if method != "rctd" else False
    reason: str | None = None
    bounded_cpu = (
        allow_cpu
        and len(spots) <= 1000
        and len(genes) <= 4000
        and epochs <= 100
        and config["n_reference_cells"] <= 20000
        and config["n_reference_cell_types"] <= 64
        and len({r["section_id"] for r in spots}) == 1
    )
    if method != "rctd" and (cuda or bounded_cpu):
        try:
            result = _cell2location(
                counts,
                genes,
                spots,
                Path(config["reference"]),
                accelerator="gpu" if cuda else "cpu",
                epochs=epochs,
                expected_cells_per_spot=expected_cells,
                seed=config["seed"],
            )
            return {**result, "method": "cell2location"}
        except (ImportError, RuntimeError, OSError, AttributeError, TypeError) as exc:
            reason = f"Cell2location runtime failed: {str(exc)[-500:]}"
    elif method != "rctd":
        reason = (
            "CUDA unavailable; CPU Cell2location requires explicit "
            "bounded single-section opt-in"
        )
    config["method"] = "rctd"
    try:
        result = _r_fit(stage, config)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        result = {"status": "unavailable", "reason": str(exc)}
    return {**result, "method": "rctd", "cell2location_deferred_reason": reason}


def _aligned_assignments(primary, reduced):
    """Resolve arbitrary cluster labels using retained spots only."""
    from scipy.optimize import linear_sum_assignment

    if set(reduced) - set(primary):
        raise ValueError("foreign spot in domain refit")
    base = sorted(set(primary.values()))
    other = sorted(set(reduced.values()))
    overlap = np.zeros((len(base), len(other)), dtype=int)
    left = {v: i for i, v in enumerate(base)}
    right = {v: i for i, v in enumerate(other)}
    for spot, label in reduced.items():
        overlap[left[primary[spot]], right[label]] += 1
    rows, cols = linear_sum_assignment(overlap, maximize=True)
    if len(base) != len(other) or not np.all(overlap[rows, cols] > 0):
        return None
    optimum = overlap[rows, cols].sum()
    for row, col in zip(rows, cols, strict=True):
        alternative = overlap.copy()
        alternative[row, col] = -len(reduced) - 1
        a, b = linear_sum_assignment(alternative, maximize=True)
        if alternative[a, b].sum() == optimum:
            return None
    mapping = {other[j]: base[i] for i, j in zip(rows, cols, strict=True)}
    return {spot: mapping[v] for spot, v in reduced.items()}


def _refit_joint(primary, endpoints, data, options, admission):
    """Rerun learning on each remaining donor cohort before evaluating its contrast."""
    from rna_kernels.spatial_io import stage_spatial_inputs

    spots, counts, genes, masks = data
    for record in endpoints.get("lodo_refits", []):
        donor = record["omitted_donor"]
        indices = [i for i, r in enumerate(spots) if r["donor_id"] != donor]
        subset = [spots[i] for i in indices]
        with tempfile.TemporaryDirectory() as scratch:
            substage = stage_spatial_inputs(
                Path(scratch) / "refit",
                subset,
                counts[indices],
                genes,
                [r for r in masks if r["donor_id"] != donor],
            )
            from rna_kernels.spatial_io import _RawSpatialAdmission

            fit = run_spatial_domains_deconv(
                substage,
                **options,
                admission=_RawSpatialAdmission(
                    substage, admission.source_roots, options["reference"]
                ),
            )
        record.pop("group_effect", None)
        record["group_fit"] = []
        record.pop("mean", None)
        record["refit_method"] = fit["method"]
        record["refit_stage_sha256"] = fit["stage_manifest_sha256"]
        if fit["method"] != primary["method"]:
            record["missing_reason"] = "refit_method_changed"
            continue
        if options["method"] == "banksy":
            aligned = _aligned_assignments(primary["assignments"], fit["assignments"])
            if aligned is None or len(aligned) != len(indices):
                record["missing_reason"] = "refitted_domain_universe_changed"
                continue
            fit["assignments"] = aligned
        values = _donor_endpoints(subset, fit)
        if set(values) != set(record["retained_donors"]):
            record["missing_reason"] = "incomplete_donor_endpoints"
            continue
        contrast = endpoints["contrast"]
        groups = [contrast["denominator"], contrast["numerator"]]
        record.update(
            _fit_contrast(
                values,
                fit["replication"]["donor_arms"],
                sorted(values),
                endpoints["group_fit"][0]["units"],
                groups,
            )
        )
    endpoints["lodo_fit_scope"] = "whole-donor omission before spatial model fitting"


def _validate_options(
    method, rctd_mode, epochs, expected_cells_per_spot, k_neighbors, output_dir
):
    if method not in {"banksy", "rctd", "cell2location", "auto", "giotto"}:
        raise ValueError("unsupported spatial method")
    if rctd_mode not in {"full", "doublet", "multi"}:
        raise ValueError("unsupported RCTD mode")
    if (
        not 1 <= epochs <= 30000
        or not math.isfinite(expected_cells_per_spot)
        or expected_cells_per_spot <= 0
    ):
        raise ValueError("invalid training budget or cell abundance prior")
    if not 1 <= k_neighbors <= 50:
        raise ValueError("invalid neighborhood size")
    if method == "giotto" and output_dir is None:
        raise ValueError("Giotto RDS export requires output_dir")


def run_spatial_domains_deconv(
    stage: Path | str,
    *,
    method: str = "banksy",
    admission: Any = None,
    reference: Path | str | None = None,
    rctd_mode: str = "full",
    allow_cpu_cell2location: bool = False,
    expected_cells_per_spot: float = 8,
    epochs: int = 100,
    annotation_key: str = "histology_label",
    arm_key: str = "arm",
    run_lodo: bool = False,
    comparative: bool = False,
    numerator: str | None = None,
    seed: int = 1729,
    output_dir: Path | str | None = None,
    k_neighbors: int = 15,
) -> dict[str, Any]:
    """Fit on a verified stage and preserve partial or failed estimates."""
    from rna_kernels.spatial_io import read_spatial_inputs, require_admitted_stage

    _validate_options(
        method, rctd_mode, epochs, expected_cells_per_spot, k_neighbors, output_dir
    )
    stage = Path(stage)
    require_admitted_stage(stage, admission, reference)
    spots, counts, genes, masks = read_spatial_inputs(stage)
    replication = spatial_replication(spots, arm_key=arm_key)
    if comparative and not replication["group_comparison_eligible"]:
        raise ValueError("insufficient independent donors per arm")
    config: dict[str, Any] = {
        "method": method,
        "rctd_mode": rctd_mode,
        "seed": seed,
        "output_dir": str(Path(output_dir).resolve())
        if output_dir is not None
        else None,
    }
    if method == "banksy":
        config["k_neighbors"] = _safe_neighbors(spots, masks, k_neighbors)
    if method in {"banksy", "giotto"}:
        try:
            fit = _r_fit(stage, config)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            fit = {"status": "unavailable", "reason": str(exc)}
    else:
        if reference is None:
            raise ValueError(
                "deconvolution requires a staged annotated raw-count reference"
            )
        config["reference"] = str(Path(reference).resolve())
        _, _, cells = _reference(Path(reference))
        config["n_reference_cells"] = len(cells)
        config["n_reference_cell_types"] = len({row["cell_type"] for row in cells})
        fit = _deconvolve(
            stage,
            config,
            counts,
            genes,
            spots,
            allow_cpu=allow_cpu_cell2location,
            expected_cells=expected_cells_per_spot,
            epochs=epochs,
        )
    assignments = fit.get("assignments", {})
    agreement = _agreement(spots, assignments, annotation_key) if assignments else {}
    endpoints = _replicated_fit(
        spots, fit, replication, run_lodo, comparative, numerator
    )
    if (
        comparative
        and run_lodo
        and endpoints.get("group_fit")
        and fit.get("method", method) in {"banksy", "cell2location"}
    ):
        fit["method"] = fit.get("method", method)
        _refit_joint(
            fit,
            endpoints,
            (spots, counts, genes, masks),
            {
                "method": fit["method"],
                "reference": reference,
                "seed": seed,
                "epochs": epochs,
                "expected_cells_per_spot": expected_cells_per_spot,
                "arm_key": arm_key,
                "allow_cpu_cell2location": allow_cpu_cell2location,
                "k_neighbors": k_neighbors,
            },
            admission,
        )
    return {
        "claim_scope": replication["claim_ceiling"]
        if any(r["p"] is not None for r in endpoints.get("group_fit", []))
        else "within_section_spatial_pattern",
        "schema": "devbench.spatial-domains-deconv/1",
        "count_source_roots": admission.source_roots,
        "stage_manifest_sha256": admission.stage,
        "status": "executed",
        "method": method,
        "requested_method": method,
        "assignments": {},
        "weights": {},
        "diagnostics": {},
        **fit,
        "contingency": agreement.get("contingency", {}),
        "annotation_agreement": agreement,
        "replication": replication,
        **endpoints,
        "clinical_release_allowed": False,
        "evidence_level": "L1",
    }
