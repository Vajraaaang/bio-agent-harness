"""Mounted donor-level Milo DA and neighborhood DE."""

from __future__ import annotations

import json
import tempfile
import warnings
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Literal, Self

import anndata as ad
import h5py
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import Field, model_validator
from scipy import sparse
from scipy.stats import false_discovery_control

from devbench.core._files import read_bounded_file
from devbench.core.expression_io import _open_element, _open_hdf5, open_h5ad
from devbench.core.hdf5_custody import validate_hdf5_tree
from rna_kernels.canonical import canonical_json
from rna_kernels.m2_contract import source_digest
from rna_kernels.scrna_qc_audit import SolverUnavailable, run_r
from rna_kernels.scrna_upstream_contract import Column, _FrozenParameters


class GraphParameters(_FrozenParameters):
    donor_key: Column = "donor"
    condition_key: Column = "condition"
    sample_key: Column | None = None
    site_key: Column | None = None
    covariates: list[Column] = Field(default_factory=list, max_length=16)
    reference: Column
    test: Column
    embedding_key: Literal["X_pca", "X_harmony", "X_scVI"] = "X_pca"
    k: Annotated[int, Field(ge=3, le=256)] = 20
    d: Annotated[int, Field(ge=1, le=128)] = 10
    prop: Annotated[float, Field(gt=0, le=1)] = 0.1
    seed: Annotated[int, Field(ge=0, lt=2**31)] = 0

    @model_validator(mode="after")
    def distinct(self) -> Self:
        keys = [self.donor_key, self.condition_key, *self.covariates]
        if self.sample_key and self.sample_key != self.donor_key:
            keys.append(self.sample_key)
        if self.site_key:
            keys.append(self.site_key)
        if len(keys) != len(set(keys)) or self.reference == self.test:
            raise ValueError("Duplicate model role or identical contrast levels")
        return self


class MiloParameters(GraphParameters):
    method: Literal["miloR", "pertpy"] = "miloR"
    fdr_weighting: Literal["graph-overlap", "k-distance"] = "graph-overlap"
    glmm_solver: Literal["HE-NNLS", "Fisher"] = "HE-NNLS"

    @model_validator(mode="before")
    @classmethod
    def comparator_weighting(cls, data):
        if (
            isinstance(data, dict)
            and data.get("method") == "pertpy"
            and "fdr_weighting" not in data
        ):
            return {**data, "fdr_weighting": "k-distance"}
        return data


class MiloDEParameters(GraphParameters):
    min_cells_per_sample: Annotated[int, Field(ge=1, le=1000)] = 3
    min_count: Annotated[int, Field(ge=1, le=1000)] = 3


PARAMETERS = {"scrna_milo_da": MiloParameters, "scrna_milode": MiloDEParameters}
_CHUNK = 8192


def _column(group, name, budget):
    if "/" in name:
        raise ValueError("Observation key must name a column")
    node = _open_element(group, name)
    size = validate_hdf5_tree(node, max_materialized_bytes=budget)
    return ad.io.read_elem(node), budget - size


def _specimens(obs, p):
    if obs.isna().any().any():
        raise ValueError("Missing design metadata")
    for key in ("donor", "condition", "sample", "site"):
        if key in obs:
            obs[key] = obs[key].astype(str)
            if obs[key].str.strip().eq("").any():
                raise ValueError("Empty biological unit or group label")
    if set(obs.condition) != {p.reference, p.test}:
        raise ValueError("Input conditions must match the frozen contrast")
    design = obs.drop_duplicates(ignore_index=True)
    if design["sample"].duplicated().any():
        raise ValueError(
            "A specimen must map to one donor and design row. "
            "Specify sample_key for longitudinal data."
        )
    if min(design.groupby("condition").donor.nunique()) < 2:
        raise ValueError("At least two independent donors per condition required")
    return design


def _design_rank(design, fixed, p):
    # Inert formula aliases preserve the original covariate types.
    widths = [
        1 if pd.api.types.is_numeric_dtype(design[k]) else design[k].nunique() - 1
        for k in fixed
    ]
    if any(width < 1 for width in widths):
        raise ValueError("Rank-deficient or saturated donor-level design")
    if len(design) * (1 + sum(widths)) > 8_000_000:
        raise ValueError("Specimen model matrix exceeds the fitting budget")
    columns = [np.ones(len(design))]
    for key in fixed:
        if key == "condition":
            columns.append((design.condition == p.test).to_numpy(float))
        elif pd.api.types.is_numeric_dtype(design[key]) and key != "donor":
            columns.append(design[key].to_numpy(float))
        else:
            columns.extend(
                pd.get_dummies(design[key], drop_first=True).to_numpy(float).T
            )
    matrix = np.column_stack(columns)
    if (
        not np.isfinite(matrix).all()
        or np.linalg.matrix_rank(matrix) != matrix.shape[1]
        or len(matrix) <= matrix.shape[1]
    ):
        raise ValueError("Rank-deficient or saturated donor-level design")
    return matrix.shape[1]


def _prepare_design(obs, p):
    """Choose fixed or random effects from specimen nesting and balance."""
    design = _specimens(obs, p)
    multiplicity = pd.crosstab(design.donor, design.condition)
    repeated = bool((multiplicity.sum(axis=1) > 1).any())
    paired = bool((multiplicity == 1).all().all())
    fixed = [k for k in design if k.startswith("cov_")]
    random = []
    if "site" in design:
        if (
            design.site.nunique() < 2
            or design.groupby("donor").site.nunique().max() > 1
        ):
            raise ValueError("Nested sites must contain disjoint donors")
        if design.groupby("site").condition.nunique().max() < 2:
            raise ValueError("Condition is confounded with site")
        random.append("site")
    if paired and not random:
        fixed.append("donor")
    elif repeated:
        random.append("donor")
    mode = "NB-GLMM" if random else "edgeR-QL"
    fixed.append("condition")
    return design, dict(
        milo_solver_mode=mode,
        fixed=fixed,
        random=random,
        n_donors=int(len(multiplicity)),
        design_rank=_design_rank(design, fixed, p),
    )


def _metadata_keys(p):
    mapping = {"donor": p.donor_key, "condition": p.condition_key}
    if p.sample_key:
        mapping["sample"] = p.sample_key
    if p.site_key:
        mapping["site"] = p.site_key
    mapping.update({f"cov_{i}": col for i, col in enumerate(p.covariates)})
    return mapping


def _stage_metadata(f, p, scratch):
    obs_group = _open_element(f, "obs")
    budget = 192 << 20
    names, budget = _column(obs_group, obs_group.attrs["_index"], budget)
    index = pd.Index(names)
    if not index.is_unique or index.hasnans:
        raise ValueError("Cell identities must be unique")
    mapping = _metadata_keys(p)
    cols = {}
    for alias, key in mapping.items():
        cols[alias], budget = _column(obs_group, key, budget)
    obs = pd.DataFrame(cols, index=index)
    if "sample" not in obs:
        obs["sample"] = obs.donor
    design, config = _prepare_design(obs, p)
    samples = pd.Index(design["sample"])
    sample_codes = samples.get_indexer(obs["sample"]) + 1
    pq.write_table(
        pa.Table.from_pandas(design, preserve_index=False),
        scratch / "design.parquet",
    )
    return index, config, sample_codes, len(design)


def stage_embedding(path, p, scratch):
    with _open_hdf5(path) as f:
        index, config, sample_codes, n_samples = _stage_metadata(f, p, scratch)
        if "obsm" not in f or p.embedding_key not in _open_element(f, "obsm"):
            raise ValueError("Frozen obsm embedding is unavailable")
        node = _open_element(f, "obsm/" + p.embedding_key)
        validate_hdf5_tree(node)
        if (
            not isinstance(node, h5py.Dataset)
            or node.dtype.kind not in "fiu"
            or node.ndim != 2
        ):
            raise ValueError("A dense numeric low-dimensional embedding is required")
        n = len(index)
        if (
            node.shape[0] != n
            or node.shape[1] < p.d
            or p.k >= n
            or n * p.d > 110_000_000
        ):
            raise ValueError("Embedding dimensions or graph exceed the mounted regime")
        if getattr(p, "fdr_weighting", None) == "k-distance" and n > 50000:
            raise ValueError("k-distance is restricted to small graphs")
        lo, hi = np.full(p.d, np.inf), np.full(p.d, -np.inf)
        for i in range(0, n, _CHUNK):
            block = node[i : i + _CHUNK, : p.d]
            if not np.isfinite(block).all():
                raise ValueError("Nonfinite embedding")
            lo, hi = np.minimum(lo, block.min(0)), np.maximum(hi, block.max(0))
            batch = {f"pc{j + 1}": block[:, j] for j in range(p.d)}
            batch["sample_index"] = sample_codes[i : i + len(block)]
            pq.write_table(pa.table(batch), scratch / f"emb-{i:012d}.parquet")
        if (hi == lo).any():
            raise ValueError("Collapsed embedding dimension")
    return index, dict(
        config, n_cells=n, n_samples=n_samples, parameters=p.model_dump()
    )


def _check_expression_metadata(obs, p, scratch):
    design = pd.read_parquet(scratch / "design.parquet")
    keys = {k: src for k, src in _metadata_keys(p).items() if src in obs}
    start = 0
    for path in sorted(scratch.glob("emb-*.parquet")):
        ids = pd.read_parquet(path, columns=["sample_index"]).iloc[:, 0].to_numpy() - 1
        cells = obs.iloc[start : start + len(ids)]
        for alias, key in keys.items():
            expected = design[alias].iloc[ids].astype(str).to_numpy()
            if not np.array_equal(cells[key].astype(str).to_numpy(), expected):
                raise ValueError("Expression and embedding specimen metadata disagree")
        start += len(ids)


def _stage_counts(path, index, p, scratch):
    with open_h5ad(path) as source:
        if not source.obs.index.equals(index):
            raise ValueError("Expression and embedding cell identities or order differ")
        _check_expression_metadata(source.obs, p, scratch)
        n, g = source.shape
        # miloDE performs many per-neighborhood fits and materializes DE tables.
        if n * g > 8_000_000:
            raise ValueError("Expression exceeds the mounted miloDE fitting regime")
        source.validate_sparse_storage()
        genes = source.var.index.tolist()
        pq.write_table(pa.table({"gene": genes}), scratch / "genes.parquet")
        pos = 0
        for batch in source.iter_rows():
            matrix = sparse.coo_matrix(batch.X)
            values = matrix.data
            if (
                not np.isfinite(values).all()
                or np.any(values < 0)
                or np.any(values != np.floor(values))
                or np.any(values > 2**31 - 1)
            ):
                raise ValueError("miloDE requires verified nonnegative integer counts")
            pq.write_table(
                pa.table(
                    {
                        "gene": matrix.col + 1,
                        "cell": matrix.row + pos + 1,
                        "count": values.astype(np.int32),
                    }
                ),
                scratch / f"expr-{pos:012d}.parquet",
            )
            pos += batch.X.shape[0]


def _pertpy(scratch, config):
    import scanpy as sc
    from pertpy.tools import Milo

    p = config["parameters"]
    if config["random"] or p["fdr_weighting"] != "k-distance":
        raise ValueError(
            "pertpy/pydeseq2 supports fixed designs with k-distance weighting"
        )
    meta = pd.read_parquet(scratch / "design.parquet")
    emb = pd.concat([pd.read_parquet(f) for f in sorted(scratch.glob("emb-*.parquet"))])
    obs = meta.iloc[emb.pop("sample_index").to_numpy() - 1].reset_index(drop=True)
    obs.index = pd.Index(np.arange(len(obs)).astype(str))
    obs["condition"] = pd.Categorical(
        obs.condition, categories=[p["reference"], p["test"]]
    )
    a = ad.AnnData(sparse.csr_matrix((len(obs), 0)), obs=obs)
    a.obsm["X_pca"] = emb.to_numpy()
    sc.pp.neighbors(a, n_neighbors=p["k"], use_rep="X_pca", random_state=p["seed"])
    milo = Milo()
    m = milo.load(a)
    milo.make_nhoods(m, prop=p["prop"], seed=p["seed"])
    milo.count_nhoods(m, sample_col="sample")
    with warnings.catch_warnings(record=True) as noted:
        warnings.simplefilter("always")
        milo.da_nhoods(m, design="~" + "+".join(config["fixed"]), solver="pydeseq2")
    v = m["milo"].var
    rows = pd.DataFrame(
        {
            "center_index": v.index_cell.astype(int) + 1,
            "effect": v.logFC,
            "p_value": v.PValue,
            "spatial_fdr": v.SpatialFDR,
        }
    )
    rows["q_value"] = false_discovery_control(rows.p_value)
    rows["neighborhood"] = np.arange(len(rows)) + 1
    return dict(
        rows=rows.to_dict("records"),
        n_nhoods=len(rows),
        milo_solver_mode="pertpy-pydeseq2-E4",
        package_versions={
            pkg: version(pkg) for pkg in ("pertpy", "pydeseq2", "scanpy")
        },
        warnings=sorted({str(w.message)[:300] for w in noted})[:32],
    )


def _validate_rows(rows, cells):
    if not rows:
        raise ValueError("Native fit returned no neighborhood diagnostics")
    for row in rows:
        if "center_index" in row:
            center = row.pop("center_index")
            if type(center) is not int or not 1 <= center <= len(cells):
                raise ValueError("Invalid neighborhood center")
            row["center_cell_id"] = str(cells[center - 1])
        if "spatial_fdr" not in row or (
            row["spatial_fdr"] is not None and not 0 <= row["spatial_fdr"] <= 1
        ):
            raise ValueError("Invalid graph-adjusted FDR")
        prob = row["p_value"]
        if prob is not None and not 0 <= prob <= row["q_value"] <= 1:
            raise ValueError("Invalid neighborhood probability")


def _fit(op, p, config, scratch):
    try:
        if isinstance(p, MiloParameters) and p.method == "pertpy":
            return _pertpy(scratch, config)
        (scratch / "config.json").write_bytes(canonical_json(config))
        run_r(
            "scrna_milode.R" if op == "scrna_milode" else "scrna_milo.R",
            scratch,
            scratch,
        )
        return json.loads(read_bounded_file(scratch / "fit.json", 64 << 20))
    except SolverUnavailable as error:
        if str(error) not in {"rscript_unavailable", "package_unavailable"}:
            raise
        reason = str(error)
    except ModuleNotFoundError as error:
        reason = "missing_" + str(error.name)
    return {
        "status": "runtime_unavailable",
        "reason": reason,
        "rows": [],
        "n_nhoods": None,
    }


def run_m2(op, paths, params, outputs):
    p = PARAMETERS[op].model_validate(params)
    expected = {"embedding", "expression"} if op == "scrna_milode" else {"embedding"}
    if set(paths) != expected:
        raise ValueError("Incorrect mounted Milo input ports")
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        scratch = Path(temp).resolve()
        cells, config = stage_embedding(paths["embedding"], p, scratch)
        if op == "scrna_milode":
            if config["random"]:
                raise ValueError("miloDE requires an estimable fixed design")
            _stage_counts(paths["expression"], cells, p, scratch)
        fit = _fit(op, p, config, scratch)
    rows = fit["rows"]
    if fit.get("status") != "runtime_unavailable":
        _validate_rows(rows, cells)
    n_fitted = sum(row["p_value"] is not None for row in rows)
    result = dict(config)
    result.update(
        fit,
        k=p.k,
        d=p.d,
        prop=p.prop,
        operation=op,
        evidence_level="L1",
        status=fit.get(
            "status", "completed" if n_fitted else "no_estimable_neighborhoods"
        ),
        n_estimated=n_fitted,
        calibration_status="uncalibrated_L1",
        clinical_release_allowed=False,
        fdr_weighting=getattr(p, "fdr_weighting", "miloDE_across_neighborhoods"),
        input_sha256={key: source_digest(path) for key, path in paths.items()},
    )
    cols = ["neighborhood", "effect", "p_value", "q_value", "spatial_fdr"]
    if op == "scrna_milode":
        cols.insert(1, "gene")
    side = {
        "axis_labels": {"x": "Neighborhood", "y": "Fitted condition effect"},
        "transformations": ["First 4096 rows in fitted order"],
        "sample_count": config["n_samples"],
        "donor_count": config["n_donors"],
        "columns": cols,
        "rows": [[r.get(c) for c in cols] for r in rows[:4096]],
    }
    if not rows:
        side.update(columns=["count"], rows=[[0]], transformations=["No fitted rows"])
    files = {
        "result": outputs / "result.json",
        "plot_sidecar": outputs / "plot_sidecar.json",
    }
    files["result"].write_bytes(canonical_json(result))
    files["plot_sidecar"].write_bytes(canonical_json(side))
    return files
