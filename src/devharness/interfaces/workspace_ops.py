"""Shared workspace kernel dispatch, artifact verification, approvals, and critic operations."""

from __future__ import annotations

import base64
import csv
import hashlib
import math
import os
import re
import struct
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq
import scipy.sparse as sp
from scipy import stats as sp_stats

from devharness.bio.branch_compare import (
    DEFAULT_TOP_K,
    BranchComparisonInput,
    BranchRunCandidate,
    select_comparable_branch_runs,
    summarize_branch_probes,
)
from devharness.bio.branch_compare import compare_branches as bio_compare_branches
from devharness.bio.critic import (
    ClaimType,
    corroborate_external_cohort,
    evaluate_forking_paths_holds,
    null_family_supported,
    validate_claim_scope,
)
from devharness.bio.design import (
    BIOLOGICAL_UNIT_COLUMNS,
    build_design_matrix,
    bulk_design_digest,
    bulk_identity_columns,
    check_answerability,
    check_embedded_bulk_design,
    extract_biological_units,
    parse_safe_formula,
    require_design_condition,
)
from devharness.bio.forking_paths import (
    ArtifactNode,
    BranchSummary,
    EpistemicTransitionSummary,
    ForkingPathsAudit,
    ForkingPathsInput,
    LineageEdge,
    PlanSummary,
    RunAuditRecord,
    audit_run_forking_paths,
    summarize_session_forking_paths,
)
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.countsplit import run_nb_countsplit
from devharness.bio.kernels.dataset_transform import run_dataset_transform
from devharness.bio.kernels.matrix_audit import run_matrix_audit
from devharness.bio.kernels.meta_analysis import meta_analyze_genes
from devharness.bio.kernels.pathways_network import pathway_ulm_activity
from devharness.bio.kernels.perturbation_multimodal import run_scrna_propeller
from devharness.bio.kernels.rank_sensitivity import prepare_rank_sensitivity, run_rank_sensitivity
from devharness.bio.kernels.scrna_ccc import run_scrna_ccc
from devharness.bio.kernels.scrna_pseudobulk import (
    aggregate_donor_pseudobulk,
    run_pseudobulk_aggregate,
    run_scrna_pseudobulk_dreamlet,
)
from devharness.bio.kernels.spatial import build_tissue_graph, run_sparse_spatial_svg
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import validate_dataframe_integrity
from devharness.bio.probes import (
    run_ambient_probe,
    run_composition_probe,
    run_depth_probe,
    run_lodo_probe,
    run_null_probe,
)
from devharness.bio.storage import ChunkedExpressionStore
from devharness.bio.viz.plot_spec import EpistemicPlotHeader
from devharness.custody.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    parse_strict_json,
    sha256_bytes,
    sha256_file,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import (
    BacktrackTrigger,
    add_dependency_edge,
    calibrated_abstention,
    propagate_invalidation,
    transition_aim,
)
from devharness.custody.epistemic import backtrack_branch as custody_backtrack_branch
from devharness.custody.failure_memory import (
    project_dead_ends as custody_project_dead_ends,
)
from devharness.custody.failure_memory import (
    recommend_checkpoint as custody_recommend_checkpoint,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.trust import (
    ACCEPTABLE_ROLE_PAIRS,
    has_valid_dual_approval_pair,
    load_trust_store,
    verify_approval,
    verify_dual_approvals,
)
from devharness.interfaces.mcp_diagnostics import to_opaque_workspace_path
from devharness.runtime import current_execution_branch_id
from devharness.runtime.executor import current_execution_session_id

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SENSITIVE_PII_KEYS: frozenset[str] = frozenset(
    {
        "biologicalunitid",
        "biologicalunitids",
        "mrn",
        "mrns",
        "mrnid",
        "mrnids",
        "patient",
        "patients",
        "patientid",
        "patientids",
        "patientname",
        "patientnames",
        "donor",
        "donors",
        "donorid",
        "donorids",
        "donorname",
        "donornames",
        "subject",
        "subjects",
        "subjectid",
        "subjectids",
        "subjectname",
        "subjectnames",
        "dob",
        "dobs",
        "dateofbirth",
        "birthdate",
        "specimen",
        "specimens",
        "specimenid",
        "specimenids",
        "specimenname",
        "specimennames",
        "sample",
        "samples",
        "sampleid",
        "sampleids",
        "ssn",
        "socialsecuritynumber",
        "email",
        "emails",
        "emailaddress",
        "phone",
        "phones",
        "phonenumber",
    }
)
SENSITIVE_ID_COLUMNS = (
    "biological_unit_id",
    "donor_id",
    "donor",
    "donors",
    "subject_id",
    "subject",
    "subjects",
    "patient_id",
    "patient_ids",
    "patient",
    "patient_name",
    "sample_id",
    "specimen_id",
    "specimen",
    "mrn",
    "mrn_id",
    "mrns",
    "dob",
    "date_of_birth",
    "ssn",
    "email",
    "phone",
)
_SENSITIVE_ID_COLUMNS_FOLDED = frozenset(c.strip().casefold() for c in SENSITIVE_ID_COLUMNS)


def _sanitize_scalar_fallback(val: Any) -> Any:
    if val is pd.NA or val is pd.NaT:
        return None
    if isinstance(val, (bytes, bytearray, memoryview)):
        raw = bytes(val)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"base64:{base64.b64encode(raw).decode('ascii')}"
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.isoformat()
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, str):
        return val
    try:
        if bool(pd.isna(val)):
            return None
    except (TypeError, ValueError):
        pass
    return str(val)


def sanitize_finite_value(val: Any) -> Any:
    """Recursively convert values into finite JSON-serializable primitives."""
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, (np.bool_,)):
        return bool(val)
    if isinstance(val, (float, np.floating)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    if isinstance(val, (int, np.integer)):
        return int(val)
    if isinstance(val, np.ndarray):
        return [sanitize_finite_value(x) for x in val.tolist()]
    if isinstance(val, (list, tuple)):
        return [sanitize_finite_value(x) for x in val]
    if isinstance(val, dict):
        return {str(k): sanitize_finite_value(v) for k, v in val.items()}
    return _sanitize_scalar_fallback(val)


def sanitize_finite_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sanitize a list of row dicts so NaN/Inf/numpy scalars serialize finitely."""
    return [{str(k): sanitize_finite_value(v) for k, v in row.items()} for row in records]


def read_arrow_ipc(path: Path) -> pd.DataFrame:
    """Read an Arrow IPC file or stream into a pandas DataFrame."""
    try:
        with pa_ipc.open_file(path) as reader:
            return reader.read_all().to_pandas()
    except Exception:
        with pa_ipc.open_stream(path) as reader:
            return reader.read_all().to_pandas()


def read_tabular_file(path: Path) -> pd.DataFrame:
    """Read Parquet, Arrow IPC, TSV, or CSV artifact into a pandas DataFrame."""
    low = path.name.lower()
    if low.endswith((".parquet", ".pq")):
        return pd.read_parquet(path)
    if low.endswith((".arrow", ".ipc")):
        return read_arrow_ipc(path)
    if low.endswith(".tsv"):
        return pd.read_csv(path, sep="\t")
    if low.endswith(".csv"):
        return pd.read_csv(path)
    raise ValueError(f"Unsupported tabular file format: {path.name}")


def _bulk_keys(values: Iterable[Any]) -> list[str]:
    keys = [str(value) for value in values]
    if (
        not keys
        or len(set(keys)) != len(keys)
        or any(
            k != k.strip() or k.casefold() in {"", "na", "nan", "none", "null", "<na>", "unknown"}
            for k in keys
        )
    ):
        raise ValueError("KEY_MISMATCH: bulk keys must be unique and known")
    return keys


def _bulk_positions(source: list[str], expected: list[str]) -> list[int]:
    positions = {key: i for i, key in enumerate(source)}
    if positions.keys() != set(expected):
        raise ValueError("KEY_MISMATCH: bulk axes differ")
    return [positions[key] for key in expected]


def _bulk_frame(path: Path, *, metadata: bool = False) -> pd.DataFrame:
    """Read key columns lexically and reject duplicate headers before pandas mangles them."""
    if path.suffix.lower() in {".csv", ".tsv"}:
        sep = "\t" if path.suffix.lower() == ".tsv" else ","
        with path.open(encoding="utf-8-sig", newline="") as stream:
            header = next(csv.reader(stream, delimiter=sep), [])
        _bulk_keys(header)
        key_columns = ["sample_id", "sample"] if metadata else [header[0]]
        frame = pd.read_csv(path, sep=sep, dtype={key: str for key in key_columns})
        if list(frame.columns) != header or not isinstance(frame.index, pd.RangeIndex):
            raise ValueError("KEY_MISMATCH: inconsistent bulk header")
    else:
        frame = read_tabular_file(path)
    if metadata:
        # Keep named index levels as evidence before canonical sample reindexing.
        levels = [name for name in frame.index.names if name is not None]
        if levels:
            _bulk_keys(str(name).casefold() for name in [*levels, *frame.columns])
            frame = frame.reset_index(level=levels)
    _bulk_keys(frame.columns)
    return frame


def _bulk_metadata(path: Path, options: dict[str, Any]) -> pd.DataFrame:
    frame = _bulk_frame(path, metadata=True)
    if path.suffix.lower() in {".csv", ".tsv"}:
        columns = bulk_identity_columns(
            list(frame.columns),
            options.get("unit_column"),
            options.get("batch_columns") or (),
            str(options["target_term"]),
        )
        lexical = pd.read_csv(
            path,
            sep="\t" if path.suffix.lower() == ".tsv" else ",",
            dtype=str,
            keep_default_na=False,
            usecols=columns,
        )
        for col in columns:
            if lexical[col].nunique() != frame[col].nunique(dropna=False):
                raise ValueError("KEY_MISMATCH: parsing collapsed distinct design labels")
    return frame


def _review_batches(columns: Sequence[str]) -> set[str]:
    """Use the public identity vocabulary, independently of the fitted formula."""
    return {
        name
        for name in bulk_identity_columns(columns, None, (), "")
        if name.casefold() not in BIOLOGICAL_UNIT_COLUMNS
    }


def _check_review_labels(values: pd.Series) -> None:
    if (
        values.isna().any()
        or values.astype(str)
        .str.strip()
        .str.lower()
        .isin({"", "none", "na", "nan", "unknown", "<na>"})
        .any()
    ):
        raise ValueError("Missing design labels")


def _review_bulk_basis(frame: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    target = params["target_term"]
    formula = params["formula"]
    _check_review_labels(frame[target])
    _, terms = parse_safe_formula(formula, list(frame.columns))
    main = {term[0].column: term[0] for term in terms if len(term) == 1}
    if target not in main or any(len(t) > 1 and any(f.column == target for f in t) for t in terms):
        raise ValueError("Unsupported arm contrast")
    # A technical identity is a label even if it was serialized as an integer.
    # Preserve the bare factor name and the original frame for unit verification.
    modeled = frame.copy()
    for col in _review_batches(list(frame.columns)).union(params.get("batch_columns") or ()):
        _check_review_labels(frame[col])
        if frame[col].nunique() > 1:
            if col not in main or col == target:
                raise ValueError("Unresolved batch identity")
            modeled[col] = frame[col].astype(str)
    design = build_design_matrix(formula, modeled)
    require_design_condition(design)
    return design


def _review_donor_basis(
    selected: pd.DataFrame, covariates: Sequence[str], formula: str | None
) -> int:
    """Count independent donor contrasts directly, without replaying the fit formula."""
    columns = [np.ones(len(selected)), selected["_arm"].to_numpy(dtype=float)]
    terms = ["_arm"]
    technical = _review_batches(list(selected.columns))
    for name in technical.difference(covariates):
        _check_review_labels(selected[name])
        if selected[name].nunique() > 1:
            raise ValueError("Unresolved batch identity")
    for name in covariates:
        values = selected[name]
        _check_review_labels(values)
        if values.nunique() < 2:
            continue
        if name not in technical and values.dtype.kind in "iuf":
            columns.append(values.to_numpy(dtype=float))
            terms.append(name)
        else:
            labels = values.astype(str).to_numpy()
            columns.extend((labels == value).astype(float) for value in sorted(set(labels))[1:])
            terms.append(f"C({name})")
    if formula != "~ " + " + ".join(terms):
        raise ValueError("Unresolved pseudobulk design")
    return int(require_design_condition(np.column_stack(columns))["residual_df"])


def _bulk_metadata_keys(frame: pd.DataFrame) -> list[str]:
    keys = [_bulk_keys(frame[col]) for col in ("sample_id", "sample") if col in frame]
    if not keys or any(axis != keys[0] for axis in keys):
        raise ValueError("KEY_MISMATCH: require unambiguous sample_id metadata")
    return keys[0]


def _bulk_matrix(frame: pd.DataFrame) -> tuple[list[str], list[str], np.ndarray]:
    if frame.index.name in ("feature_id", "gene_id", "sample_id"):
        row_keys = _bulk_keys(frame.index)
        values = frame
    else:
        row_keys = _bulk_keys(frame.iloc[:, 0])
        values = frame.iloc[:, 1:]
    return row_keys, _bulk_keys(values.columns), np.asarray(values, dtype=float)


def _bulk_expression(
    path: Path, layer: str, metadata: pd.DataFrame, meta_keys: list[str], unit_column: str | None
) -> tuple[list[str], list[str], np.ndarray]:
    if path.name.lower().endswith((".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc")):
        frame = _bulk_frame(path)
        if path.suffix.lower() in {".pq", ".parquet"}:
            physical = pq.ParquetFile(path).schema_arrow.names
            if physical != list(frame.columns) or not isinstance(frame.index, pd.RangeIndex):
                raise ValueError("KEY_MISMATCH: ambiguous Parquet expression projection")
        return _bulk_matrix(frame)
    store = ChunkedExpressionStore(path, layer=layer)
    genes = _bulk_keys(store.var_names)
    samples = _bulk_keys(store.obs_names)
    for frame, names, axis in (
        (store.obs_frame, ("sample_id", "sample"), samples),
        (store.var_frame, ("feature_id", "gene_id"), genes),
    ):
        if any(_bulk_keys(frame[c]) != axis for c in names if c in frame):
            raise ValueError("KEY_MISMATCH: conflicting embedded axis")
    aligned = metadata.iloc[_bulk_positions(meta_keys, samples)]
    check_embedded_bulk_design(store.obs_frame, aligned, unit_column)
    return genes, samples, sp.vstack(list(store.iter_csr_blocks())).toarray().T


def _align_bulk_lengths(
    path: Path, samples: list[str], genes: list[str], alignment: dict[str, list[int]]
) -> np.ndarray:
    frame = _bulk_frame(path)
    rows, cols, values = _bulk_matrix(frame)
    row_name = frame.index.name if frame.index.name is not None else frame.columns[0]
    if row_name in ("sample_id", "sample"):
        rows, cols, values = cols, rows, values.T
    alignment["length_features"] = _bulk_positions(rows, genes)
    alignment["length_samples"] = _bulk_positions(cols, samples)
    if not np.isfinite(values).all() or np.any(values <= 0):
        raise ValueError("effective_lengths must be strictly positive and finite")
    return values[np.ix_(alignment["length_features"], alignment["length_samples"])]


def is_de_result_columns(columns: Iterable[Any]) -> bool:
    """Return True when column names indicate a derived DE/statistical result table."""
    cols = {str(c) for c in columns}
    return {"feature_id", "effect", "p_value"}.issubset(cols) or {
        "feature_id",
        "effect",
        "q_value",
    }.issubset(cols)


def _hash_biological_units(units: Sequence[str]) -> list[str]:
    """Return sorted deterministic SHA-256 prefixes for biological unit IDs (never raw IDs)."""
    return sorted(
        {
            sha256_bytes(f"unit:{str(u).strip().casefold()}".encode())[:24]
            for u in units
            if str(u).strip()
        }
    )


@dataclass(frozen=True)
class _CohortProvenance:
    matrix_sha256: str | None
    values_sha256: str | None
    centered_sha256: str | None
    metadata_sha256: str | None
    biological_unit_hashes: list[str] | None
    feature_sketch: list[str] | None
    sample_sketch: list[str] | None
    consistent: bool


_FEATURE_SKETCH_LIMIT = 128
_SAMPLE_SKETCH_LIMIT = 64
_SKETCH_HEX_LEN = 12


def _is_coarse_small_lattice(scaled_vals: Sequence[int]) -> bool:
    for denom in (2, 3, 4, 5, 6):
        if all(
            abs(v - round(round(v * denom / 1_000_000.0) * 1_000_000.0 / denom)) <= 2
            for v in scaled_vals
        ):
            return True
    return False


def _centered_vector_digest(
    vec_vals: np.ndarray,
    n_obs: int,
    *,
    domain: bytes = b"feat\0",
) -> tuple[bytes, bool]:
    """Return unified shift-, scale-, and permutation-invariant SHA-256 digest & informativity."""
    n_zeros = max(0, n_obs - int(vec_vals.size))
    nan_mask = np.isnan(vec_vals)
    n_nan = int(np.count_nonzero(nan_mask))
    finite_vals = vec_vals[~nan_mask]
    inf_pos = int(np.count_nonzero(np.isposinf(finite_vals)))
    inf_neg = int(np.count_nonzero(np.isneginf(finite_vals)))
    if inf_pos or inf_neg:
        finite_vals = finite_vals[np.isfinite(finite_vals)]

    fh = hashlib.sha256()
    fh.update(domain)
    fh.update(struct.pack("<QQQQ", n_obs, n_nan, inf_neg, inf_pos))

    if finite_vals.size == 0:
        fh.update(b"C")
        return fh.digest(), False

    min_val = float(np.min(finite_vals))
    if n_zeros > 0 and 0.0 < min_val:
        min_val = 0.0

    shifted_explicit = finite_vals - min_val
    pos_explicit = shifted_explicit[shifted_explicit > 0.0]
    zero_shifted = -min_val if (n_zeros > 0 and min_val < 0.0) else 0.0

    if pos_explicit.size == 0 and zero_shifted <= 0.0:
        fh.update(b"C")
        return fh.digest(), False

    if pos_explicit.size > 0:
        u_vals, u_counts = np.unique(pos_explicit, return_counts=True)
    else:
        u_vals = np.empty(0, dtype=np.float64)
        u_counts = np.empty(0, dtype=np.int64)

    if zero_shifted > 0.0:
        idx = int(np.searchsorted(u_vals, zero_shifted))
        if idx < u_vals.size and float(u_vals[idx]) == zero_shifted:
            u_counts[idx] += n_zeros
        else:
            u_vals = np.insert(u_vals, idx, zero_shifted)
            u_counts = np.insert(u_counts, idx, n_zeros)

    max_val = float(u_vals[-1])
    scaled = np.rint((u_vals / max_val) * 1_000_000.0).astype(np.int64)
    keep = scaled > 0
    scaled = scaled[keep]
    norm_counts = u_counts[keep]
    if scaled.size == 0:
        fh.update(b"C")
        return fh.digest(), False

    merged_v: list[int] = []
    merged_c: list[int] = []
    for sv, sc in zip(scaled.tolist(), norm_counts.tolist(), strict=True):
        iv = int(sv)
        ic = int(sc)
        if merged_v and merged_v[-1] == iv:
            merged_c[-1] += ic
        else:
            merged_v.append(iv)
            merged_c.append(ic)

    val_arr = np.asarray(merged_v, dtype="<i8")
    cnt_arr = np.asarray(merged_c, dtype="<i8")
    fh.update(b"N")
    fh.update(struct.pack("<Q", int(val_arr.size)))
    fh.update(val_arr.tobytes())
    fh.update(cnt_arr.tobytes())

    n_distinct_pos = len(merged_v)
    informative = n_distinct_pos >= 6 or (
        n_distinct_pos >= 3 and (not _is_coarse_small_lattice(merged_v) or sum(merged_c) >= 40)
    )
    return fh.digest(), informative


def _canonical_csr_blocks_matrix_fingerprints(
    blocks: Iterable[Any],
    obs_names: Sequence[str],
    var_names: Sequence[str],
) -> tuple[str, str, str, list[str], list[str]]:
    """Return (axis+val, values-only, centered, feature_sketch, sample_sketch) fingerprints."""
    n_obs = len(obs_names)
    n_vars = len(var_names)
    h = hashlib.sha256()
    h.update(b"devharness.matrix.v1\0")
    h.update(canonical_json_bytes([str(x) for x in obs_names]))
    h.update(b"\0")
    h.update(canonical_json_bytes([str(x) for x in var_names]))
    h.update(b"\0")
    shape_tag = f"{n_obs}x{n_vars}\0".encode("ascii")
    h.update(shape_tag)
    h_counts = hashlib.sha256()
    h_indices = hashlib.sha256()
    h_data = hashlib.sha256()
    row_digests: list[bytes] = []
    sample_sketch_set: set[str] = set()
    clean_blocks: list[sp.csr_matrix] = []
    total_rows = 0
    for blk in blocks:
        csr = blk.tocsr().astype(np.float64, copy=True)
        csr.eliminate_zeros()
        csr.sort_indices()
        row_nnz = np.diff(csr.indptr).astype("<i4", copy=False)
        col_idx = csr.indices.astype("<i4", copy=False)
        vals = np.asarray(csr.data, dtype="<f8")
        if vals.size:
            vals = np.where(vals == 0.0, 0.0, vals).astype("<f8", copy=False)
            if np.isnan(vals).any():
                vals = np.where(np.isnan(vals), np.nan, vals).astype("<f8", copy=False)
            csr.data = vals.astype(np.float64, copy=False)
        h_counts.update(row_nnz.tobytes())
        h_indices.update(col_idx.tobytes())
        h_data.update(vals.tobytes())
        indptr = csr.indptr
        n_cols_blk = int(csr.shape[1]) if csr.shape[1] else n_vars
        for r_idx in range(csr.shape[0]):
            start = int(indptr[r_idx])
            end = int(indptr[r_idx + 1])
            slice_vals = vals[start:end] if end > start else np.empty(0, dtype="<f8")
            row_vals = np.sort(slice_vals) if slice_vals.size else slice_vals
            rh = hashlib.sha256()
            rh.update(b"row\0")
            rh.update(struct.pack("<I", int(row_vals.size)))
            rh.update(row_vals.astype("<f8", copy=False).tobytes())
            row_digests.append(rh.digest())
            sd, s_inf = _centered_vector_digest(
                slice_vals.astype(np.float64, copy=False), n_cols_blk, domain=b"samp\0"
            )
            if s_inf:
                sample_sketch_set.add(sd.hex()[:_SKETCH_HEX_LEN])
        total_rows += int(csr.shape[0])
        clean_blocks.append(csr)
    h.update(h_counts.digest())
    h.update(h_indices.digest())
    h.update(h_data.digest())
    hv = hashlib.sha256()
    hv.update(b"devharness.matrix_values.v1\0")
    hv.update(shape_tag)
    row_digests.sort()
    for rd in row_digests:
        hv.update(rd)

    n_samples = total_rows if clean_blocks else n_obs
    if len(clean_blocks) == 1:
        csc = clean_blocks[0].tocsc()
    elif len(clean_blocks) > 1:
        csc = sp.vstack(clean_blocks, format="csc")
    else:
        csc = sp.csc_matrix((0, n_vars), dtype=np.float64)
    n_features = int(csc.shape[1]) if clean_blocks else n_vars
    csc_indptr = csc.indptr
    csc_data = np.asarray(csc.data, dtype=np.float64)
    feature_digests: list[bytes] = []
    feature_sketch_set: set[str] = set()
    for f_idx in range(n_features):
        fd, f_inf = _centered_vector_digest(
            csc_data[int(csc_indptr[f_idx]) : int(csc_indptr[f_idx + 1])],
            n_samples,
            domain=b"feat\0",
        )
        feature_digests.append(fd)
        if f_inf:
            feature_sketch_set.add(fd.hex()[:_SKETCH_HEX_LEN])
    feature_digests.sort()
    hc = hashlib.sha256()
    hc.update(b"devharness.matrix_centered.v1\0")
    hc.update(f"{n_features}x{n_samples}\0".encode("ascii"))
    for fd in feature_digests:
        hc.update(fd)
    feature_sketch = sorted(feature_sketch_set)[:_FEATURE_SKETCH_LIMIT]
    sample_sketch = sorted(sample_sketch_set)[:_SAMPLE_SKETCH_LIMIT]
    return h.hexdigest(), hv.hexdigest(), hc.hexdigest(), feature_sketch, sample_sketch


def _canonical_metadata_sha256(df: pd.DataFrame) -> str:
    """Canonical SHA-256 over parsed metadata DataFrame columns, index, and cell values."""
    h = hashlib.sha256()
    h.update(b"devharness.metadata.v1\0")
    h.update(canonical_json_bytes([str(c) for c in df.columns]))
    h.update(b"\0")
    for idx_val, row_vals in zip(
        df.index.tolist(), df.itertuples(index=False, name=None), strict=True
    ):
        h.update(str(idx_val).encode("utf-8"))
        for v in row_vals:
            h.update(b"\x1f")
            if v is None:
                h.update(b"<NA>")
            elif isinstance(v, (bool, np.bool_)):
                h.update(b"B:1" if bool(v) else b"B:0")
            elif isinstance(v, (int, np.integer)):
                h.update(f"N:{float(v):.12g}".encode("ascii"))
            elif isinstance(v, (float, np.floating)):
                fv = float(v)
                if math.isnan(fv):
                    h.update(b"<NA>")
                elif math.isfinite(fv):
                    if fv == 0.0:
                        fv = 0.0
                    h.update(f"N:{fv:.12g}".encode("ascii"))
                else:
                    h.update(f"F:{fv}".encode("ascii"))
            else:
                try:
                    if pd.isna(v):
                        h.update(b"<NA>")
                        continue
                except Exception:
                    pass
                h.update(f"S:{str(v).strip()}".encode())
        h.update(b"\x1e")
    return h.hexdigest()


def _dir_tree_sha256(directory: Path) -> str:
    """Deterministic content SHA-256 over every file inside a directory store (e.g., .zarr)."""
    files = sorted(f for f in directory.rglob("*") if f.is_file())
    h = hashlib.sha256()
    h.update(b"devharness.dirtree.v1\0")
    for f in files:
        h.update(f.relative_to(directory).as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(sha256_file(f).encode("ascii"))
        h.update(b"\0")
    return h.hexdigest()


class WorkspaceKernelService:
    """Verified artifact IO, Tier 1 kernel execution, approvals, and critic service."""

    def __init__(
        self,
        *,
        workspace: Path,
        ledger: CustodyLedger,
        dag: ExecutionDAG,
        outputs_dir: Path,
        allowed_managed_dirs: tuple[Path, ...] = (),
        allowed_input_managed_dirs: tuple[Path, ...] = (),
        privacy_class: Literal["public", "private"] = "public",
        private_identifiers_cache: list[str] | None = None,
        create_dirs: bool = True,
    ) -> None:
        self.workspace = workspace.resolve()
        self.ledger = ledger
        self.dag = dag
        self.outputs_dir = outputs_dir.resolve()
        if create_dirs:
            self.outputs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tier2_dir = (self.workspace / ".devharness-daemon" / "tier2_outputs").resolve()
        self._allowed_managed_dirs: tuple[Path, ...] = (
            self.outputs_dir,
            tier2_dir,
            *(d.resolve() for d in allowed_managed_dirs),
        )
        self._allowed_input_managed_dirs: tuple[Path, ...] = tuple(
            d.resolve() for d in allowed_input_managed_dirs
        )
        self.privacy_class: Literal["public", "private"] = privacy_class
        self._private_identifiers_cache = private_identifiers_cache

    _MANAGED_STATE_NAMES = frozenset(
        {
            ".devharness-daemon",
            ".devharness-trust",
            ".devharness-policy.json",
        }
    )
    _MANAGED_STATE_NAMES_FOLDED = frozenset(name.casefold() for name in _MANAGED_STATE_NAMES)

    def validate_identifier(self, ident: str, *, label: str = "identifier") -> str:
        """Require safe regex ^[A-Za-z0-9_-]{1,64}$ on IDs used in DB/path lookups."""
        if not SAFE_ID_RE.fullmatch(ident):
            raise PermissionError(f"Invalid {label} format: {ident!r}")
        return ident

    def _check_no_symlinks_pre_resolve(
        self, p: Path, candidate: Path, norm_candidate: Path
    ) -> None:
        ws_parts = self.workspace.parts
        walk_parts_in: tuple[str, ...] | None = None
        if not p.is_absolute():
            walk_parts_in = p.parts
        elif len(p.parts) >= len(ws_parts) and p.parts[: len(ws_parts)] == ws_parts:
            walk_parts_in = p.parts[len(ws_parts) :]
        if walk_parts_in is not None:
            stack: list[str] = []
            for seg in walk_parts_in:
                if seg in ("", "."):
                    continue
                if seg == "..":
                    if stack:
                        stack.pop()
                    continue
                stack.append(seg)
                if self.workspace.joinpath(*stack).is_symlink():
                    raise PermissionError("Symbolic links are disallowed in workspace paths")
        for check_start in (p, candidate, norm_candidate):
            if check_start.is_symlink():
                raise PermissionError("Symbolic links are disallowed in workspace paths")
            cur = check_start
            while cur != self.workspace and cur != cur.parent:
                if cur.is_symlink():
                    raise PermissionError("Symbolic links are disallowed in workspace paths")
                cur = cur.parent

    def _is_allowed_managed_input(
        self, resolved: Path, rel: Path, *, session_id: str | None = None
    ) -> bool:
        active_sid = session_id if session_id is not None else current_execution_session_id()
        valid_sid = bool(
            active_sid and active_sid != "_workspace" and SAFE_ID_RE.fullmatch(active_sid)
        )
        for d in self._allowed_input_managed_dirs:
            if not resolved.is_relative_to(d):
                continue
            scoped_dir = (d / active_sid).resolve() if valid_sid else None
            if d.name == "studio_uploads" or (scoped_dir is not None and scoped_dir.is_dir()):
                if not valid_sid or scoped_dir is None:
                    continue
                if resolved.is_relative_to(scoped_dir):
                    return True
                # Pre-merge legacy flat file directly inside studio_uploads/: enforce DB ownership
                if resolved.parent == d:
                    with self.ledger.transaction() as conn:
                        owned = conn.execute(
                            "SELECT 1 FROM artifacts WHERE session_id = ? AND relative_path = ?",
                            (active_sid, rel.as_posix()),
                        ).fetchone()
                    if owned is not None:
                        return True
                continue
            return True
        return False

    def resolve_ws_path(
        self,
        raw_path: str,
        *,
        allow_managed_state: bool = False,
        allow_managed_inputs: bool = False,
        session_id: str | None = None,
    ) -> Path:
        """Resolve a workspace-relative path safely with symlink and boundary checks."""
        p = Path(raw_path)
        candidate = p if p.is_absolute() else (self.workspace / p)
        norm_candidate = Path(os.path.normpath(str(candidate)))
        self._check_no_symlinks_pre_resolve(p, candidate, norm_candidate)
        if ".." in p.parts:
            raise PermissionError(
                "Parent directory traversal ('..') is disallowed in workspace paths"
            )
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.workspace):
            raise PermissionError("Path escapes authorized workspace boundary")
        rel = resolved.relative_to(self.workspace)
        probe = self.workspace
        for part in rel.parts:
            probe = probe / part
            if probe.is_symlink():
                raise PermissionError("Symbolic links are disallowed in workspace paths")
        if any(part.casefold() in self._MANAGED_STATE_NAMES_FOLDED for part in rel.parts):
            allowed_output = (
                allow_managed_state
                and any(resolved.is_relative_to(d) for d in self._allowed_managed_dirs)
            ) or (
                allow_managed_inputs
                and self._is_allowed_managed_input(resolved, rel, session_id=session_id)
            )
            if not allowed_output:
                raise PermissionError("Access to managed custody or daemon state is disallowed")
        return resolved

    def resolve_artifact(
        self,
        artifact_id: str,
        *,
        session_id: str | None = None,
    ) -> tuple[Path, str]:
        """Resolve an artifact ID from the ledger and verify symlink/relative_to/SHA-256."""
        self.validate_identifier(artifact_id, label="artifact_id")
        if session_id is not None:
            self.validate_identifier(session_id, label="session_id")
        with self.ledger.transaction() as conn:
            if session_id is not None:
                row = conn.execute(
                    "SELECT relative_path, sha256 FROM artifacts "
                    "WHERE session_id = ? AND artifact_id = ?",
                    (session_id, artifact_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT relative_path, sha256 FROM artifacts WHERE artifact_id = ?",
                    (artifact_id,),
                ).fetchone()
        if row is None:
            raise KeyError(f"Unknown table_id or artifact_id: {artifact_id}")
        resolved = self.resolve_ws_path(
            str(row["relative_path"]),
            allow_managed_state=True,
            allow_managed_inputs=True,
            session_id=session_id,
        )
        if not resolved.exists() or (not resolved.is_file() and not resolved.is_dir()):
            raise FileNotFoundError(f"Artifact file missing on disk: {artifact_id}")
        expected_sha = str(row["sha256"])
        actual_sha = _dir_tree_sha256(resolved) if resolved.is_dir() else sha256_file(resolved)
        if actual_sha != expected_sha:
            raise PermissionError(
                f"Artifact integrity check failed for {artifact_id!r}: SHA-256 mismatch"
            )
        return resolved, expected_sha

    def resolve_input_artifact(
        self,
        raw_ref: str,
        *,
        session_id: str | None = None,
    ) -> tuple[Path, str | None, str]:
        """Resolve an artifact_id OR workspace path into (path, artifact_id, sha256)."""
        ref = str(raw_ref).strip()
        if not ref:
            raise ValueError("Empty input artifact reference")
        active_sid = session_id if session_id is not None else current_execution_session_id()
        active_bid = current_execution_branch_id()
        valid_sid = bool(
            active_sid and active_sid != "_workspace" and SAFE_ID_RE.fullmatch(active_sid)
        )
        if SAFE_ID_RE.fullmatch(ref):
            with self.ledger.transaction() as conn:
                if valid_sid:
                    row = conn.execute(
                        "SELECT artifact_id FROM artifacts "
                        "WHERE session_id = ? AND artifact_id = ?",
                        (active_sid, ref),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT artifact_id FROM artifacts WHERE artifact_id = ?",
                        (ref,),
                    ).fetchone()
            if row is not None:
                if active_bid is not None and valid_sid and active_sid is not None:
                    if not self.ledger.is_artifact_visible_on_branch(active_sid, active_bid, ref):
                        raise PermissionError(
                            f"Artifact {ref!r} is not visible on active branch {active_bid!r}"
                        )
                resolved, expected_sha = self.resolve_artifact(
                    ref, session_id=(active_sid if valid_sid else None)
                )
                return resolved, ref, expected_sha
        resolved = self.resolve_ws_path(ref, allow_managed_inputs=True, session_id=active_sid)
        rel_str = resolved.relative_to(self.workspace).as_posix()
        found_aid: str | None = None
        with self.ledger.transaction() as conn:
            if valid_sid:
                arows = conn.execute(
                    "SELECT artifact_id FROM artifacts "
                    "WHERE session_id = ? AND relative_path = ? ORDER BY rowid DESC",
                    (active_sid, rel_str),
                ).fetchall()
            else:
                arows = conn.execute(
                    "SELECT artifact_id FROM artifacts WHERE relative_path = ? ORDER BY rowid DESC",
                    (rel_str,),
                ).fetchall()
            if arows:
                if active_bid is not None and valid_sid and active_sid is not None:
                    for ar in arows:
                        cand_aid = str(ar["artifact_id"])
                        if self.ledger.is_artifact_visible_on_branch(
                            active_sid, active_bid, cand_aid, conn=conn
                        ):
                            found_aid = cand_aid
                            break
                    if found_aid is None:
                        raise PermissionError(
                            f"Artifact path {rel_str!r} is not visible on active branch "
                            f"{active_bid!r}"
                        )
                else:
                    found_aid = str(arows[0]["artifact_id"])
        digest = _dir_tree_sha256(resolved) if resolved.is_dir() else sha256_file(resolved)
        return resolved, found_aid, digest

    def _assert_count_1_ancestry(self, artifact_ids: Sequence[str | None], *, context: str) -> None:
        aids = [aid for aid in artifact_ids if aid]
        if not aids:
            return
        with self.ledger.transaction() as conn:
            for aid in aids:
                anc = self.ledger.ancestry_status(conn, aid)
                if not anc["count_1_verified"] or anc["tainted_noncount"]:
                    raise PermissionError(
                        f"COUNT-1 ancestry check failed for {context}: "
                        f"artifact {aid!r} has non-count or tainted lineage"
                    )

    def _ancestry_count_1_ok(self, artifact_ids: Sequence[str | None]) -> bool:
        aids = [aid for aid in artifact_ids if aid]
        if not aids:
            return True
        with self.ledger.transaction() as conn:
            for aid in aids:
                anc = self.ledger.ancestry_status(conn, aid)
                if not anc["count_1_verified"] or anc["tainted_noncount"]:
                    return False
        return True

    def resolve_table(self, table_id: str, *, session_id: str | None = None) -> Path:
        """Resolve a verified tabular artifact path."""
        path, _ = self.resolve_artifact(table_id, session_id=session_id)
        active_bid = current_execution_branch_id()
        eff_sid = session_id if session_id is not None else current_execution_session_id()
        valid_sid = bool(eff_sid and eff_sid != "_workspace" and SAFE_ID_RE.fullmatch(eff_sid))
        if active_bid is not None and valid_sid and eff_sid is not None:
            if not self.ledger.is_artifact_visible_on_branch(eff_sid, active_bid, table_id):
                raise PermissionError(
                    f"Artifact {table_id!r} is not visible on active branch {active_bid!r}"
                )
        return path

    def record_sensitive_ids_from_df(
        self, df: pd.DataFrame, *, unit_column: str | None = None
    ) -> None:
        """Persist sensitive biological/donor identifiers for diagnostic redaction."""
        target_folded = set(_SENSITIVE_ID_COLUMNS_FOLDED)
        if unit_column and unit_column.strip():
            target_folded.add(unit_column.strip().casefold())
        found: list[str] = []
        for col in df.columns:
            if str(col).strip().casefold() not in target_folded:
                continue
            for v in df[col].dropna().tolist():
                if isinstance(v, bool):
                    continue
                if isinstance(v, (int, np.integer)):
                    sval = str(int(v))
                elif isinstance(v, (float, np.floating)):
                    fval = float(v)
                    if not math.isfinite(fval):
                        continue
                    sval = str(int(fval)) if fval.is_integer() else str(fval)
                else:
                    sval = str(v).strip()
                if len(sval) >= 3:
                    found.append(sval)
        deduped = list(dict.fromkeys(found))[:5000]
        if deduped:
            self.ledger.add_private_identifiers(deduped)
            if self._private_identifiers_cache is not None:
                for ident in deduped:
                    if ident not in self._private_identifiers_cache:
                        self._private_identifiers_cache.append(ident)

    def register_derived_artifact(
        self,
        *,
        artifact_id: str,
        session_id: str,
        path: Path,
        fmt: str,
        source_lane: Literal["intake", "tier1_curated", "tier2_exploratory", "export"],
        measurement_class: Literal[
            "raw_integer_counts",
            "length_scaled_expected_counts",
            "ambient_adjusted_counts",
            "continuous_normalized",
            "metadata_only",
            "derived_result",
            "plot_spec",
        ] = "derived_result",
        count_1_verified: bool = False,
        tainted_noncount: bool = True,
        parents: tuple[tuple[str, str], ...] = (),
        metadata: dict[str, Any],
    ) -> str:
        """Register a derived artifact or figure in the immutable ledger with lineage."""
        digest = _dir_tree_sha256(path) if path.is_dir() else sha256_file(path)
        rel = to_opaque_workspace_path(path, self.workspace)
        clean_parents: list[tuple[str, str]] = []
        seen_pids: set[str] = set()
        for pid, rel_name in parents:
            if pid and pid not in seen_pids:
                seen_pids.add(pid)
                clean_parents.append((pid, rel_name))
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            target_sid = session_id if row is not None else "_workspace"
        self.ledger.register_artifact(
            artifact_id=artifact_id,
            session_id=target_sid,
            relative_path=rel,
            sha256=digest,
            fmt=fmt,
            measurement_class=measurement_class,
            count_1_verified=count_1_verified,
            tainted_noncount=tainted_noncount,
            privacy_class=self.privacy_class,
            source_lane=source_lane,
            metadata=metadata,
            parents=tuple(clean_parents),
        )
        return digest

    def save_result_table(
        self,
        prefix: str,
        rows: list[dict[str, Any]],
        *,
        session_id: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
        parents: tuple[tuple[str, str], ...] = (),
    ) -> tuple[str, Path, str]:
        """Write a derived Parquet result table and register its SHA-256 digest."""
        tid = f"tbl_{prefix}_{uuid.uuid4().hex[:10]}"
        out_path = self.outputs_dir / f"{tid}.parquet"
        df = pd.DataFrame(rows)
        pq.write_table(pa.Table.from_pandas(df), out_path)
        sid = session_id or current_execution_session_id()
        meta: dict[str, Any] = {"prefix": prefix, "n_rows": len(rows)}
        if extra_metadata:
            meta.update(extra_metadata)
        digest = self.register_derived_artifact(
            artifact_id=tid,
            session_id=sid,
            path=out_path,
            fmt="parquet",
            source_lane="tier1_curated",
            metadata=meta,
            parents=parents,
        )
        return tid, out_path, digest

    def handle_matrix_audit(self, **kwargs: Any) -> dict[str, Any]:
        expr_path, expr_aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
        meta_path: Path | None = None
        meta_aid: str | None = None
        if kwargs.get("metadata"):
            meta_path, meta_aid, _ = self.resolve_input_artifact(str(kwargs["metadata"]))
        if meta_path is not None:
            meta_df = read_tabular_file(meta_path)
            self.record_sensitive_ids_from_df(meta_df, unit_column=kwargs.get("unit_column"))
        out = run_matrix_audit(
            expr_path,
            meta_path,
            formula=str(kwargs.get("formula", "~ condition")),
            target_column=str(kwargs.get("target_column", "condition")),
            batch_columns=tuple(str(b) for b in (kwargs.get("batch_columns") or ())),
            unit_column=kwargs.get("unit_column"),
            layer=kwargs.get("layer"),
        )
        in_aids = [aid for aid in (expr_aid, meta_aid) if aid]
        if in_aids:
            out["input_artifact_ids"] = in_aids
        return out

    def _run_optional_rank_sensitivity(
        self,
        *,
        mat: np.ndarray,
        gene_ids: list[str],
        meta_df: pd.DataFrame,
        target_term: str,
        unit_column: str,
        batch_columns: list[str],
        numerator: str | None,
        denominator: str | None,
        measurement_class: str = "raw_integer_counts",
    ) -> dict[str, Any]:
        conds_all = meta_df[target_term].astype(str).tolist()
        levels = sorted(set(conds_all))
        denom = str(denominator or levels[0])
        num = str(numerator or (levels[1] if len(levels) > 1 and levels[1] != denom else levels[0]))
        mask = np.asarray([c in (num, denom) for c in conds_all], dtype=bool)
        sub_meta = meta_df.loc[mask]
        sub_mat = mat[:, mask]
        if measurement_class == "continuous_normalized":
            norm_mat = sub_mat
        else:
            lib = np.maximum(sub_mat.sum(axis=0), 1.0)
            norm_mat = np.log1p(sub_mat / lib * 1_000_000.0)
        strata = (
            sub_meta[batch_columns[0]].astype(str).tolist() if len(batch_columns) == 1 else None
        )
        plan = prepare_rank_sensitivity(
            sub_meta[target_term].astype(str).tolist(),
            sub_meta[unit_column].astype(str).tolist(),
            numerator=num,
            denominator=denom,
            strata=strata,
        )
        rs_rows = run_rank_sensitivity(plan, norm_mat, gene_ids)
        rs_tid, _, rs_sha = self.save_result_table("bulk_rank", rs_rows)
        return {
            "rank_sensitivity_table_id": rs_tid,
            "rank_sensitivity_table_sha256": rs_sha,
            "rank_sensitivity_method": plan.method,
            "rank_sensitivity_n_rows": len(rs_rows),
        }

    def handle_bulk_de(self, **kwargs: Any) -> dict[str, Any]:
        sources: dict[str, str] = {}

        def resolve(role: str) -> tuple[Path, str | None]:
            path, aid, digest = self.resolve_input_artifact(str(kwargs[role]))
            if aid is not None and self.resolve_artifact(aid) != (path, digest):
                raise PermissionError("Bulk input binding mismatch")
            sources[role] = digest
            return path, aid

        expr_path, expr_aid = resolve("expression")
        meta_path, meta_aid = resolve("metadata")
        meta_df = _bulk_metadata(meta_path, kwargs)
        self.record_sensitive_ids_from_df(meta_df, unit_column=kwargs.get("unit_column"))
        meta_keys = _bulk_metadata_keys(meta_df)
        eff_path: Path | None = None
        eff_aid: str | None = None
        if kwargs.get("effective_lengths"):
            eff_path, eff_aid = resolve("effective_lengths")
        insp = inspect_expression_artifact(
            expr_path,
            layer=kwargs.get("layer"),
            declared_class=kwargs.get("measurement_class"),
            effective_lengths_path=eff_path,
        )
        meas_class = str(kwargs.get("measurement_class") or insp.measurement_class)
        if meas_class in (
            "raw_integer_counts",
            "length_scaled_expected_counts",
            "ambient_adjusted_counts",
        ):
            if not insp.count_1_verified:
                raise PermissionError(f"COUNT-1 verification failed: {insp.reasons}")
            self._assert_count_1_ancestry([expr_aid], context="bulk_de")
        gene_ids, sample_ids, mat = _bulk_expression(
            expr_path, insp.selected_layer, meta_df, meta_keys, kwargs.get("unit_column")
        )
        if (insp.n_obs, insp.n_vars) != (len(sample_ids), len(gene_ids)):
            raise ValueError("KEY_MISMATCH: inspection and bulk axes differ")
        samples, genes = sorted(sample_ids), sorted(gene_ids)
        alignment = {
            "expression_samples": _bulk_positions(sample_ids, samples),
            "expression_features": _bulk_positions(gene_ids, genes),
            "metadata_samples": _bulk_positions(meta_keys, samples),
        }
        meta_df = meta_df.iloc[alignment["metadata_samples"]].copy()
        meta_df.index = pd.Index(samples)
        eff_lengths = _align_bulk_lengths(eff_path, samples, genes, alignment) if eff_path else None
        if mat.shape != (len(genes), len(samples)):
            raise ValueError("KEY_MISMATCH: expression shape differs from axes")
        mat = mat[np.ix_(alignment["expression_features"], alignment["expression_samples"])]
        gene_ids = genes
        (
            input_matrix_sha256,
            input_matrix_values_sha256,
            input_matrix_centered_sha256,
            input_matrix_feature_sketch,
            input_matrix_sample_sketch,
        ) = _canonical_csr_blocks_matrix_fingerprints([sp.csr_matrix(mat.T)], samples, genes)
        for role, path in (
            ("expression", expr_path),
            ("metadata", meta_path),
            ("effective_lengths", eff_path),
        ):
            if (
                path is not None
                and (_dir_tree_sha256(path) if path.is_dir() else sha256_file(path))
                != sources[role]
            ):
                raise PermissionError("Bulk input binding changed during read")
        ans = check_answerability(
            meta_df,
            bulk_fit=True,
            formula=str(kwargs["formula"]),
            target_column=str(kwargs["target_term"]),
            batch_columns=list(kwargs.get("batch_columns") or ()),
            unit_column=kwargs.get("unit_column"),
        )
        if not ans["answerable"]:
            raise ValueError(
                f"Design rejected by answerability gate: {ans['refusal_codes']}, "
                f"diagnostics={ans['diagnostics']}"
            )
        units_bulk, _ = extract_biological_units(meta_df, unit_column=kwargs.get("unit_column"))
        cohort_prov: dict[str, Any] = {
            "clinical_release_allowed": False,
            "bulk_alignment": alignment,
            "bulk_sources_sha256": sources,
            "bulk_design_sha256": ans["bulk_design_sha256"],
            "bulk_design_diagnostics": ans["diagnostics"],
            "input_matrix_sha256": input_matrix_sha256,
            "input_matrix_values_sha256": input_matrix_values_sha256,
            "input_matrix_centered_sha256": input_matrix_centered_sha256,
            "input_matrix_feature_sketch": input_matrix_feature_sketch,
            "input_matrix_sample_sketch": input_matrix_sample_sketch,
            "input_metadata_sha256": _canonical_metadata_sha256(meta_df),
            "biological_unit_hashes": _hash_biological_units(units_bulk),
        }
        res = run_bulk_de(
            mat,
            gene_ids,
            meta_df,
            formula=str(kwargs["formula"]),
            target_term=str(kwargs["target_term"]),
            unit_column=ans["biological_unit_column"],
            audited_design_sha256=ans["bulk_design_sha256"],
            measurement_class=meas_class,  # type: ignore[arg-type]
            effective_lengths=eff_lengths,
            control_genes=(
                [str(g) for g in kwargs["control_genes"]] if kwargs.get("control_genes") else None
            ),
            fdr=float(kwargs.get("fdr", 0.05)),
            use_pydeseq2=bool(kwargs.get("use_pydeseq2", False)),
        )
        table_meta: dict[str, Any] = {
            **cohort_prov,
            "model": str(res["model"]),
            "measurement_class": meas_class,
            "count_1_verified": bool(insp.count_1_verified),
        }
        in_aids = [aid for aid in (expr_aid, meta_aid, eff_aid) if aid]
        parents = tuple((aid, "bulk_de_input") for aid in in_aids)
        tid, out_path, digest = self.save_result_table(
            "bulk_de", res["rows"], extra_metadata=table_meta, parents=parents
        )
        out: dict[str, Any] = {
            "kernel_id": "bulk_de",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "model": res["model"],
            "measurement_class": meas_class,
            "count_1_verified": bool(insp.count_1_verified),
            "normalization": res["normalization"],
            "n_rows": len(res["rows"]),
            "biological_unit_count": ans["biological_unit_count"],
            **cohort_prov,
        }
        if in_aids:
            out["input_artifact_ids"] = in_aids
        if kwargs.get("rank_sensitivity"):
            out.update(
                self._run_optional_rank_sensitivity(
                    mat=mat,
                    gene_ids=gene_ids,
                    meta_df=meta_df,
                    target_term=str(kwargs["target_term"]),
                    unit_column=str(ans["biological_unit_column"]),
                    batch_columns=[str(b) for b in (kwargs.get("batch_columns") or ())],
                    numerator=kwargs.get("numerator"),
                    denominator=kwargs.get("denominator"),
                    measurement_class=meas_class,
                )
            )
        return out

    def handle_scrna_pseudobulk(self, **kwargs: Any) -> dict[str, Any]:
        expr_path, expr_aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
        insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        if not insp.count_1_verified:
            raise PermissionError(
                f"COUNT-1 verification failed for scRNA pseudobulk: {insp.reasons}"
            )
        self._assert_count_1_ancestry([expr_aid], context="scrna_pseudobulk_dreamlet")
        res = run_scrna_pseudobulk_dreamlet(
            expr_path,
            condition_column=str(kwargs["condition_column"]),
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            unit_column=kwargs.get("unit_column"),
            cell_type_column=kwargs.get("cell_type_column"),
            target_cell_type=kwargs.get("target_cell_type"),
            covariates=tuple(str(c) for c in (kwargs.get("covariates") or ())),
            layer=insp.selected_layer,
            min_cells_per_donor=int(kwargs.get("min_cells_per_donor", 5)),
            fdr=float(kwargs.get("fdr", 0.05)),
        )
        pb_store = ChunkedExpressionStore(expr_path, layer=insp.selected_layer)
        pb_obs = pb_store.obs_frame
        pb_units_all, _ = extract_biological_units(pb_obs, unit_column=kwargs.get("unit_column"))
        cond_col = str(kwargs["condition_column"])
        ct_col = kwargs.get("cell_type_column")
        target_ct = kwargs.get("target_cell_type")
        pb_mask = (
            pb_obs[cond_col]
            .astype(str)
            .isin([str(kwargs["numerator"]), str(kwargs["denominator"])])
        )
        if ct_col is not None and target_ct is not None and str(ct_col) in pb_obs.columns:
            pb_mask = pb_mask & (pb_obs[str(ct_col)].astype(str) == str(target_ct))
        pb_units = [
            u for u, keep in zip(pb_units_all, pb_mask.tolist(), strict=True) if keep
        ] or pb_units_all
        (
            pb_mat_sha,
            pb_mat_val_sha,
            pb_mat_centered_sha,
            pb_raw_feat_sketch,
            pb_raw_samp_sketch,
        ) = _canonical_csr_blocks_matrix_fingerprints(
            pb_store.iter_csr_blocks(), pb_store.obs_names, pb_store.var_names
        )
        agg_counts, agg_meta = aggregate_donor_pseudobulk(
            pb_store,
            condition_column=cond_col,
            unit_column=kwargs.get("unit_column"),
            cell_type_column=ct_col,
            target_cell_type=target_ct,
            covariates=tuple(str(c) for c in (kwargs.get("covariates") or ())),
            min_cells_per_donor=int(kwargs.get("min_cells_per_donor", 5)),
        )
        agg_keep = (
            agg_meta[cond_col]
            .isin([str(kwargs["denominator"]), str(kwargs["numerator"])])
            .to_numpy()
        )
        if not np.all(agg_keep):
            agg_counts = agg_counts[:, agg_keep]
            agg_meta = agg_meta.iloc[agg_keep].copy()
        _, _, _, pb_agg_feat_sketch, pb_agg_samp_sketch = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix(agg_counts.T)],
            [str(d) for d in agg_meta.index.tolist()],
            pb_store.var_names,
        )
        pb_feat_sketch = sorted(
            set(pb_raw_feat_sketch[: _FEATURE_SKETCH_LIMIT // 2])
            | set(pb_agg_feat_sketch[: _FEATURE_SKETCH_LIMIT // 2])
        )
        pb_samp_sketch = sorted(
            set(pb_raw_samp_sketch[: _SAMPLE_SKETCH_LIMIT // 2])
            | set(pb_agg_samp_sketch[: _SAMPLE_SKETCH_LIMIT // 2])
        )
        cohort_prov: dict[str, Any] = {
            "pseudobulk_formula": res["formula"],
            "input_matrix_sha256": pb_mat_sha,
            "input_matrix_values_sha256": pb_mat_val_sha,
            "input_matrix_centered_sha256": pb_mat_centered_sha,
            "input_matrix_feature_sketch": pb_feat_sketch,
            "input_matrix_sample_sketch": pb_samp_sketch,
            "input_metadata_sha256": _canonical_metadata_sha256(pb_obs),
            "biological_unit_hashes": _hash_biological_units(pb_units),
        }
        pb_parents = ((expr_aid, "pseudobulk_de_input"),) if expr_aid else ()
        tid, out_path, digest = self.save_result_table(
            "pb_de", res["rows"], extra_metadata=cohort_prov, parents=pb_parents
        )
        lodo_rows: list[dict[str, Any]] = []
        raw_lodo = dict(res.get("lodo_fits") or {})
        for donor_id, drows in raw_lodo.items():
            for idx, r in enumerate(drows):
                lodo_rows.append({"lodo_fold": str(donor_id), "row_index": idx, **dict(r)})
        lodo_tid, _, lodo_sha = self.save_result_table("pb_lodo", lodo_rows, parents=pb_parents)
        if raw_lodo:
            self.ledger.add_private_identifiers([str(k) for k in raw_lodo])
            if self._private_identifiers_cache is not None:
                self._private_identifiers_cache.extend([str(k) for k in raw_lodo])
        out: dict[str, Any] = {
            "kernel_id": "scrna_pseudobulk_dreamlet",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "lodo_table_id": lodo_tid,
            "lodo_table_sha256": lodo_sha,
            "donor_count": res["donor_count"],
            "biological_unit_count": res["donor_count"],
            "n_cells_observed": res["n_cells_observed"],
            "n_genes": res["n_genes"],
            "lodo_leaveout_count": len(raw_lodo),
            **cohort_prov,
        }
        if expr_aid:
            out["input_artifact_ids"] = [expr_aid]
        return out

    def handle_spatial_svg(self, **kwargs: Any) -> dict[str, Any]:
        expr_path, expr_aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
        adata = (
            ad.read_zarr(expr_path)
            if (expr_path.suffix.lower() == ".zarr" or expr_path.is_dir())
            else ad.read_h5ad(expr_path)
        )
        coords = np.asarray(adata.obsm["spatial"], dtype=float)
        sec_col = str(kwargs.get("section_column", "section"))
        sections = (
            adata.obs[sec_col].astype(str).tolist()
            if sec_col in adata.obs.columns
            else ["S1"] * adata.n_obs
        )
        graph = build_tissue_graph(coords, sections, mode="knn", k_neighbors=6)
        mat = adata.X if sp.isspmatrix_csr(adata.X) else sp.csr_matrix(adata.X)
        res = run_sparse_spatial_svg(
            mat,
            graph,
            [str(g) for g in adata.var_names],
            min_nonzero_spots=int(kwargs.get("min_nonzero_spots", 5)),
        )
        try:
            sp_units, _ = extract_biological_units(adata.obs, unit_column=kwargs.get("unit_column"))
        except (ValueError, KeyError):
            sp_units = sections
        (
            sp_mat_sha,
            sp_mat_val_sha,
            sp_mat_centered_sha,
            sp_feat_sketch,
            sp_samp_sketch,
        ) = _canonical_csr_blocks_matrix_fingerprints(
            [mat], [str(x) for x in adata.obs_names], [str(g) for g in adata.var_names]
        )
        cohort_prov: dict[str, Any] = {
            "input_matrix_sha256": sp_mat_sha,
            "input_matrix_values_sha256": sp_mat_val_sha,
            "input_matrix_centered_sha256": sp_mat_centered_sha,
            "input_matrix_feature_sketch": sp_feat_sketch,
            "input_matrix_sample_sketch": sp_samp_sketch,
            "input_metadata_sha256": _canonical_metadata_sha256(adata.obs),
            "biological_unit_hashes": _hash_biological_units(sp_units),
        }
        svg_parents = ((expr_aid, "spatial_svg_input"),) if expr_aid else ()
        tid, out_path, digest = self.save_result_table(
            "svg", res["rows"], extra_metadata=cohort_prov, parents=svg_parents
        )
        out: dict[str, Any] = {
            "kernel_id": "spatial_svg",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_spots": res["n_spots"],
            **cohort_prov,
        }
        if expr_aid:
            out["input_artifact_ids"] = [expr_aid]
        return out

    def handle_meta_analysis(self, **kwargs: Any) -> dict[str, Any]:
        study_tables_in = list(kwargs.get("study_tables") or kwargs.get("study_table_ids") or ())
        studies: list[dict[str, tuple[float, float]]] = []
        universe: set[str] = set()
        sid = current_execution_session_id()
        for tid in study_tables_in:
            df = read_tabular_file(self.resolve_table(str(tid), session_id=sid))
            tbl: dict[str, tuple[float, float]] = {}
            for _, row in df.iterrows():
                fid = str(row["feature_id"])
                universe.add(fid)
                if pd.notna(row.get("effect")) and pd.notna(row.get("se")):
                    tbl[fid] = (float(row["effect"]), float(row["se"]))
            studies.append(tbl)
        method: Literal["REML", "DL"] = "DL" if kwargs.get("method") == "DL" else "REML"
        rows = meta_analyze_genes(studies, gene_universe=sorted(universe), method=method)
        meta_parents = tuple((str(t), "meta_study_input") for t in study_tables_in)
        tid, out_path, digest = self.save_result_table("meta", rows, parents=meta_parents)
        out: dict[str, Any] = {
            "kernel_id": "meta_analysis",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "method": method,
            "n_rows": len(rows),
        }
        if study_tables_in:
            out["input_artifact_ids"] = [str(t) for t in study_tables_in]
        return out

    def handle_scrna_ccc(self, **kwargs: Any) -> dict[str, Any]:
        expr_path, expr_aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
        pairs = [tuple(p) for p in kwargs["lr_pairs"]]
        norm: Literal["library_size_log1p", "already_normalized"] = (
            "already_normalized"
            if kwargs.get("normalization") == "already_normalized"
            else "library_size_log1p"
        )
        res = run_scrna_ccc(
            expr_path,
            [(str(a), str(b)) for a, b in pairs],
            cell_type_column=str(kwargs["cell_type_column"]),
            condition_column=str(kwargs["condition_column"]),
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            unit_column=kwargs.get("unit_column"),
            layer=kwargs.get("layer"),
            normalization=norm,
        )
        ccc_insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        ccc_store = ChunkedExpressionStore(expr_path, layer=ccc_insp.selected_layer)
        ccc_units, _ = extract_biological_units(
            ccc_store.obs_frame, unit_column=kwargs.get("unit_column")
        )
        (
            ccc_mat_sha,
            ccc_mat_val_sha,
            ccc_mat_centered_sha,
            ccc_feat_sketch,
            ccc_samp_sketch,
        ) = _canonical_csr_blocks_matrix_fingerprints(
            ccc_store.iter_csr_blocks(), ccc_store.obs_names, ccc_store.var_names
        )
        cohort_prov: dict[str, Any] = {
            "input_matrix_sha256": ccc_mat_sha,
            "input_matrix_values_sha256": ccc_mat_val_sha,
            "input_matrix_centered_sha256": ccc_mat_centered_sha,
            "input_matrix_feature_sketch": ccc_feat_sketch,
            "input_matrix_sample_sketch": ccc_samp_sketch,
            "input_metadata_sha256": _canonical_metadata_sha256(ccc_store.obs_frame),
            "biological_unit_hashes": _hash_biological_units(ccc_units),
        }
        ccc_parents = ((expr_aid, "scrna_ccc_input"),) if expr_aid else ()
        tid, out_path, digest = self.save_result_table(
            "ccc", res["rows"], extra_metadata=cohort_prov, parents=ccc_parents
        )
        out: dict[str, Any] = {
            "kernel_id": "scrna_ccc",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_rows": len(res["rows"]),
            **cohort_prov,
        }
        if expr_aid:
            out["input_artifact_ids"] = [expr_aid]
        return out

    def handle_pathways_ulm(self, **kwargs: Any) -> dict[str, Any]:
        src_tid = str(kwargs["table_id"])
        df = read_tabular_file(
            self.resolve_table(src_tid, session_id=current_execution_session_id())
        )
        df_valid = df.dropna(subset=["effect"])
        rows = pathway_ulm_activity(
            np.asarray(df_valid["effect"], dtype=float),
            df_valid["feature_id"].astype(str).tolist(),
            dict(kwargs["regulon_weights"]),
            min_set_size=int(kwargs.get("min_set_size", 3)),
        )
        tid, out_path, digest = self.save_result_table(
            "ulm", rows, parents=((src_tid, "ulm_input"),)
        )
        return {
            "kernel_id": "pathways_ulm",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_rows": len(rows),
            "input_artifact_ids": [src_tid],
        }

    def handle_scrna_nb_countsplit(self, **kwargs: Any) -> dict[str, Any]:
        expr_path, expr_aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
        insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        if not insp.count_1_verified:
            raise PermissionError(f"COUNT-1 check failed for countsplit: {insp.reasons}")
        self._assert_count_1_ancestry([expr_aid], context="scrna_nb_countsplit")
        store = ChunkedExpressionStore(expr_path, layer=insp.selected_layer)
        theta = np.full(store.n_vars, float(kwargs.get("theta", 10.0)), dtype=float)
        max_corr = kwargs.get("max_abs_cross_fold_corr", 0.25)
        f1, f2, summary = run_nb_countsplit(
            store.iter_csr_blocks(),
            theta,
            fraction=float(kwargs.get("fraction", 0.5)),
            seed=int(kwargs.get("seed", 42)),
            max_abs_cross_fold_corr=float(max_corr) if max_corr is not None else None,
        )
        sid = current_execution_session_id()
        obs_df = store.obs_frame.copy()
        obs_df.index = pd.Index([str(x) for x in store.obs_names], name=obs_df.index.name)
        var_df = store.var_frame.copy()
        var_df.index = pd.Index([str(x) for x in store.var_names], name=var_df.index.name)
        cs_parents = ((expr_aid, "countsplit_fold"),) if expr_aid else ()
        fold_ids: list[str] = []
        fold_shas: list[str] = []
        for idx, mat in ((1, f1), (2, f2)):
            fid = f"tbl_cs_fold{idx}_{uuid.uuid4().hex[:10]}"
            out_h5ad = self.outputs_dir / f"{fid}.h5ad"
            ad.AnnData(
                X=mat,
                obs=obs_df.copy(),
                var=var_df.copy(),
                layers={"counts": mat.copy()},
            ).write_h5ad(out_h5ad)
            fsha = self.register_derived_artifact(
                artifact_id=fid,
                session_id=sid,
                path=out_h5ad,
                fmt="h5ad",
                source_lane="tier1_curated",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                parents=cs_parents,
                metadata={
                    "fold": idx,
                    "n_obs": int(store.n_obs),
                    "n_vars": int(store.n_vars),
                    "obs_columns": [str(c) for c in obs_df.columns[:64]],
                },
            )
            fold_ids.append(fid)
            fold_shas.append(fsha)
        sum_tid, sum_path, sum_sha = self.save_result_table(
            "cs_diag", [dict(summary)], parents=cs_parents
        )
        out: dict[str, Any] = {
            "kernel_id": "scrna_nb_countsplit",
            "fold_1_table_id": fold_ids[0],
            "fold_1_table_sha256": fold_shas[0],
            "fold_2_table_id": fold_ids[1],
            "fold_2_table_sha256": fold_shas[1],
            "summary_table_id": sum_tid,
            "table_path": to_opaque_workspace_path(sum_path, self.workspace),
            "table_sha256": sum_sha,
            "count_1_verified": True,
            "measurement_class": "raw_integer_counts",
            "summary": dict(summary),
        }
        if expr_aid:
            out["input_artifact_ids"] = [expr_aid]
        return out

    def handle_scrna_propeller(self, **kwargs: Any) -> dict[str, Any]:
        raw_tbl = kwargs.get("counts_table") or kwargs.get("table_id")
        if raw_tbl is None:
            raise ValueError("scrna_propeller requires 'counts_table' path or table_id")
        tbl_path, tbl_aid, _ = self.resolve_input_artifact(str(raw_tbl))
        df = read_tabular_file(tbl_path)
        arm_col = str(kwargs.get("arm_column", "condition"))
        if arm_col not in df.columns:
            arm_col = "arm" if "arm" in df.columns else str(df.columns[1])
        self.record_sensitive_ids_from_df(df)
        donor_arms = df[arm_col].astype(str).tolist()
        numeric_cols = [c for c in df.select_dtypes(include=["number"]).columns if c != arm_col]
        transform: Literal["logit", "asin"] = (
            "asin" if kwargs.get("transform") == "asin" else "logit"
        )
        mat_prop = np.asarray(df[numeric_cols], dtype=float)
        res = run_scrna_propeller(
            mat_prop,
            [str(c) for c in numeric_cols],
            donor_arms,
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            transform=transform,
        )
        try:
            prop_units, _ = extract_biological_units(df, unit_column=kwargs.get("unit_column"))
        except (ValueError, KeyError):
            non_num = [c for c in df.columns if c not in numeric_cols and c != arm_col]
            prop_units = (
                df[non_num[0]].astype(str).tolist()
                if non_num
                else [str(i) for i in df.index.tolist()]
            )
        (
            prop_mat_sha,
            prop_mat_val_sha,
            prop_mat_centered_sha,
            prop_feat_sketch,
            prop_samp_sketch,
        ) = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix(mat_prop)],
            [str(u) for u in prop_units],
            [str(c) for c in numeric_cols],
        )
        cohort_prov: dict[str, Any] = {
            "input_matrix_sha256": prop_mat_sha,
            "input_matrix_values_sha256": prop_mat_val_sha,
            "input_matrix_centered_sha256": prop_mat_centered_sha,
            "input_matrix_feature_sketch": prop_feat_sketch,
            "input_matrix_sample_sketch": prop_samp_sketch,
            "input_metadata_sha256": _canonical_metadata_sha256(df),
            "biological_unit_hashes": _hash_biological_units(prop_units),
        }
        prop_parents = ((tbl_aid, "propeller_input"),) if tbl_aid else ()
        tid, out_path, digest = self.save_result_table(
            "propeller", res["rows"], extra_metadata=cohort_prov, parents=prop_parents
        )
        out: dict[str, Any] = {
            "kernel_id": "scrna_propeller",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "transform": res["transform"],
            "n_rows": len(res["rows"]),
            "biological_unit_count": len(donor_arms),
            **cohort_prov,
        }
        if tbl_aid:
            out["input_artifact_ids"] = [tbl_aid]
        return out

    def handle_dataset_transform(self, **kwargs: Any) -> dict[str, Any]:
        operation = str(kwargs["operation"])
        if operation not in ("qc_filter", "merge_cohorts", "normalize_log1p"):
            raise ValueError(f"Unsupported dataset_transform operation: {operation!r}")
        raw_exprs = kwargs.get("expressions")
        expr_path: Path | None = None
        expr_paths: list[Path] = []
        input_aids: list[str] = []
        if raw_exprs:
            for item in list(raw_exprs):
                p, aid, _ = self.resolve_input_artifact(str(item))
                expr_paths.append(p)
                if aid and aid not in input_aids:
                    input_aids.append(aid)
        if kwargs.get("expression"):
            p, aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
            expr_path = p
            if not expr_paths:
                expr_paths.append(p)
            if aid and aid not in input_aids:
                input_aids.append(aid)
        if not expr_paths and expr_path is None:
            raise ValueError("dataset_transform requires 'expression' or 'expressions'")

        ancestry_c1_ok = self._ancestry_count_1_ok(input_aids)
        sid = current_execution_session_id()
        out_aid = f"t1_ds_{uuid.uuid4().hex[:10]}"
        out_h5ad = self.outputs_dir / f"{out_aid}.h5ad"
        res = run_dataset_transform(
            operation=operation,  # type: ignore[arg-type]
            output_path=out_h5ad,
            expression_path=expr_path,
            expression_paths=expr_paths,
            layer=kwargs.get("layer"),
            min_genes=kwargs.get("min_genes"),
            max_genes=kwargs.get("max_genes"),
            min_counts=kwargs.get("min_counts"),
            max_counts=kwargs.get("max_counts"),
            max_pct_mito=kwargs.get("max_pct_mito"),
            obs_in=kwargs.get("obs_in"),
            obs_not_in=kwargs.get("obs_not_in"),
            min_cells_per_gene=kwargs.get("min_cells_per_gene"),
            min_gene_counts=kwargs.get("min_gene_counts"),
            group_column=kwargs.get("group_column"),
            cohort_labels=kwargs.get("cohort_labels"),
            cohort_column=str(kwargs.get("cohort_column", "cohort")),
            gene_id_column=kwargs.get("gene_id_column"),
            target_sum=float(kwargs.get("target_sum", 10_000.0)),
        )
        effective_c1 = bool(res["count_1_verified"]) and ancestry_c1_ok
        meas_class: Literal["raw_integer_counts", "continuous_normalized"] = (
            "raw_integer_counts" if effective_c1 else "continuous_normalized"
        )
        parents = tuple((aid, f"transform_{operation}") for aid in input_aids)
        ds_sha = self.register_derived_artifact(
            artifact_id=out_aid,
            session_id=sid,
            path=out_h5ad,
            fmt="h5ad",
            source_lane="tier1_curated",
            measurement_class=meas_class,
            count_1_verified=effective_c1,
            tainted_noncount=not effective_c1,
            parents=parents,
            metadata={
                "operation": operation,
                "n_obs_before": int(res["n_obs_before"]),
                "n_obs_after": int(res["n_obs_after"]),
                "n_vars_before": int(res["n_vars_before"]),
                "n_vars_after": int(res["n_vars_after"]),
                "count_preserving": bool(res["count_preserving"]),
                "measurement_class": meas_class,
                "count_1_verified": effective_c1,
            },
        )
        sum_rows = list(res.get("summary_rows") or ())
        sum_tid, sum_path, sum_sha = self.save_result_table(
            "transform_summary",
            sum_rows,
            extra_metadata={"operation": operation, "transformed_dataset_id": out_aid},
            parents=((out_aid, "transform_summary"),),
        )
        out: dict[str, Any] = {
            "kernel_id": "dataset_transform",
            "operation": operation,
            "transformed_dataset_id": out_aid,
            "transformed_dataset_path": to_opaque_workspace_path(out_h5ad, self.workspace),
            "transformed_dataset_sha256": ds_sha,
            "transform_summary_table_id": sum_tid,
            "transform_summary_table_path": to_opaque_workspace_path(sum_path, self.workspace),
            "transform_summary_table_sha256": sum_sha,
            "table_id": sum_tid,
            "table_sha256": sum_sha,
            "n_obs_before": int(res["n_obs_before"]),
            "n_obs_after": int(res["n_obs_after"]),
            "n_vars_before": int(res["n_vars_before"]),
            "n_vars_after": int(res["n_vars_after"]),
            "retained_obs_fraction": float(res["retained_obs_fraction"]),
            "retained_vars_fraction": float(res["retained_vars_fraction"]),
            "count_preserving": bool(res["count_preserving"]),
            "measurement_class": meas_class,
            "count_1_verified": effective_c1,
        }
        if input_aids:
            out["input_artifact_ids"] = input_aids
        return out

    def handle_pseudobulk_aggregate(self, **kwargs: Any) -> dict[str, Any]:
        expr_path, expr_aid, _ = self.resolve_input_artifact(str(kwargs["expression"]))
        insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        if not insp.count_1_verified:
            raise PermissionError(
                f"COUNT-1 verification failed for pseudobulk_aggregate: {insp.reasons}"
            )
        self._assert_count_1_ancestry([expr_aid], context="pseudobulk_aggregate")
        sid = current_execution_session_id()
        pb_aid = f"t1_pb_{uuid.uuid4().hex[:10]}"
        pb_h5ad = self.outputs_dir / f"{pb_aid}.h5ad"
        res = run_pseudobulk_aggregate(
            expr_path,
            output_h5ad_path=pb_h5ad,
            condition_column=str(kwargs.get("condition_column", "condition")),
            unit_column=kwargs.get("unit_column"),
            cell_type_column=kwargs.get("cell_type_column"),
            target_cell_type=kwargs.get("target_cell_type"),
            covariates=tuple(str(c) for c in (kwargs.get("covariates") or ())),
            layer=insp.selected_layer,
            min_cells_per_donor=int(kwargs.get("min_cells_per_donor", 5)),
        )
        pb_parents = ((expr_aid, "pseudobulk_aggregate"),) if expr_aid else ()
        pb_sha = self.register_derived_artifact(
            artifact_id=pb_aid,
            session_id=sid,
            path=pb_h5ad,
            fmt="h5ad",
            source_lane="tier1_curated",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            parents=pb_parents,
            metadata={
                "donor_count": int(res["donor_count"]),
                "biological_unit_count": int(res["biological_unit_count"]),
                "n_cells_observed": int(res["n_cells_observed"]),
                "n_genes": int(res["n_genes"]),
                "measurement_class": "raw_integer_counts",
                "count_1_verified": True,
            },
        )
        meta_rows = list(res.get("metadata_rows") or ())
        meta_df = pd.DataFrame(meta_rows)
        self.record_sensitive_ids_from_df(meta_df, unit_column=kwargs.get("unit_column"))
        meta_tid = f"tbl_pb_meta_{uuid.uuid4().hex[:10]}"
        meta_path = self.outputs_dir / f"{meta_tid}.parquet"
        pq.write_table(pa.Table.from_pandas(meta_df), meta_path)
        meta_sha = self.register_derived_artifact(
            artifact_id=meta_tid,
            session_id=sid,
            path=meta_path,
            fmt="parquet",
            source_lane="tier1_curated",
            measurement_class="metadata_only",
            count_1_verified=False,
            tainted_noncount=True,
            parents=((pb_aid, "pseudobulk_metadata"),),
            metadata={"n_rows": len(meta_rows), "biological_unit_count": int(res["donor_count"])},
        )
        cell_rows = list(res.get("cell_count_rows") or ())
        if not cell_rows:
            cell_rows = meta_rows
        cell_tid, cell_path, cell_sha = self.save_result_table(
            "pb_cells",
            cell_rows,
            extra_metadata={"biological_unit_count": int(res["donor_count"])},
            parents=pb_parents,
        )
        out: dict[str, Any] = {
            "kernel_id": "pseudobulk_aggregate",
            "pseudobulk_counts_id": pb_aid,
            "pseudobulk_counts_path": to_opaque_workspace_path(pb_h5ad, self.workspace),
            "pseudobulk_counts_sha256": pb_sha,
            "pseudobulk_metadata_id": meta_tid,
            "pseudobulk_metadata_path": to_opaque_workspace_path(meta_path, self.workspace),
            "pseudobulk_metadata_sha256": meta_sha,
            "cell_counts_table_id": cell_tid,
            "cell_counts_table_path": to_opaque_workspace_path(cell_path, self.workspace),
            "cell_counts_table_sha256": cell_sha,
            "table_id": cell_tid,
            "table_sha256": cell_sha,
            "donor_count": int(res["donor_count"]),
            "biological_unit_count": int(res["biological_unit_count"]),
            "n_cells_observed": int(res["n_cells_observed"]),
            "n_genes": int(res["n_genes"]),
            "measurement_class": "raw_integer_counts",
            "count_1_verified": True,
        }
        if expr_aid:
            out["input_artifact_ids"] = [expr_aid]
        return out

    def build_handlers(self) -> dict[str, Callable[..., dict[str, Any]]]:
        """Return the complete Tier 1 Python handler map for RuntimeExecutor."""
        return {
            "matrix_audit": self.handle_matrix_audit,
            "bulk_de": self.handle_bulk_de,
            "scrna_pseudobulk_dreamlet": self.handle_scrna_pseudobulk,
            "scrna_nb_countsplit": self.handle_scrna_nb_countsplit,
            "spatial_svg": self.handle_spatial_svg,
            "scrna_ccc": self.handle_scrna_ccc,
            "scrna_propeller": self.handle_scrna_propeller,
            "meta_analysis": self.handle_meta_analysis,
            "pathways_ulm": self.handle_pathways_ulm,
            "dataset_transform": self.handle_dataset_transform,
            "pseudobulk_aggregate": self.handle_pseudobulk_aggregate,
        }

    def _resolve_reviewed_plot_tier(
        self,
        conn: Any,
        *,
        session_id: str,
        aim_id: str,
        run_id: str,
        rrow: Any,
        arow: Any,
    ) -> Literal["L2", "L3"] | None:
        if (
            rrow is None
            or arow is None
            or str(rrow["status"]) != "completed"
            or str(rrow["purpose"]) != "confirmatory"
            or str(rrow["evidence_tier"]) not in ("L2", "L3")
            or rrow["plan_aim_id"] is None
            or str(rrow["plan_aim_id"]) != aim_id
            or str(rrow["run_branch_status"]) != "active"
            or str(arow["aim_branch_status"]) != "active"
        ):
            return None
        if str(arow["epistemic_state"]) != "E6" or str(arow["disposition"]) != "sealed":
            return None
        aim_tier = str(arow["claim_tier"])
        if aim_tier not in ("L2", "L3"):
            return None
        visible_runs = self.ledger.branch_visible_run_ids(
            session_id, str(arow["aim_branch_id"]), conn=conn
        )
        if run_id not in visible_runs:
            return None
        rev_rows = conn.execute(
            "SELECT claim_tier FROM critic_reviews "
            "WHERE session_id = ? AND aim_id = ? AND run_id = ? "
            "AND verdict = 'PASS' AND stale = 0",
            (session_id, aim_id, run_id),
        ).fetchall()
        granted = [
            str(rv["claim_tier"]) for rv in rev_rows if str(rv["claim_tier"]) in ("L2", "L3")
        ]
        if not granted:
            return None
        tier_rank = {"L2": 2, "L3": 3}
        best_rev = max(granted, key=lambda t: tier_rank[t])
        eff_tier = best_rev if tier_rank[best_rev] <= tier_rank[aim_tier] else aim_tier
        return "L3" if eff_tier == "L3" else "L2"

    def derive_plot_epistemic_header(
        self,
        *,
        session_id: str,
        aim_id: str | None,
        run_id: str | None,
        df: pd.DataFrame,
        artifact_metadata: dict[str, Any] | None = None,
        artifact_id: str | None = None,
        artifact_sha256: str | None = None,
    ) -> EpistemicPlotHeader:
        """Derive a plot epistemic header strictly from custody DB + result table."""
        ev_level: Literal["L1", "L2", "L3"] = "L1"
        ep_status: Literal["exploratory", "confirmatory", "descriptive"] = "exploratory"
        bio_units = int((artifact_metadata or {}).get("biological_unit_count") or 0)
        with self.ledger.transaction() as conn:
            rrow: Any = None
            if run_id:
                rrow = conn.execute(
                    "SELECT r.status, r.evidence_tier, r.receipt_json, r.receipt_sha256, "
                    "p.purpose, p.aim_id AS plan_aim_id, p.branch_id AS run_branch_id, "
                    "rb.status AS run_branch_status "
                    "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                    "JOIN branches rb ON p.session_id = rb.session_id "
                    "AND p.branch_id = rb.branch_id "
                    "WHERE r.run_id = ? AND r.session_id = ?",
                    (run_id, session_id),
                ).fetchone()
                if rrow is None:
                    raise PermissionError(f"Unknown run_id {run_id!r} in session {session_id!r}")
                if (
                    aim_id
                    and rrow["plan_aim_id"] is not None
                    and str(rrow["plan_aim_id"]) != aim_id
                ):
                    raise PermissionError("run_id belongs to a different aim_id")
                if bool(rrow["receipt_json"]) != bool(rrow["receipt_sha256"]):
                    raise PermissionError("Run receipt integrity check failed")
                rec_obj: Any = {}
                if rrow["receipt_json"]:
                    rec_obj = parse_strict_json(str(rrow["receipt_json"]))
                    if not isinstance(rec_obj, dict):
                        raise PermissionError("Run receipt must be a JSON object")
                    if sha256_json(rec_obj) != str(rrow["receipt_sha256"]):
                        raise PermissionError("Run receipt integrity check failed")
                self._verify_plot_receipt_binding(
                    rec_obj, artifact_id=artifact_id, artifact_sha256=artifact_sha256
                )
                if str(rrow["purpose"]) == "benchmark":
                    ep_status = "descriptive"
                if isinstance(rec_obj, dict) and rec_obj.get("biological_unit_count"):
                    bio_units = max(bio_units, int(rec_obj["biological_unit_count"]))
            if aim_id:
                arow = conn.execute(
                    "SELECT a.epistemic_state, a.claim_tier, a.disposition, "
                    "a.branch_id AS aim_branch_id, ab.status AS aim_branch_status "
                    "FROM aims a JOIN branches ab "
                    "ON a.session_id = ab.session_id AND a.branch_id = ab.branch_id "
                    "WHERE a.session_id = ? AND a.aim_id = ?",
                    (session_id, aim_id),
                ).fetchone()
                if arow is None:
                    raise PermissionError(f"Unknown aim_id {aim_id!r} in session {session_id!r}")
                if run_id:
                    elevated = self._resolve_reviewed_plot_tier(
                        conn,
                        session_id=session_id,
                        aim_id=aim_id,
                        run_id=run_id,
                        rrow=rrow,
                        arow=arow,
                    )
                    if elevated is not None:
                        ev_level = elevated
                        ep_status = "confirmatory"
        n_failed = 0
        if "status" in df.columns:
            n_failed = int((df["status"].astype(str) != "estimated").sum())
        return EpistemicPlotHeader(
            evidence_level=ev_level,
            epistemic_status=ep_status,
            biological_unit_count=max(0, bio_units),
            observation_count=int(len(df)),
            tested_universe_size=int(len(df)),
            n_failed=n_failed,
        )

    @staticmethod
    def _verify_plot_receipt_binding(
        rec_obj: Any,
        *,
        artifact_id: str | None,
        artifact_sha256: str | None,
    ) -> None:
        if artifact_id is None:
            return
        if not isinstance(rec_obj, dict):
            raise PermissionError("Run receipt must be a JSON object")
        candidates: list[tuple[str | None, str | None]] = [
            (rec_obj.get("table_id"), rec_obj.get("table_sha256")),
            (rec_obj.get("lodo_table_id"), rec_obj.get("lodo_table_sha256")),
            (rec_obj.get("summary_table_id"), rec_obj.get("table_sha256")),
            (
                rec_obj.get("rank_sensitivity_table_id"),
                rec_obj.get("rank_sensitivity_table_sha256"),
            ),
            (
                rec_obj.get("transform_summary_table_id"),
                rec_obj.get("transform_summary_table_sha256"),
            ),
            (
                rec_obj.get("pseudobulk_metadata_id"),
                rec_obj.get("pseudobulk_metadata_sha256"),
            ),
            (
                rec_obj.get("cell_counts_table_id"),
                rec_obj.get("cell_counts_table_sha256"),
            ),
        ]
        raw_harvested = rec_obj.get("harvested_outputs")
        if isinstance(raw_harvested, list):
            for entry in raw_harvested:
                if isinstance(entry, dict) and entry.get("artifact_id"):
                    candidates.append(
                        (str(entry["artifact_id"]), str(entry.get("sha256") or "") or None)
                    )
        matched = [
            (str(tid), sha)
            for tid, sha in candidates
            if tid is not None and str(tid) == artifact_id
        ]
        if not matched:
            raise PermissionError("Table artifact does not belong to specified run_id receipt")
        if artifact_sha256 is not None:
            for _, expected_sha in matched:
                if expected_sha is not None and str(expected_sha) != artifact_sha256:
                    raise PermissionError("Table digest disagrees with run receipt table_sha256")

    def propose_aim_with_parents(
        self,
        *,
        session_id: str,
        aim_id: str,
        kind: str,
        question: str,
        estimand: str,
        claim_type: str,
        definition: dict[str, Any],
        branch_id: str | None = None,
        parent_artifact_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Atomically validate active branch + parent artifacts, propose aim, and link edges."""
        self.validate_identifier(session_id, label="session_id")
        if session_id == "_workspace":
            raise PermissionError("Reserved session_id '_workspace' cannot be modified directly")
        self.validate_identifier(aim_id, label="aim_id")
        parent_ids = tuple(
            dict.fromkeys(
                self.validate_identifier(str(aid), label="parent_artifact_id")
                for aid in parent_artifact_ids
            )
        )
        branch = (branch_id.strip() if branch_id is not None else "") or f"{session_id}:main"
        definition_str = canonical_json_str(definition)
        definition_sha = sha256_bytes(definition_str.encode("utf-8"))
        question_sha = sha256_bytes(question.encode("utf-8"))
        with self.ledger.transaction() as conn:
            brow = conn.execute(
                "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
                (session_id, branch),
            ).fetchone()
            if brow is None:
                raise KeyError(f"Unknown branch_id {branch!r} in session {session_id!r}")
            if str(brow["status"]) != "active":
                raise ValueError(f"Cannot propose aim on retired branch {branch!r}")
            for aid in parent_ids:
                arow = conn.execute(
                    "SELECT 1 FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                    (session_id, aid),
                ).fetchone()
                if arow is None:
                    raise KeyError(f"Unknown parent_artifact_id {aid!r} in session {session_id!r}")
                if not self.ledger.is_artifact_visible_on_branch(
                    session_id, branch, aid, conn=conn
                ):
                    raise PermissionError(
                        f"parent_artifact_id {aid!r} is not visible on branch {branch!r}"
                    )
            conn.execute(
                "INSERT INTO aims (aim_id, session_id, branch_id, kind, question, estimand, "
                "claim_type, epistemic_state, claim_tier, disposition, definition_json, "
                "clinical_release_allowed, updated_revision) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'E0', 'none', 'active', ?, 0, 0)",
                (
                    aim_id,
                    session_id,
                    branch,
                    kind,
                    question,
                    estimand,
                    claim_type,
                    definition_str,
                ),
            )
            rev = self.ledger.bump_revision(conn, session_id)
            conn.execute(
                "UPDATE aims SET updated_revision = ? WHERE session_id = ? AND aim_id = ?",
                (rev, session_id, aim_id),
            )
            self.ledger.append_event(
                conn,
                session_id=session_id,
                kind="aim_proposed",
                payload={
                    "aim_id": aim_id,
                    "branch_id": branch,
                    "kind": kind,
                    "estimand": estimand,
                    "claim_type": claim_type,
                    "question_sha256": question_sha,
                    "definition_sha256": definition_sha,
                },
            )
            for aid in parent_ids:
                add_dependency_edge(
                    conn,
                    session_id=session_id,
                    source_kind="artifact",
                    source_id=aid,
                    target_kind="aim",
                    target_id=aim_id,
                    edge_use="compute",
                )
        return {
            "aim_id": aim_id,
            "branch_id": branch,
            "epistemic_state": "E0",
            "claim_tier": "none",
            "revision": rev,
        }

    def _assert_aim_transition_branch_ok(
        self,
        conn: Any,
        *,
        session_id: str,
        aim_id: str,
        target_state: str,
        plan_id: str | None,
        check_plan: bool,
    ) -> tuple[str | None, int | None]:
        aim_row = conn.execute(
            "SELECT a.branch_id, b.status AS branch_status "
            "FROM aims a JOIN branches b "
            "ON a.session_id = b.session_id AND a.branch_id = b.branch_id "
            "WHERE a.session_id = ? AND a.aim_id = ?",
            (session_id, aim_id),
        ).fetchone()
        if aim_row is None:
            raise KeyError(f"Unknown aim_id {aim_id!r} in session {session_id!r}")
        aim_branch_id = str(aim_row["branch_id"])
        if target_state != "E_ABSTAIN" and str(aim_row["branch_status"]) != "active":
            raise ValueError(f"Cannot advance aim {aim_id!r} on retired branch {aim_branch_id!r}")
        if not (plan_id and check_plan):
            return None, None
        prow = conn.execute(
            "SELECT p.plan_sha256, p.branch_id, pb.status AS branch_status "
            "FROM plans p JOIN branches pb "
            "ON p.session_id = pb.session_id AND p.branch_id = pb.branch_id "
            "WHERE p.plan_id = ? AND p.session_id = ?",
            (str(plan_id), session_id),
        ).fetchone()
        if prow is None:
            raise ValueError(f"Unknown plan_id: {plan_id}")
        anc_ids = {
            str(b["branch_id"])
            for b in self.ledger.branch_ancestry(session_id, aim_branch_id, conn=conn)
        }
        if target_state != "E_ABSTAIN" and (
            str(prow["branch_id"]) not in anc_ids or str(prow["branch_status"]) != "active"
        ):
            raise ValueError(
                f"Plan {plan_id!r} belongs to retired or non-ancestor branch {prow['branch_id']!r}"
            )
        srow = conn.execute(
            "SELECT revision FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        expected_rev = int(srow["revision"]) if srow is not None else 1
        return str(prow["plan_sha256"]), expected_rev

    def _check_de_seal(
        self, conn: Any, session_id: str, aim_id: str, run_id: str | None, review_id: str | None
    ) -> None:
        """Recheck the exact recorded evidence while custody holds the writer transaction."""
        row = conn.execute(
            "SELECT p.kernel_id,c.report_json,c.report_sha256,c.stale,c.verdict,c.claim_tier "
            "FROM critic_reviews c JOIN runs r ON r.run_id=c.run_id AND r.session_id=c.session_id "
            "JOIN plans p ON p.plan_id=r.plan_id WHERE c.session_id=? AND c.aim_id=? "
            "AND c.run_id=? AND c.review_id=?",
            (session_id, aim_id, run_id, review_id),
        ).fetchone()
        if row is None or row["stale"] or row["verdict"] != "PASS" or not run_id:
            raise ValueError("E6 requires a non-stale matching PASS")
        if row["kernel_id"] not in ("bulk_de", "scrna_pseudobulk_dreamlet"):
            return
        report = self._safe_dict_json(row["report_json"])
        scope = report.get("review_scope")
        if (
            sha256_json(report) != row["report_sha256"]
            or report.get("review_id") != review_id
            or not isinstance(scope, dict)
            or scope.get("version") != 1
            or scope.get("run_id") != run_id
            or scope.get("aim_id") != aim_id
            or scope.get("requested_tier") != row["claim_tier"]
        ):
            raise ValueError("E6 requires a bound DE review")
        # A second BEGIN IMMEDIATE here would deadlock. All lookups on this reader
        # see the committed prefix protected by the outer BEGIN IMMEDIATE.
        reader = WorkspaceKernelService(
            workspace=self.workspace,
            ledger=CustodyLedger(self.ledger.db_path, read_only=True),
            dag=self.dag,
            outputs_dir=self.outputs_dir,
            allowed_managed_dirs=self._allowed_managed_dirs,
            allowed_input_managed_dirs=self._allowed_input_managed_dirs,
            privacy_class=self.privacy_class,
            create_dirs=False,
        )
        if not reader.ledger.verify_chain()[0]:
            raise ValueError("Invalid DE review chain")
        reader._recheck_review(session_id, scope, report)

    def _recheck_review(
        self, session_id: str, scope: dict[str, Any], report: dict[str, Any]
    ) -> None:
        aim = self._review_aim(session_id, scope["aim_id"])
        if (
            not aim
            or sha256_json(aim) != report["reviewed_aim_sha256"]
            or aim["claim_type"] != scope["claim_type"]
            or aim["design_kind"] != scope["design_kind"]
        ):
            raise ValueError("E6 aim or claim changed")
        _, _, path, tid, branch = self._load_run_for_critic(
            session_id=session_id,
            aim_id=scope["aim_id"],
            run_id=scope["run_id"],
            table_id=scope["table_id"],
        )
        if not path or not tid:
            raise ValueError("Missing E6 DE table")
        expected = report["table_census"]
        self._recheck_cohort(
            session_id, scope["run_id"], path, scope["claim_type"], expected["primary"]
        )
        if scope["requested_tier"] == "L3":
            ext = scope["external_table_id"]
            ok, _, sha, rid = self._external_l3_provenance_valid(
                session_id=session_id,
                aim_branch_id=branch,
                primary_run_id=scope["run_id"],
                primary_table_id=tid,
                external_table_id=ext,
            )
            if not ok or not rid or sha != expected["external"]["table_sha256"]:
                raise ValueError("E6 external cohort provenance changed")
            self._recheck_cohort(
                session_id,
                rid,
                self.resolve_table(ext, session_id=session_id),
                scope["claim_type"],
                expected["external"],
            )

    def _recheck_cohort(
        self, session_id: str, run_id: str, path: Path, claim: ClaimType, expected: dict[str, Any]
    ) -> None:
        current: dict[str, Any] = {}
        self._load_critic_table_rows(
            path, claim_type=claim, session_id=session_id, run_id=run_id, census=current
        )
        if not current.get("adjustment_verified") or sha256_json(current) != sha256_json(expected):
            raise ValueError("DE evidence changed since review")

    def transition_aim_with_approvals(
        self,
        *,
        session_id: str,
        aim_id: str,
        target_state: Literal["E0", "E1", "E2", "E3", "E4", "E5", "E6", "E_ABSTAIN"],
        plan_id: str | None = None,
        run_id: str | None = None,
        review_id: str | None = None,
        requested_tier: Literal["none", "L1", "L2", "L3"] = "none",
        approvals: list[Any] | None = None,
        approval: Any | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """Verify Ed25519 signed approvals against trust store and transition an aim atomically."""
        if target_state == "E5" and not plan_id:
            raise PermissionError("Transition to E5 requires a frozen plan_id")
        need_trust = bool(target_state == "E5" or (plan_id and (approvals or approval)))
        trust_store = load_trust_store(self.workspace, required=True) if need_trust else None

        outcome: dict[str, Any] | None = None
        if target_state == "E_ABSTAIN":
            outcome = calibrated_abstention(
                reason_code="OPERATOR_OR_GATE_ABSTENTION",
                explanation=reason or "Abstained due to unmet validity gate",
                blocking_gates=[reason or "validity_gate"],
            )

        with self.ledger.transaction() as conn:
            plan_sha, expected_rev = self._assert_aim_transition_branch_ok(
                conn,
                session_id=session_id,
                aim_id=aim_id,
                target_state=target_state,
                plan_id=plan_id,
                check_plan=bool(target_state == "E5" or approvals or approval),
            )

            if plan_id and (approvals or approval):
                assert trust_store is not None and plan_sha is not None
                if approvals is not None:
                    recs = verify_dual_approvals(
                        plan_sha256=plan_sha,
                        plan_id=str(plan_id),
                        session_id=session_id,
                        approvals=list(approvals),
                        signers=trust_store,
                        acceptable_role_pairs=ACCEPTABLE_ROLE_PAIRS,
                        expected_revision=expected_rev,
                    )
                elif approval is not None:
                    recs = [
                        verify_approval(
                            plan_sha256=plan_sha,
                            plan_id=str(plan_id),
                            session_id=session_id,
                            approval=approval,
                            signers=trust_store,
                            allowed_roles={"author", "reviewer", "operator"},
                            expected_revision=expected_rev,
                        )
                    ]
                else:
                    recs = []
                for rec in recs:
                    approval_id = f"app-{uuid.uuid4().hex[:12]}"
                    seq, _ = self.ledger.append_event(
                        conn,
                        session_id=session_id,
                        kind="approval_verified",
                        payload={
                            "approval_id": approval_id,
                            "plan_id": str(plan_id),
                            "plan_sha256": plan_sha,
                            "role": rec["role"],
                            "signer_id": rec["signer_id"],
                            "key_id": rec["key_id"],
                            "public_key_sha256": rec["public_key_sha256"],
                            "nonce": rec["nonce"],
                            "signature": rec["signature"],
                            "approval_sha256": rec["approval_sha256"],
                        },
                    )
                    conn.execute(
                        "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                        "signer_id, public_key_sha256, nonce, approval_sha256, signature, "
                        "payload_json, verified_at, event_seq) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            approval_id,
                            str(plan_id),
                            plan_sha,
                            rec["role"],
                            rec["key_id"],
                            rec["signer_id"],
                            rec["public_key_sha256"],
                            rec["nonce"],
                            rec["approval_sha256"],
                            rec["signature"],
                            rec["payload_json"],
                            utc_now_iso(),
                            seq,
                        ),
                    )

            if target_state == "E5":
                assert trust_store is not None and plan_sha is not None
                arows = conn.execute(
                    "SELECT role, signer_id, public_key_sha256, signature, payload_json "
                    "FROM approvals WHERE plan_id = ? AND plan_sha256 = ?",
                    (str(plan_id), plan_sha),
                ).fetchall()
                fresh_valid_rows: list[dict[str, Any]] = []
                for ar in arows:
                    try:
                        parsed_pay = parse_strict_json(str(ar["payload_json"]))
                        if not isinstance(parsed_pay, dict):
                            continue
                        reverified = verify_approval(
                            plan_sha256=plan_sha,
                            plan_id=str(plan_id),
                            session_id=session_id,
                            approval={"payload": parsed_pay, "signature": str(ar["signature"])},
                            signers=trust_store,
                            allowed_roles={"author", "reviewer", "operator"},
                            expected_revision=expected_rev,
                        )
                    except (ValueError, KeyError):
                        continue
                    fresh_valid_rows.append(reverified)
                if not has_valid_dual_approval_pair(fresh_valid_rows):
                    raise PermissionError(
                        "Transition to E5 requires dual distinct-signer Ed25519 approvals "
                        "from currently trusted signers matching the active session revision"
                    )

            if target_state == "E6":
                self._check_de_seal(conn, session_id, aim_id, run_id, review_id)
            return transition_aim(
                self.ledger,
                session_id=session_id,
                aim_id=aim_id,
                target_state=target_state,
                plan_id=str(plan_id) if plan_id else None,
                run_id=str(run_id) if run_id else None,
                review_id=str(review_id) if review_id else None,
                requested_tier=requested_tier,
                outcome=outcome,
                reason=reason,
                conn=conn,
            )

    @staticmethod
    def _effective_calibration_status(
        plan_cal: str,
        receipt: dict[str, Any],
    ) -> str:
        """Return effective calibration status, never higher than plans.calibration_status."""
        rec_cal = receipt.get("calibration_status")
        if plan_cal != "calibrated_L2":
            return plan_cal
        if isinstance(rec_cal, str) and rec_cal in (
            "uncalibrated_L1",
            "operator_acknowledged_L1",
            "calibrated_L2",
        ):
            return rec_cal
        return plan_cal

    @staticmethod
    def _is_bulk_de_calibrated_count_model(
        rec: dict[str, Any],
        art_meta: dict[str, Any],
        plan_obj: dict[str, Any],
    ) -> bool:
        """Verify bulk_de runs used COUNT-1 raw_integer_counts with negative_binomial_irls_lrt."""
        kernel_id = str(rec.get("kernel_id") or plan_obj.get("kernel_id") or "")
        if kernel_id != "bulk_de":
            return True
        rec_model = rec.get("model")
        meta_model = art_meta.get("model")
        if rec_model is not None and meta_model is not None and str(rec_model) != str(meta_model):
            return False
        eff_model = rec_model if rec_model is not None else meta_model
        if str(eff_model or "") != "negative_binomial_irls_lrt":
            return False
        rec_mc = rec.get("measurement_class")
        meta_mc = art_meta.get("measurement_class")
        if rec_mc is not None and meta_mc is not None and str(rec_mc) != str(meta_mc):
            return False
        params = plan_obj.get("parameters")
        param_mc = params.get("measurement_class") if isinstance(params, dict) else None
        eff_mc = rec_mc if rec_mc is not None else (meta_mc if meta_mc is not None else param_mc)
        if str(eff_mc or "") != "raw_integer_counts":
            return False
        rec_c1 = rec.get("count_1_verified") if "count_1_verified" in rec else None
        meta_c1 = art_meta.get("count_1_verified") if "count_1_verified" in art_meta else None
        if rec_c1 is not None and meta_c1 is not None and bool(rec_c1) != bool(meta_c1):
            return False
        eff_c1 = rec_c1 if rec_c1 is not None else meta_c1
        return eff_c1 is True

    def _load_artifact_metadata(
        self, *, session_id: str, artifact_id: str | None
    ) -> dict[str, Any]:
        if artifact_id is None:
            return {}
        with self.ledger.transaction() as conn:
            art_row = conn.execute(
                "SELECT metadata_json FROM artifacts WHERE artifact_id = ? AND session_id = ?",
                (artifact_id, session_id),
            ).fetchone()
        if art_row is None or not art_row["metadata_json"]:
            return {}
        parsed_meta = parse_strict_json(str(art_row["metadata_json"]))
        return parsed_meta if isinstance(parsed_meta, dict) else {}

    def _fetch_active_run_and_aim_branch(
        self, *, session_id: str, aim_id: str, run_id: str
    ) -> tuple[Any, str]:
        with self.ledger.transaction() as conn:
            aim_row = conn.execute(
                "SELECT a.branch_id, b.status AS branch_status "
                "FROM aims a JOIN branches b "
                "ON a.session_id = b.session_id AND a.branch_id = b.branch_id "
                "WHERE a.session_id = ? AND a.aim_id = ?",
                (session_id, aim_id),
            ).fetchone()
            if aim_row is None:
                raise KeyError(f"Unknown aim_id {aim_id!r} in session {session_id!r}")
            aim_branch_id = str(aim_row["branch_id"])
            if str(aim_row["branch_status"]) != "active":
                raise PermissionError(
                    f"Cannot run critic_review on retired branch {aim_branch_id!r}"
                )
            row = conn.execute(
                "SELECT r.status, r.plan_id, r.receipt_json, r.receipt_sha256, "
                "r.evidence_tier, p.calibration_status, p.purpose, p.aim_id AS plan_aim_id, "
                "p.plan_json AS plan_json, p.kernel_id AS kernel_id, "
                "p.branch_id AS run_branch_id, rb.status AS run_branch_status "
                "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "JOIN branches rb ON p.session_id = rb.session_id AND p.branch_id = rb.branch_id "
                "WHERE r.run_id = ? AND r.session_id = ?",
                (run_id, session_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown run_id {run_id!r} in session {session_id!r}")
            if str(row["run_branch_status"]) != "active":
                raise PermissionError(
                    f"Cannot run critic_review on run {run_id!r} from retired branch "
                    f"{row['run_branch_id']!r}"
                )
            visible_runs = self.ledger.branch_visible_run_ids(session_id, aim_branch_id, conn=conn)
            if run_id not in visible_runs:
                raise PermissionError(
                    f"run_id {run_id!r} is not visible on aim branch {aim_branch_id!r}"
                )
        return row, aim_branch_id

    def _load_run_for_critic(
        self,
        *,
        session_id: str,
        aim_id: str,
        run_id: str,
        table_id: str | None,
    ) -> tuple[str, str, Path | None, str | None, str]:
        self.validate_identifier(aim_id, label="aim_id")
        row, aim_branch_id = self._fetch_active_run_and_aim_branch(
            session_id=session_id, aim_id=aim_id, run_id=run_id
        )
        if str(row["status"]) != "completed":
            raise ValueError(f"critic_review requires a completed run; got {row['status']!r}")
        receipt = parse_strict_json(str(row["receipt_json"])) if row["receipt_json"] else {}
        if not isinstance(receipt, dict):
            raise PermissionError("Run receipt must be a JSON object")
        if bool(row["receipt_json"]) != bool(row["receipt_sha256"]) or (
            row["receipt_json"] and sha256_json(receipt) != str(row["receipt_sha256"])
        ):
            raise PermissionError("Run receipt integrity check failed: receipt_sha256 mismatch")
        run_aim = receipt.get("aim_id") or row["plan_aim_id"]
        if str(row["purpose"]) == "confirmatory" and run_aim is None:
            raise PermissionError("Confirmatory run receipt/plan must be bound to an aim_id")
        if run_aim is not None and str(run_aim) != aim_id:
            raise PermissionError("run_id belongs to a different aim_id")
        rec_tid = receipt.get("table_id")
        rec_sha = receipt.get("table_sha256")
        if table_id and rec_tid is None:
            raise PermissionError("Run receipt has no table_id; caller table_id rejected")
        if table_id and rec_tid and str(table_id) != str(rec_tid):
            raise PermissionError("Requested table_id does not match run receipt table_id")
        eff_tid = str(table_id or rec_tid) if (table_id or rec_tid) else None
        if eff_tid and not self.ledger.is_artifact_visible_on_branch(
            session_id, aim_branch_id, eff_tid
        ):
            raise PermissionError(
                f"Primary table {eff_tid!r} is not visible on aim branch {aim_branch_id!r}"
            )
        prim_path = self.resolve_table(eff_tid, session_id=session_id) if eff_tid else None
        if prim_path is not None and rec_sha and sha256_file(prim_path) != str(rec_sha):
            raise PermissionError("Table digest disagrees with run receipt table_sha256")
        prim_meta = self._load_artifact_metadata(session_id=session_id, artifact_id=eff_tid)
        plan_obj_raw = parse_strict_json(str(row["plan_json"])) if row["plan_json"] else {}
        plan_obj = plan_obj_raw if isinstance(plan_obj_raw, dict) else {}
        eff_cal = self._effective_calibration_status(str(row["calibration_status"]), receipt)
        if str(row["purpose"]) == "confirmatory" and str(row["evidence_tier"]) not in ("L2", "L3"):
            eff_cal = "uncalibrated_L1"
        if eff_cal == "calibrated_L2" and not self._is_bulk_de_calibrated_count_model(
            receipt, prim_meta, plan_obj
        ):
            eff_cal = "uncalibrated_L1"
        return eff_cal, str(row["purpose"]), prim_path, eff_tid, aim_branch_id

    def _assert_probe_table_branch_ok(
        self, *, session_id: str, aim_branch_id: str, table_id: str
    ) -> None:
        with self.ledger.transaction() as conn:
            if not self.ledger.is_artifact_visible_on_branch(
                session_id, aim_branch_id, table_id, conn=conn
            ):
                raise PermissionError(
                    f"Probe table {table_id!r} is not visible on aim branch {aim_branch_id!r}"
                )
            prod_rows = conn.execute(
                "SELECT source_id FROM dependency_edges "
                "WHERE session_id = ? AND source_kind = 'run' "
                "AND target_kind = 'artifact' AND target_id = ?",
                (session_id, table_id),
            ).fetchall()
            run_ids = [str(r["source_id"]) for r in prod_rows]
            arow = conn.execute(
                "SELECT metadata_json FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                (session_id, table_id),
            ).fetchone()
            if arow is not None and arow["metadata_json"]:
                meta = parse_strict_json(str(arow["metadata_json"]))
                if (
                    isinstance(meta, dict)
                    and isinstance(meta.get("run_id"), str)
                    and meta["run_id"]
                ):
                    run_ids.append(str(meta["run_id"]))
            for rid in dict.fromkeys(run_ids):
                rrow = conn.execute(
                    "SELECT p.branch_id, b.status AS branch_status "
                    "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                    "JOIN branches b ON p.session_id = b.session_id AND p.branch_id = b.branch_id "
                    "WHERE r.session_id = ? AND r.run_id = ?",
                    (session_id, rid),
                ).fetchone()
                if rrow is not None and str(rrow["branch_status"]) != "active":
                    raise PermissionError(
                        f"Probe table {table_id!r} belongs to retired branch {rrow['branch_id']!r}"
                    )

    def _collect_critic_probes(
        self,
        *,
        session_id: str,
        aim_branch_id: str | None = None,
        primary_rows: list[dict[str, Any]],
        lodo_table_id: str | None,
        lodo_fits: dict[str, list[dict[str, Any]]] | None,
        empty_droplet_counts: dict[str, int] | None,
        library_depths: list[float] | None,
        group_labels: list[str] | None,
        donor_proportions: dict[str, dict[str, list[float]]] | None,
        null_table_id: str | None,
    ) -> tuple[dict[str, Any], list[str]]:
        probes: dict[str, Any] = {}
        holds: list[str] = []
        eff_lodo = lodo_fits
        if lodo_table_id:
            if aim_branch_id is not None:
                self._assert_probe_table_branch_ok(
                    session_id=session_id, aim_branch_id=aim_branch_id, table_id=lodo_table_id
                )
            ldf = read_tabular_file(self.resolve_table(lodo_table_id, session_id=session_id))
            grouped: dict[str, list[dict[str, Any]]] = {}
            for _, lrow in ldf.iterrows():
                rdict = dict(lrow)
                fold_key = str(rdict.pop("lodo_fold", "fold"))
                grouped.setdefault(fold_key, []).append(rdict)
            eff_lodo = grouped
        if eff_lodo and primary_rows:
            lodo = run_lodo_probe(primary_rows, eff_lodo)
            probes["FP-LODO"] = lodo
            holds.extend(lodo.get("holds", []))
        if empty_droplet_counts and primary_rows:
            amb = run_ambient_probe(primary_rows, dict(empty_droplet_counts))
            probes["FP-AMBIENT"] = amb
            holds.extend(amb.get("holds", []))
        if library_depths and group_labels and primary_rows:
            depth = run_depth_probe(
                primary_rows,
                [float(x) for x in library_depths],
                [str(x) for x in group_labels],
            )
            probes["FP-DEPTH"] = depth
            holds.extend(depth.get("holds", []))
        if donor_proportions:
            comp = run_composition_probe(dict(donor_proportions))
            probes["FP-COMP"] = comp
            holds.extend(comp.get("holds", []))
        if null_table_id:
            if aim_branch_id is not None:
                self._assert_probe_table_branch_ok(
                    session_id=session_id, aim_branch_id=aim_branch_id, table_id=null_table_id
                )
            ndf = read_tabular_file(self.resolve_table(null_table_id, session_id=session_id))
            if "p_value" in ndf.columns:
                p_null = [float(x) for x in ndf["p_value"].dropna().tolist()]
                null_probe = run_null_probe(p_null)
                probes["FP-NULL"] = null_probe
                holds.extend(null_probe.get("holds", []))
        return probes, holds

    @staticmethod
    def _parse_finite_float(val: Any) -> float | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            fval = float(val)
        except (TypeError, ValueError):
            return None
        return fval if math.isfinite(fval) else None

    @classmethod
    def _row_has_invalid_stats(cls, row: dict[str, Any], *, require_se: bool) -> bool:
        if "effect" in row and cls._parse_finite_float(row.get("effect")) is None:
            return True
        pval: float | None = None
        if "p_value" in row and row.get("p_value") is not None:
            pval = cls._parse_finite_float(row.get("p_value"))
            if pval is None or pval < 0.0 or pval > 1.0:
                return True
        qval: float | None = None
        if "q_value" in row:
            qval = cls._parse_finite_float(row.get("q_value"))
            if qval is None or qval < 0.0 or qval > 1.0:
                return True
        if pval is not None and qval is not None and pval > qval + 1e-12:
            return True
        if require_se:
            sval = cls._parse_finite_float(row.get("se"))
            if sval is None or sval <= 0.0:
                return True
        return False

    @classmethod
    def _has_non_finite_stats(cls, rows: list[dict[str, Any]], *, require_se: bool = False) -> bool:
        return any(cls._row_has_invalid_stats(r, require_se=require_se) for r in rows)

    @staticmethod
    def _merge_str_list_field(
        rec: dict[str, Any], art_meta: dict[str, Any], key: str
    ) -> tuple[list[str] | None, bool]:
        rec_raw = rec.get(key)
        meta_raw = art_meta.get(key)
        rec_val = sorted({str(x) for x in rec_raw if str(x)}) if isinstance(rec_raw, list) else None
        meta_val = (
            sorted({str(x) for x in meta_raw if str(x)}) if isinstance(meta_raw, list) else None
        )
        if rec_val is not None and meta_val is not None and rec_val != meta_val:
            return None, False
        return (rec_val if rec_val is not None else meta_val), True

    @classmethod
    def _extract_cohort_provenance(
        cls, rec: dict[str, Any], art_meta: dict[str, Any]
    ) -> _CohortProvenance:
        def _bad() -> _CohortProvenance:
            return _CohortProvenance(None, None, None, None, None, None, None, False)

        mat_rec = str(rec["input_matrix_sha256"]) if rec.get("input_matrix_sha256") else None
        mat_meta = (
            str(art_meta["input_matrix_sha256"]) if art_meta.get("input_matrix_sha256") else None
        )
        if mat_rec and mat_meta and mat_rec != mat_meta:
            return _bad()
        val_rec = (
            str(rec["input_matrix_values_sha256"])
            if rec.get("input_matrix_values_sha256")
            else None
        )
        val_meta = (
            str(art_meta["input_matrix_values_sha256"])
            if art_meta.get("input_matrix_values_sha256")
            else None
        )
        if val_rec and val_meta and val_rec != val_meta:
            return _bad()
        cent_rec = (
            str(rec["input_matrix_centered_sha256"])
            if rec.get("input_matrix_centered_sha256")
            else None
        )
        cent_meta = (
            str(art_meta["input_matrix_centered_sha256"])
            if art_meta.get("input_matrix_centered_sha256")
            else None
        )
        if cent_rec and cent_meta and cent_rec != cent_meta:
            return _bad()
        meta_rec = str(rec["input_metadata_sha256"]) if rec.get("input_metadata_sha256") else None
        meta_meta = (
            str(art_meta["input_metadata_sha256"])
            if art_meta.get("input_metadata_sha256")
            else None
        )
        if meta_rec and meta_meta and meta_rec != meta_meta:
            return _bad()
        units, units_ok = cls._merge_str_list_field(rec, art_meta, "biological_unit_hashes")
        feat_sk, feat_ok = cls._merge_str_list_field(rec, art_meta, "input_matrix_feature_sketch")
        samp_sk, samp_ok = cls._merge_str_list_field(rec, art_meta, "input_matrix_sample_sketch")
        if not (units_ok and feat_ok and samp_ok):
            return _bad()
        return _CohortProvenance(
            matrix_sha256=mat_rec or mat_meta,
            values_sha256=val_rec or val_meta,
            centered_sha256=cent_rec or cent_meta,
            metadata_sha256=meta_rec or meta_meta,
            biological_unit_hashes=units,
            feature_sketch=feat_sk,
            sample_sketch=samp_sk,
            consistent=True,
        )

    @staticmethod
    def _canonical_rows_digest(rows: list[dict[str, Any]]) -> str:
        norm = sorted(
            [
                str(r.get("feature_id", "")),
                (
                    round(float(r["effect"]), 8)
                    if r.get("effect") is not None and math.isfinite(float(r["effect"]))
                    else None
                ),
                (
                    round(float(r["p_value"]), 12)
                    if r.get("p_value") is not None and math.isfinite(float(r["p_value"]))
                    else None
                ),
            ]
            for r in rows
        )
        return sha256_json(norm)

    @classmethod
    def _is_external_clone(
        cls,
        *,
        external_table_id: str,
        eff_tid: str | None,
        ext_path: Path,
        prim_path: Path,
        primary_rows: list[dict[str, Any]],
        ext_rows: list[dict[str, Any]],
    ) -> bool:
        if (eff_tid and external_table_id == eff_tid) or (
            sha256_file(ext_path) == sha256_file(prim_path)
        ):
            return True
        return False

    @classmethod
    def _requires_similarity_review(
        cls, primary_rows: list[dict[str, Any]], ext_rows: list[dict[str, Any]]
    ) -> bool:
        """Concordance is a reason for independent review, never proof of copying."""
        if (
            primary_rows
            and ext_rows
            and cls._canonical_rows_digest(primary_rows) == cls._canonical_rows_digest(ext_rows)
        ):
            return True
        pmap = {str(r.get("feature_id", "")): r for r in primary_rows}
        emap = {str(r.get("feature_id", "")): r for r in ext_rows}
        common = sorted(pmap.keys() & emap.keys())
        paired: list[tuple[float, float]] = []
        for g in common:
            pe_raw = pmap[g].get("effect")
            ee_raw = emap[g].get("effect")
            if pe_raw is not None and ee_raw is not None:
                pe, ee = float(pe_raw), float(ee_raw)
                if math.isfinite(pe) and math.isfinite(ee):
                    paired.append((pe, ee))
        if len(paired) >= 3:
            p_vec = np.asarray([x[0] for x in paired], dtype=float)
            e_vec = np.asarray([x[1] for x in paired], dtype=float)
            if float(np.max(np.abs(p_vec - e_vec))) <= 1e-4:
                return True
            if len(set(p_vec.tolist())) > 1 and len(set(e_vec.tolist())) > 1:
                if float(np.std(p_vec)) > 1e-12 and float(np.std(e_vec)) > 1e-12:
                    corr = float(np.corrcoef(p_vec, e_vec)[0, 1])
                    if math.isfinite(corr) and corr >= 0.99:
                        return True
                sp_res: Any = sp_stats.spearmanr(p_vec, e_vec)
                sp_rho = float(getattr(sp_res, "statistic", sp_res[0]))
                if math.isfinite(sp_rho) and sp_rho >= 0.99:
                    return True
        return False

    def _plan_input_fingerprints(self, plan: Any, *, session_id: str | None = None) -> set[str]:
        """Collect resolved content hashes for expression/metadata inputs declared in a plan."""
        fps: set[str] = set()
        if not isinstance(plan, dict):
            return fps
        params = plan.get("parameters")
        if not isinstance(params, dict):
            return fps
        for key in ("expression", "h5ad", "spatial_h5ad", "adata", "counts", "input", "metadata"):
            val = params.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            try:
                p = self.resolve_ws_path(val, allow_managed_inputs=True, session_id=session_id)
            except Exception:
                fps.add(f"raw:{val}")
                continue
            if p.is_file():
                fps.add(f"sha256:{sha256_file(p)}")
            elif p.is_dir():
                fps.add(f"dir_sha256:{_dir_tree_sha256(p)}")
        return fps

    @staticmethod
    def _sketches_overlap(prim: Sequence[str] | None, ext: Sequence[str] | None) -> bool:
        if not prim or not ext:
            return False
        sa = set(prim)
        sb = set(ext)
        denom = min(len(sa), len(sb))
        if denom < 3:
            return False
        common = len(sa & sb)
        return common >= 3 and (common / denom) >= 0.25

    @classmethod
    def _compare_cohort_provenance(
        cls,
        prim_prov: _CohortProvenance,
        ext_prov: _CohortProvenance,
    ) -> tuple[bool, str | None]:
        if not prim_prov.consistent or not ext_prov.consistent:
            return False, "L3_cohort_provenance_mismatch"
        if not prim_prov.biological_unit_hashes or not ext_prov.biological_unit_hashes:
            return False, "L3_external_cohort_requires_biological_unit_provenance"
        if not set(prim_prov.biological_unit_hashes).isdisjoint(
            set(ext_prov.biological_unit_hashes)
        ):
            return False, "L3_external_cohort_must_have_disjoint_biological_units"
        if (
            not prim_prov.matrix_sha256
            or not ext_prov.matrix_sha256
            or not prim_prov.values_sha256
            or not ext_prov.values_sha256
            or not prim_prov.centered_sha256
            or not ext_prov.centered_sha256
        ):
            return False, "L3_external_cohort_requires_input_matrix_digest"
        if prim_prov.matrix_sha256 == ext_prov.matrix_sha256:
            return False, "L3_external_cohort_must_use_independent_expression_input"
        if (
            prim_prov.values_sha256 == ext_prov.values_sha256
            or prim_prov.centered_sha256 == ext_prov.centered_sha256
            or cls._sketches_overlap(prim_prov.feature_sketch, ext_prov.feature_sketch)
            or cls._sketches_overlap(prim_prov.sample_sketch, ext_prov.sample_sketch)
        ):
            return False, "L3_similarity_requires_independent_review"
        if not prim_prov.metadata_sha256 or not ext_prov.metadata_sha256:
            return False, "L3_external_cohort_requires_input_metadata_digest"
        if prim_prov.metadata_sha256 == ext_prov.metadata_sha256:
            return False, "L3_external_cohort_must_use_independent_metadata_input"
        return True, None

    def _validate_external_l3_candidate(
        self,
        conn: Any,
        *,
        er: Any,
        rec: dict[str, Any],
        primary_run_id: str,
        frozen_events: Sequence[Any],
        prim_prov: _CohortProvenance,
        prim_fps: set[str],
        ext_meta: dict[str, Any],
    ) -> tuple[bool, str | None, str | None]:
        if sha256_json(rec) != str(er["receipt_sha256"]):
            return False, "L3_external_cohort_receipt_tampered", None
        if str(er["run_id"]) == primary_run_id:
            return False, "L3_external_cohort_must_be_distinct_from_primary", None
        if str(er["purpose"]) != "confirmatory":
            return False, "L3_external_cohort_requires_confirmatory_run", None
        eff_cal = self._effective_calibration_status(str(er["calibration_status"]), rec)
        if eff_cal != "calibrated_L2" or str(er["evidence_tier"]) not in ("L2", "L3"):
            return False, "L3_external_cohort_requires_calibrated_L2_run", None
        rec_tsha = rec.get("table_sha256")
        if not isinstance(rec_tsha, str) or not rec_tsha.strip():
            return False, "L3_external_cohort_missing_table_sha256", None
        eplan_raw = parse_strict_json(str(er["plan_json"])) if er["plan_json"] else {}
        eplan = eplan_raw if isinstance(eplan_raw, dict) else {}
        if not self._is_bulk_de_calibrated_count_model(rec, ext_meta, eplan):
            return False, "L3_external_cohort_requires_calibrated_count_model", None
        ext_plan_id = str(er["plan_id"])
        ext_plan_sha = str(er["plan_sha256"])
        has_frozen_ev = any(
            isinstance((fpay := parse_strict_json(str(fev["payload_json"]))), dict)
            and fpay.get("plan_id") == ext_plan_id
            and fpay.get("plan_sha256") == ext_plan_sha
            for fev in frozen_events
        )
        if not has_frozen_ev:
            return False, "L3_external_cohort_requires_frozen_confirmatory_plan", None
        app_rows = conn.execute(
            "SELECT role, signer_id, public_key_sha256 FROM approvals "
            "WHERE plan_id = ? AND plan_sha256 = ?",
            (ext_plan_id, ext_plan_sha),
        ).fetchall()
        if not has_valid_dual_approval_pair(app_rows):
            return False, "L3_external_cohort_requires_dual_approved_plan", None
        ext_prov = self._extract_cohort_provenance(rec, ext_meta)
        prov_ok, prov_err = self._compare_cohort_provenance(prim_prov, ext_prov)
        if not prov_ok:
            return False, prov_err, None
        ext_sid = str(eplan["session_id"]) if eplan.get("session_id") else None
        ext_fps = self._plan_input_fingerprints(eplan, session_id=ext_sid)
        if prim_fps and ext_fps and (prim_fps & ext_fps):
            return False, "L3_external_cohort_must_use_independent_expression_input", None
        return True, None, rec_tsha

    def _external_l3_provenance_valid(
        self,
        *,
        session_id: str,
        aim_branch_id: str | None = None,
        primary_run_id: str,
        primary_table_id: str,
        external_table_id: str,
    ) -> tuple[bool, str | None, str | None, str | None]:
        """Require independent confirmatory calibrated_L2 cohort provenance for L3."""
        with self.ledger.transaction() as conn:
            ext_art = conn.execute(
                "SELECT measurement_class, source_lane, metadata_json "
                "FROM artifacts WHERE artifact_id = ? AND session_id = ?",
                (external_table_id, session_id),
            ).fetchone()
            if ext_art is None:
                return False, "L3_external_cohort_must_be_registered_artifact", None, None
            if str(ext_art["measurement_class"]) == "metadata_only":
                return False, "L3_external_cohort_cannot_be_metadata_only", None, None
            lineage_same = conn.execute(
                "SELECT 1 FROM artifact_lineage "
                "WHERE (parent_artifact_id = ? AND child_artifact_id = ?) "
                "OR (parent_artifact_id = ? AND child_artifact_id = ?)",
                (primary_table_id, external_table_id, external_table_id, primary_table_id),
            ).fetchone()
            if lineage_same is not None:
                return False, "L3_external_cohort_must_be_distinct_from_primary", None, None
            prim_art = conn.execute(
                "SELECT metadata_json FROM artifacts WHERE artifact_id = ? AND session_id = ?",
                (primary_table_id, session_id),
            ).fetchone()
            ext_meta_raw = (
                parse_strict_json(str(ext_art["metadata_json"])) if ext_art["metadata_json"] else {}
            )
            ext_meta = ext_meta_raw if isinstance(ext_meta_raw, dict) else {}
            prim_meta_raw = (
                parse_strict_json(str(prim_art["metadata_json"]))
                if prim_art is not None and prim_art["metadata_json"]
                else {}
            )
            prim_meta = prim_meta_raw if isinstance(prim_meta_raw, dict) else {}
            if ext_meta.get("run_id") == primary_run_id:
                return False, "L3_external_cohort_must_be_distinct_from_primary", None, None
            prim_row = conn.execute(
                "SELECT r.receipt_json, r.receipt_sha256, p.plan_json "
                "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "WHERE r.run_id = ? AND r.session_id = ?",
                (primary_run_id, session_id),
            ).fetchone()
            ext_runs = conn.execute(
                "SELECT r.run_id, r.plan_id, r.receipt_json, r.receipt_sha256, r.evidence_tier, "
                "p.plan_json, p.plan_sha256, p.purpose, p.calibration_status, "
                "p.branch_id AS run_branch_id, b.status AS run_branch_status "
                "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "JOIN branches b ON p.session_id = b.session_id AND p.branch_id = b.branch_id "
                "WHERE r.session_id = ? AND r.status = 'completed'",
                (session_id,),
            ).fetchall()
            visible_runs = (
                self.ledger.branch_visible_run_ids(session_id, aim_branch_id, conn=conn)
                if aim_branch_id is not None
                else None
            )
            frozen_events = conn.execute(
                "SELECT payload_json FROM events WHERE session_id = ? AND kind = 'plan_frozen'",
                (session_id,),
            ).fetchall()

            prim_plan = (
                parse_strict_json(str(prim_row["plan_json"]))
                if prim_row is not None and prim_row["plan_json"]
                else {}
            )
            prim_rec_raw = (
                parse_strict_json(str(prim_row["receipt_json"]))
                if prim_row is not None and prim_row["receipt_json"]
                else {}
            )
            prim_rec = prim_rec_raw if isinstance(prim_rec_raw, dict) else {}
            prim_fps = self._plan_input_fingerprints(prim_plan, session_id=session_id)
            prim_prov = self._extract_cohort_provenance(prim_rec, prim_meta)

            for er in ext_runs:
                if not er["receipt_json"] or not er["receipt_sha256"]:
                    continue
                rec = parse_strict_json(str(er["receipt_json"]))
                if not isinstance(rec, dict) or rec.get("table_id") != external_table_id:
                    continue
                if str(er["run_branch_status"]) != "active":
                    return False, "L3_external_cohort_from_retired_branch", None, None
                if visible_runs is not None and str(er["run_id"]) not in visible_runs:
                    return False, "L3_external_cohort_not_visible_on_aim_branch", None, None
                if aim_branch_id is not None and not self.ledger.is_artifact_visible_on_branch(
                    session_id, aim_branch_id, external_table_id, conn=conn
                ):
                    return False, "L3_external_cohort_not_visible_on_aim_branch", None, None
                ok_cand, err_cand, rec_tsha = self._validate_external_l3_candidate(
                    conn,
                    er=er,
                    rec=rec,
                    primary_run_id=primary_run_id,
                    frozen_events=frozen_events,
                    prim_prov=prim_prov,
                    prim_fps=prim_fps,
                    ext_meta=ext_meta,
                )
                return ok_cand, err_cand, rec_tsha, (str(er["run_id"]) if ok_cand else None)
        return False, "L3_external_cohort_requires_independent_completed_run", None, None

    @staticmethod
    def _critic_expression_store(path: Path, params: dict[str, Any]) -> ChunkedExpressionStore:
        inspection = inspect_expression_artifact(path, layer=params.get("layer"))
        return ChunkedExpressionStore(path, layer=inspection.selected_layer)

    def _bulk_review_direction(
        self,
        session_id: str,
        params: dict[str, Any],
        metadata: dict[str, Any],
        census: dict[str, Any],
    ) -> list[str]:
        """Resolve the actual coefficient and reference against original input bytes."""
        sources = metadata["bulk_sources_sha256"]
        roles = {"expression", "metadata"}
        if params.get("effective_lengths"):
            roles.add("effective_lengths")
        if set(sources) != roles:
            raise ValueError("Incomplete bulk source set")
        for role in roles - {"expression"}:
            _, _, digest = self.resolve_input_artifact(params[role], session_id=session_id)
            if digest != sources[role]:
                raise ValueError("Changed bulk source")
        path, _, _ = self.resolve_input_artifact(params["metadata"], session_id=session_id)
        frame = _bulk_metadata(path, params)
        samples = _bulk_metadata_keys(frame)
        frame = frame.iloc[_bulk_positions(samples, sorted(samples))].copy()
        frame.index = pd.Index(sorted(samples))
        target = params["target_term"]
        design = _review_bulk_basis(frame, params)
        census["df_resid"] = len(frame) - len(design.columns)
        units, column = extract_biological_units(frame, unit_column=params.get("unit_column"))
        if (
            bulk_design_digest(design, units, column, target) != metadata["bulk_design_sha256"]
            or sha256_file(path) != sources["metadata"]
        ):
            raise ValueError("Changed bulk design")
        cols = [
            c
            for c in design.columns
            if c == target or c.startswith((target + "[", "C(" + target + ")["))
        ]
        if len(cols) != 1:
            raise ValueError("Unresolved bulk target")
        levels = sorted(set(frame[target].astype(str)))
        if len(levels) != 2:
            return []
        levels.sort(
            key=lambda x: float(design.loc[frame[target].astype(str) == x, cols[0]].iloc[0])
        )
        # Binary differences require a baseline in the nuisance span. A full
        # block of indicators can supply it without a named intercept.
        nuisance = design.drop(columns=cols).to_numpy(dtype=float)
        augmented = np.column_stack((nuisance, np.ones(len(frame))))
        if np.linalg.matrix_rank(augmented) != nuisance.shape[1]:
            raise ValueError("Unsupported arm contrast without a reference baseline")
        if float(design[cols[0]].max()) - float(design[cols[0]].min()) != 1.0:
            raise ValueError("Unsupported binary target scale")
        if any(
            params.get(k) is not None and str(params[k]) != level
            for k, level in zip(("denominator", "numerator"), levels, strict=True)
        ):
            raise ValueError("Conflicting target direction")
        return [cols[0], *levels]

    def _review_aim(self, session_id: str, aim_id: str) -> dict[str, Any]:
        """Read the proposed claim, preserving the original question digest and design."""
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM aims WHERE session_id=? AND aim_id=?", (session_id, aim_id)
            ).fetchone()
            events = conn.execute(
                "SELECT payload_json FROM events WHERE session_id=? AND kind='aim_proposed'",
                (session_id,),
            ).fetchall()
        proposed = [
            ev
            for e in events
            if (ev := self._safe_dict_json(e["payload_json"])).get("aim_id") == aim_id
        ]
        if row is None or len(proposed) != 1:
            return {}
        event = proposed[0]
        definition = self._safe_dict_json(row["definition_json"])
        if (
            any(event.get(k) != row[k] for k in ("branch_id", "kind", "claim_type", "estimand"))
            or event.get("question_sha256") != sha256_bytes(row["question"].encode())
            or event.get("definition_sha256") != sha256_json(definition)
            or not row["question"].strip()
            or not row["estimand"].strip()
        ):
            return {}
        return {**event, "design_kind": definition.get("design_kind", "observational")}

    def _review_spec(
        self, session_id: str, plan: dict[str, Any], direction: list[str], census: dict[str, Any]
    ) -> None:
        params = plan["parameters"]
        fdr = params.get("fdr", 0.05)
        if isinstance(fdr, bool) or not isinstance(fdr, (float, int)) or not 0 < fdr < 1:
            raise ValueError("Invalid frozen FDR")
        census["fdr"] = float(fdr)
        aim = self._review_aim(session_id, plan["aim_id"])
        census["aim_sha256"] = sha256_json(aim)
        if not aim or not direction or aim["branch_id"] != plan["branch_id"]:
            return
        comparable = {
            k: v
            for k, v in params.items()
            if k not in ("expression", "metadata", "effective_lengths", "fdr")
            and not (plan["kernel_id"] == "bulk_de" and k in ("numerator", "denominator"))
        }
        if plan["kernel_id"] == "bulk_de":
            comparable.setdefault("rank_sensitivity", False)
            comparable.setdefault("use_pydeseq2", False)
        census["comparison_sha256"] = sha256_json(
            {
                "aim": {k: v for k, v in aim.items() if k not in ("aim_id", "branch_id")},
                "kernel": plan["kernel_id"],
                "regime": plan["design_regime"],
                "direction": direction,
                "parameters": comparable,
                "fdr": float(fdr),
                "lengths": bool(params.get("effective_lengths")),
            }
        )

    def _critic_de_family(
        self, session_id: str, plan: dict[str, Any], receipt: dict[str, Any], census: dict[str, Any]
    ) -> tuple[tuple[str, ...], frozenset[str]]:
        """Replay only the source axis and pre-fit zero filter, never the fit."""
        params = plan["parameters"]
        path, _, digest = self.resolve_input_artifact(params["expression"], session_id=session_id)
        if plan["kernel_id"] == "bulk_de":
            metadata = self._load_artifact_metadata(
                session_id=session_id, artifact_id=receipt["table_id"]
            )
            sources = metadata["bulk_sources_sha256"]
            census["sources_sha256"] = sha256_json(sources)
            if (
                sources["expression"] != digest
                or metadata["input_matrix_sha256"] != receipt["input_matrix_sha256"]
                or metadata["model"] != receipt["model"]
            ):
                raise ValueError("Changed DE expression")
            if path.suffix.lower() in {".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc"}:
                genes, _, values = _bulk_matrix(_bulk_frame(path))
                expressed = np.any(values != 0, axis=1)
            else:
                store = self._critic_expression_store(path, params)
                genes = list(store.var_names)
                expressed = np.zeros(len(genes), dtype=bool)
                for block in store.iter_csr_blocks():
                    expressed |= np.asarray(block.sum(axis=0)).ravel() > 0
            if receipt["model"] == "gaussian_ols":
                expressed[:] = True
            elif receipt["model"] != "negative_binomial_irls_lrt":
                raise ValueError("Unknown bulk family")
            keys = tuple(sorted(genes))
            direction = self._bulk_review_direction(session_id, params, metadata, census)
        else:
            store = self._critic_expression_store(path, params)
            genes = list(store.var_names)
            fingerprint = _canonical_csr_blocks_matrix_fingerprints(
                store.iter_csr_blocks(), store.obs_names, genes
            )[0]
            if (
                fingerprint != receipt["input_matrix_sha256"]
                or _canonical_metadata_sha256(store.obs_frame) != receipt["input_metadata_sha256"]
            ):
                raise ValueError("Changed pseudobulk source")
            census["sources_sha256"] = sha256_json(
                [digest, fingerprint, receipt["input_metadata_sha256"]]
            )
            cond = params["condition_column"]
            covariates = tuple(params.get("covariates") or ())
            known = _review_batches(list(store.obs_frame.columns))
            if params.get("cell_type_column") is not None:
                _check_review_labels(store.obs_frame[params["cell_type_column"]])
            elif params.get("target_cell_type") is not None:
                raise ValueError("Missing cell type column")
            counts, meta = aggregate_donor_pseudobulk(
                store,
                condition_column=cond,
                unit_column=params.get("unit_column"),
                cell_type_column=params.get("cell_type_column"),
                target_cell_type=params.get("target_cell_type"),
                covariates=(*covariates, *sorted(known.difference(covariates))),
                min_cells_per_donor=int(params.get("min_cells_per_donor", 5)),
            )
            _check_review_labels(meta[cond])
            keep = meta[cond].isin([params["numerator"], params["denominator"]]).to_numpy()
            expressed = np.any(counts[:, keep] != 0, axis=1)
            selected = meta.loc[keep].copy()
            selected["_arm"] = (selected[cond].astype(str) == params["numerator"]).astype(int)
            metadata = self._load_artifact_metadata(
                session_id=session_id, artifact_id=receipt["table_id"]
            )
            census["df_resid"] = _review_donor_basis(
                selected, covariates, metadata.get("pseudobulk_formula")
            )
            keys = tuple(genes)
            direction = [cond, params["denominator"], params["numerator"]]
        self._review_spec(session_id, plan, direction, census)
        if (_dir_tree_sha256(path) if path.is_dir() else sha256_file(path)) != digest:
            raise ValueError("Changed DE input during review")
        return keys, frozenset(k for k, ok in zip(genes, expressed, strict=True) if not ok)

    def _verify_critic_family(
        self, df: pd.DataFrame, *, session_id: str, run_id: str, census: dict[str, Any]
    ) -> None:
        with self.ledger.transaction() as conn:
            record = conn.execute(
                "SELECT p.kernel_id,p.plan_json,p.plan_sha256,r.receipt_json,r.receipt_sha256 "
                "FROM runs r JOIN plans p ON p.plan_id=r.plan_id AND p.session_id=r.session_id "
                "WHERE r.session_id=? AND r.run_id=? AND p.plan_sha256=r.plan_sha256",
                (session_id, run_id),
            ).fetchone()
        if record is None:
            raise ValueError("Missing critic run")
        kernel = record["kernel_id"]
        if kernel not in ("bulk_de", "scrna_pseudobulk_dreamlet"):
            return
        plan = self._safe_dict_json(record["plan_json"])
        receipt = self._safe_dict_json(record["receipt_json"])
        if (
            sha256_json(plan) != record["plan_sha256"]
            or sha256_json(receipt) != record["receipt_sha256"]
            or plan.get("kernel_id") != kernel
            or receipt.get("kernel_id") != kernel
        ):
            raise ValueError("Inconsistent DE bindings")
        census.update(
            run_id=run_id,
            plan_sha256=record["plan_sha256"],
            receipt_sha256=record["receipt_sha256"],
            table_sha256=receipt["table_sha256"],
        )
        keys, excluded = self._critic_de_family(session_id, plan, receipt, census)
        census.update(method="BH", expected=len(keys), family_size=len(keys) - len(excluded))
        validate_dataframe_integrity(df, method="BH", expected_features=keys, prefiltered=excluded)
        census["adjustment_verified"] = True

    def _load_critic_table_rows(
        self,
        path: Path,
        *,
        claim_type: ClaimType,
        session_id: str | None = None,
        run_id: str | None = None,
        census: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        df = read_tabular_file(path)
        rows = df.astype(object).where(df.notna(), None).to_dict(orient="records")
        counts = census if census is not None else {}
        estimated = [r for r in rows if r.get("status", "estimated") == "estimated"]
        failed = sum(r.get("status") == "failed" for r in rows)
        filtered = sum(r.get("status") == "filtered" for r in rows)
        unknown = len(rows) - len(estimated) - failed - filtered
        counts.update(
            rows=len(rows),
            estimated=len(estimated),
            failed=failed,
            filtered=filtered,
            unknown=unknown,
            adjustment_verified=False,
        )
        if claim_type == "null_finding":
            counts["null_supported"] = False
        try:
            if session_id is not None and run_id is not None:
                self._verify_critic_family(df, session_id=session_id, run_id=run_id, census=counts)
                if counts.get("table_sha256") and sha256_file(path) != counts["table_sha256"]:
                    raise ValueError("Changed table during review")
            validate_dataframe_integrity(df)
            if claim_type == "null_finding":
                counts["null_supported"] = bool(
                    counts["adjustment_verified"]
                    and not (failed or unknown)
                    and len(estimated) == counts["family_size"]
                    and null_family_supported(
                        estimated, fdr=counts["fdr"], df_resid=counts.get("df_resid")
                    )
                )
        except (ValueError, KeyError, TypeError, OSError):
            counts["integrity_hold"] = True
            counts["adjustment_verified"] = False
            return rows, True
        invalid = self._has_non_finite_stats(estimated, require_se=claim_type == "null_finding")
        return rows, bool(
            unknown or failed or invalid or not estimated or counts.get("null_supported") is False
        )

    def _evaluate_l3_corroboration(
        self,
        *,
        session_id: str,
        aim_branch_id: str,
        run_id: str,
        claim_type: ClaimType,
        prim_path: Path | None,
        eff_tid: str | None,
        external_table_id: str | None,
        primary_rows: list[dict[str, Any]],
        primary_nonfinite: bool,
        fp_input: ForkingPathsInput,
        holds: list[str],
        census: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, ForkingPathsAudit | None]:
        if not external_table_id or not primary_rows or prim_path is None or eff_tid is None:
            holds.append("L3_requires_external_cohort_table")
            return None, None
        prov_ok, prov_reason, ext_rec_sha, ext_run_id = self._external_l3_provenance_valid(
            session_id=session_id,
            aim_branch_id=aim_branch_id,
            primary_run_id=run_id,
            primary_table_id=eff_tid,
            external_table_id=external_table_id,
        )
        external_fp_audit: ForkingPathsAudit | None = None
        if ext_run_id is not None:
            external_fp_audit = audit_run_forking_paths(fp_input, target_run_id=ext_run_id)
            holds.extend(
                evaluate_forking_paths_holds(
                    primary_audit=None,
                    external_audit=external_fp_audit,
                    requested_tier="L3",
                )
            )
        if not prov_ok and prov_reason is not None:
            holds.append(prov_reason)
            return None, external_fp_audit
        ext_path = self.resolve_table(external_table_id, session_id=session_id)
        if not ext_rec_sha or sha256_file(ext_path) != ext_rec_sha:
            raise PermissionError("External table digest disagrees with run receipt table_sha256")
        census["external"] = {}
        ext_all, ext_nonfinite = self._load_critic_table_rows(
            ext_path,
            claim_type=claim_type,
            session_id=session_id,
            run_id=ext_run_id,
            census=census["external"],
        )
        ext_rows = [r for r in ext_all if r.get("status", "estimated") == "estimated"]
        if primary_nonfinite or ext_nonfinite:
            holds.append("L3_corroboration_failed:non_finite_or_invalid_stats")
            return None, external_fp_audit
        if self._is_external_clone(
            external_table_id=external_table_id,
            eff_tid=eff_tid,
            ext_path=ext_path,
            prim_path=prim_path,
            primary_rows=primary_rows,
            ext_rows=ext_rows,
        ):
            holds.append("L3_external_cohort_must_be_distinct_from_primary")
            return None, external_fp_audit
        if self._requires_similarity_review(primary_rows, ext_rows):
            holds.append("L3_similarity_requires_independent_review")
            return None, external_fp_audit
        corrob = self._corroborate_reviewed(primary_rows, ext_rows, claim_type, census)
        if not corrob["corroborated"]:
            holds.append(f"L3_corroboration_failed:{corrob.get('reason', 'discordant')}")
        return corrob, external_fp_audit

    @staticmethod
    def _corroborate_reviewed(
        primary_rows: list[dict[str, Any]],
        ext_rows: list[dict[str, Any]],
        claim_type: ClaimType,
        census: dict[str, Any],
    ) -> dict[str, Any]:
        """Only compare reviewed fits with the same frozen question and actual contrast."""
        primary, external = census["primary"], census["external"]
        if (
            not primary.get("comparison_sha256")
            or primary["comparison_sha256"] != external.get("comparison_sha256")
            or not primary.get("adjustment_verified")
            or not external.get("adjustment_verified")
            or primary.get("fdr") is None
            or primary.get("fdr") != external.get("fdr")
        ):
            return {"corroborated": False, "reason": "unresolved_or_incompatible_approved_contrast"}
        return corroborate_external_cohort(
            fdr=primary["fdr"],
            primary_rows=primary_rows,
            external_rows=ext_rows,
            claim_type=claim_type,
        )

    def _current_seal_aims(self, conn: Any, session_id: str, reviews: set[str]) -> list[str]:
        """Match only the latest transition of an aim still sealed by an affected review."""
        sealed = {
            r["aim_id"]
            for r in conn.execute(
                "SELECT aim_id FROM aims WHERE session_id=? AND epistemic_state='E6' "
                "AND disposition='sealed'",
                (session_id,),
            )
        }
        affected = []
        for row in conn.execute(
            "SELECT payload_json FROM events WHERE session_id=? "
            "AND kind='epistemic_transition' ORDER BY seq DESC",
            (session_id,),
        ):
            if not sealed:
                break
            event = self._safe_dict_json(row["payload_json"])
            aim = event.get("aim_id")
            if aim in sealed:
                sealed.remove(aim)
                if event.get("to_state") == "E6" and event.get("review_id") in reviews:
                    affected.append(str(aim))
        return affected

    def _invalidate_superseded_reviews(
        self, conn: Any, session_id: str, report: dict[str, Any]
    ) -> None:
        """Invalidate exact repeat refusals and any PASS relying on a broken DE binding."""
        scope = report["review_scope"]
        broken = {
            c["run_id"]
            for c in report["table_census"].values()
            if c.get("integrity_hold") and c.get("run_id")
        }
        seeds: list[tuple[str, str, Literal["compute", "claim"]]] = []
        for previous in conn.execute(
            "SELECT review_id,run_id,report_json FROM critic_reviews "
            "WHERE session_id=? AND verdict='PASS' AND stale=0",
            (session_id,),
        ):
            prior = self._safe_dict_json(previous["report_json"])
            affected = {previous["run_id"]} | {
                c.get("run_id") for c in prior.get("table_census", {}).values()
            }
            if affected & broken or prior.get("review_scope") == scope:
                seeds.append(("critic_review", previous["review_id"], "claim"))
        if seeds:
            reviews = {ident for _, ident, _ in seeds}
            for aim in self._current_seal_aims(conn, session_id, reviews):
                seeds.append(("aim", aim, "claim"))
            propagate_invalidation(
                self.ledger,
                session_id=session_id,
                seeds=seeds,
                reason="DE review contradicted by " + report["review_id"],
                conn=conn,
            )

    def run_critic_review(
        self,
        *,
        session_id: str,
        aim_id: str,
        run_id: str,
        claim_type: ClaimType,
        requested_tier: Literal["L1", "L2", "L3"],
        design_kind: str = "observational",
        table_id: str | None = None,
        external_table_id: str | None = None,
        lodo_table_id: str | None = None,
        lodo_fits: dict[str, list[dict[str, Any]]] | None = None,
        empty_droplet_counts: dict[str, int] | None = None,
        library_depths: list[float] | None = None,
        group_labels: list[str] | None = None,
        donor_proportions: dict[str, dict[str, list[float]]] | None = None,
        null_table_id: str | None = None,
    ) -> dict[str, Any]:
        """Evaluate DB-backed run custody, falsification probes, and external L3 corroboration."""
        cal_status, plan_purpose, prim_path, eff_tid, aim_branch_id = self._load_run_for_critic(
            session_id=session_id,
            aim_id=aim_id,
            run_id=run_id,
            table_id=table_id,
        )
        fp_input = self._load_forking_paths_input(session_id)
        primary_fp_audit = audit_run_forking_paths(fp_input, target_run_id=run_id)
        holds = validate_claim_scope(
            claim_type=claim_type,
            design_kind=design_kind,
            calibration_status=cal_status,
            requested_tier=requested_tier,
            forking_paths_audit=primary_fp_audit,
        )
        aim = self._review_aim(session_id, aim_id)
        if claim_type == "perturbation_causal":
            # Legacy DE has no verified intervention-assignment evidence.
            holds.append("critic_requires_verified_perturbation_assignment")
        if aim.get("claim_type") != claim_type or aim.get("design_kind") != design_kind:
            holds.append("critic_claim_or_design_disagrees_with_original_aim")
        if requested_tier in ("L2", "L3") and plan_purpose != "confirmatory":
            holds.append("confirmatory_plan_required_for_L2_L3")
        primary_rows: list[dict[str, Any]] = []
        primary_nonfinite = False
        census: dict[str, Any] = {}
        if prim_path is not None:
            census["primary"] = {}
            primary_all, primary_nonfinite = self._load_critic_table_rows(
                prim_path,
                claim_type=claim_type,
                session_id=session_id,
                run_id=run_id,
                census=census["primary"],
            )
            primary_rows = [r for r in primary_all if r.get("status", "estimated") == "estimated"]
        if requested_tier in ("L2", "L3") and (prim_path is None or not primary_rows):
            holds.append("L2_L3_requires_non_empty_estimated_primary_table")
        if primary_nonfinite and (
            requested_tier in ("L2", "L3")
            or census["primary"].get("integrity_hold")
            or census["primary"].get("null_supported") is False
        ):
            holds.append("primary_table_contains_non_finite_or_invalid_stats")

        probes, probe_holds = self._collect_critic_probes(
            session_id=session_id,
            aim_branch_id=aim_branch_id,
            primary_rows=primary_rows,
            lodo_table_id=lodo_table_id,
            lodo_fits=lodo_fits,
            empty_droplet_counts=empty_droplet_counts,
            library_depths=library_depths,
            group_labels=group_labels,
            donor_proportions=donor_proportions,
            null_table_id=null_table_id,
        )
        holds.extend(probe_holds)

        corrob: dict[str, Any] | None = None
        external_fp_audit: ForkingPathsAudit | None = None
        if requested_tier == "L3":
            corrob, external_fp_audit = self._evaluate_l3_corroboration(
                session_id=session_id,
                aim_branch_id=aim_branch_id,
                run_id=run_id,
                claim_type=claim_type,
                prim_path=prim_path,
                eff_tid=eff_tid,
                external_table_id=external_table_id,
                primary_rows=primary_rows,
                primary_nonfinite=primary_nonfinite,
                fp_input=fp_input,
                holds=holds,
                census=census,
            )

        verdict = "VETO" if holds else "PASS"
        tier_granted = "none" if holds else requested_tier
        review_id = f"rev-{uuid.uuid4().hex[:14]}"
        report: dict[str, Any] = {
            "review_id": review_id,
            "verdict": verdict,
            "claim_tier": tier_granted,
            "holds": sorted(set(holds)),
            "probes": probes,
            "corroboration": corrob,
            "table_census": census,
            "reviewed_aim_sha256": sha256_json(aim),
            "review_scope": {
                "version": 1,
                "aim_id": aim_id,
                "run_id": run_id,
                "table_id": eff_tid,
                "requested_tier": requested_tier,
                "claim_type": claim_type,
                "design_kind": design_kind,
                "external_table_id": external_table_id if requested_tier == "L3" else None,
            },
            "forking_paths_audit": primary_fp_audit.to_report_dict(),
            "clinical_release_allowed": False,
        }
        if external_fp_audit is not None:
            report["external_forking_paths_audit"] = external_fp_audit.to_report_dict()
        report_sha = sha256_json(report)
        with self.ledger.transaction() as conn:
            # Aim propagation stales its prior reviews. Append the new refusal
            # afterwards, in this same transaction, so it remains current.
            if verdict == "VETO" and primary_fp_audit.target_kernel_id in (
                "bulk_de",
                "scrna_pseudobulk_dreamlet",
            ):
                self._invalidate_superseded_reviews(conn, session_id, report)
            conn.execute(
                "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                "claim_tier, stale, report_json, report_sha256, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    review_id,
                    session_id,
                    aim_id,
                    run_id,
                    verdict,
                    tier_granted,
                    canonical_json_str(report),
                    report_sha,
                    utc_now_iso(),
                ),
            )
            self.ledger.append_event(
                conn,
                session_id=session_id,
                kind="critic_reviewed",
                payload={
                    "review_id": review_id,
                    "aim_id": aim_id,
                    "run_id": run_id,
                    "verdict": verdict,
                    "claim_tier": tier_granted,
                    "report_sha256": report_sha,
                },
            )
            add_dependency_edge(
                conn,
                session_id=session_id,
                source_kind="aim",
                source_id=aim_id,
                target_kind="critic_review",
                target_id=review_id,
                edge_use="claim",
            )
            add_dependency_edge(
                conn,
                session_id=session_id,
                source_kind="run",
                source_id=run_id,
                target_kind="critic_review",
                target_id=review_id,
                edge_use="claim",
            )
            for tid in dict.fromkeys(
                t for t in (eff_tid, external_table_id, lodo_table_id, null_table_id) if t
            ):
                art_exists = conn.execute(
                    "SELECT 1 FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                    (session_id, tid),
                ).fetchone()
                if art_exists is not None:
                    add_dependency_edge(
                        conn,
                        session_id=session_id,
                        source_kind="artifact",
                        source_id=tid,
                        target_kind="critic_review",
                        target_id=review_id,
                        edge_use="claim",
                    )
        return report

    @staticmethod
    def _safe_dict_json(raw: Any) -> dict[str, Any]:
        if not raw:
            return {}
        parsed = parse_strict_json(str(raw))
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _str_tuple_field(mapping: dict[str, Any], key: str) -> tuple[str, ...]:
        raw = mapping.get(key)
        if not isinstance(raw, list):
            return ()
        return tuple(str(x) for x in raw if str(x))

    def _safe_plan_input_file_shas(
        self, plan_obj: dict[str, Any], *, session_id: str
    ) -> tuple[str, ...]:
        params = plan_obj.get("parameters")
        if not isinstance(params, dict):
            return ()
        out: list[str] = []
        for key in ("expression", "h5ad", "spatial_h5ad", "adata", "counts", "input", "metadata"):
            val = params.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            try:
                p = self.resolve_ws_path(val, allow_managed_inputs=True, session_id=session_id)
                if p.is_file():
                    out.append(sha256_file(p))
                elif p.is_dir():
                    out.append(_dir_tree_sha256(p))
            except Exception:
                continue
        return tuple(dict.fromkeys(out))

    @staticmethod
    def _verify_audit_events(ev_rows: Sequence[Any]) -> None:
        hashes: dict[str, str] = {}
        ends: set[str] = set()
        freezes: set[str] = set()
        previous = 0
        for ev in ev_rows:
            seq = int(ev["seq"])
            if seq <= previous:
                raise ValueError("Ambiguous audit sequence")
            previous = seq
            kind = ev["kind"]
            if kind not in (
                "plan_frozen",
                "run_completed",
                "run_failed",
                "run_abstained",
                "run_cancelled",
            ):
                continue
            payload = WorkspaceKernelService._safe_dict_json(ev["payload_json"])
            pid = payload.get("plan_id")
            digest = payload.get("plan_sha256")
            if (
                not isinstance(pid, str)
                or not pid.strip()
                or not isinstance(digest, str)
                or not digest
            ):
                raise ValueError("Missing audit plan binding")
            if hashes.setdefault(pid, digest) != digest:
                raise ValueError("Conflicting plan hashes")
            if kind == "plan_frozen":
                if pid in freezes:
                    raise ValueError("Duplicate plan freeze")
                freezes.add(pid)
            else:
                rid = payload.get("run_id")
                if not isinstance(rid, str) or not rid.strip() or rid in ends:
                    raise ValueError("Missing or duplicate terminal run identity")
                ends.add(rid)

    def _peer_inputs_bound(
        self,
        session_id: str,
        plan: dict[str, Any],
        freeze: int | None,
        registrations: dict[str, tuple[int, str]],
    ) -> bool:
        """Only independently registered, intact inputs predating commitment qualify."""
        if freeze is None or plan.get("kernel_id") not in ("bulk_de", "scrna_pseudobulk_dreamlet"):
            return False
        params = plan.get("parameters")
        if not isinstance(params, dict):
            return False
        roles = ["expression"]
        if plan["kernel_id"] == "bulk_de":
            roles.append("metadata")
            if params.get("effective_lengths"):
                roles.append("effective_lengths")
        for role in roles:
            ref = params.get(role)
            if not isinstance(ref, str):
                return False
            try:
                _, aid, digest = self.resolve_input_artifact(ref, session_id=session_id)
            except (OSError, ValueError, KeyError):
                return False
            if not aid or aid not in registrations:
                return False
            seq, original = registrations[aid]
            if seq >= freeze or original != digest:
                return False
        return True

    @staticmethod
    def _collect_event_maps(
        ev_rows: Sequence[Any],
    ) -> tuple[
        dict[str, tuple[str | None, int | None]],
        dict[str, int],
        dict[str, int],
        dict[str, int],
        list[EpistemicTransitionSummary],
    ]:
        WorkspaceKernelService._verify_audit_events(ev_rows)
        branch_forks: dict[str, tuple[str | None, int | None]] = {}
        branch_retired: dict[str, int] = {}
        plan_frozen_seqs: dict[str, int] = {}
        run_seqs: dict[str, int] = {}
        transitions: list[EpistemicTransitionSummary] = []
        for ev in ev_rows:
            seq = int(ev["seq"])
            kind = str(ev["kind"])
            pay = WorkspaceKernelService._safe_dict_json(ev["payload_json"])
            if kind == "branch_created":
                bid = str(pay.get("branch_id") or "")
                fork_rid = pay.get("fork_from_run_id") or pay.get("from_run_id")
                if bid:
                    branch_forks[bid] = (str(fork_rid) if fork_rid else None, seq)
            elif kind == "branch_retired":
                bid = str(pay.get("branch_id") or "")
                if bid:
                    branch_retired[bid] = seq
            elif kind == "plan_frozen":
                pid = str(pay.get("plan_id") or "")
                if pid:
                    plan_frozen_seqs[pid] = seq
            elif kind in ("run_completed", "run_failed", "run_abstained", "run_cancelled"):
                rid = str(pay.get("run_id") or "")
                if rid:
                    run_seqs[rid] = seq
            elif kind == "epistemic_transition":
                aim_id = str(pay.get("aim_id") or "")
                if aim_id:
                    transitions.append(
                        EpistemicTransitionSummary(
                            aim_id=aim_id,
                            from_state=str(pay.get("from_state") or ""),
                            to_state=str(pay.get("to_state") or ""),
                            plan_id=str(pay["plan_id"]) if pay.get("plan_id") else None,
                            run_id=str(pay["run_id"]) if pay.get("run_id") else None,
                            event_seq=seq,
                        )
                    )
        return branch_forks, branch_retired, plan_frozen_seqs, run_seqs, transitions

    @staticmethod
    def _first_output_registration(
        receipt: dict[str, Any],
        outputs: Sequence[str],
        registrations: dict[str, tuple[int, str]],
        terminal: int,
    ) -> int:
        for aid in outputs:
            if aid not in registrations or not 0 < registrations[aid][0] < terminal:
                raise ValueError("Missing or late output registration")
        for key, value in receipt.items():
            if key.endswith("_id") and isinstance(value, str) and value in outputs:
                expected = receipt.get(key.removesuffix("_id") + "_sha256")
                if expected is not None and registrations[value][1] != expected:
                    raise ValueError("Unbound output registration")
        return min(registrations[aid][0] for aid in outputs)

    def _build_audit_run_record(
        self,
        row: Any,
        *,
        session_id: str,
        run_seqs: dict[str, int],
        registrations: dict[str, tuple[int, str]],
        edge_inputs: dict[str, list[str]],
        edge_outputs: dict[str, list[str]],
    ) -> RunAuditRecord:
        rid = str(row["run_id"])
        rec = self._safe_dict_json(row["receipt_json"])
        plan_obj = self._safe_dict_json(row["plan_json"])
        in_aids = list(edge_inputs.get(rid, ()))
        for aid in self._str_tuple_field(rec, "input_artifact_ids"):
            if aid not in in_aids:
                in_aids.append(aid)
        out_aids = list(edge_outputs.get(rid, ()))
        for k in (
            "table_id",
            "lodo_table_id",
            "summary_table_id",
            "rank_sensitivity_table_id",
            "transformed_dataset_id",
            "transform_summary_table_id",
            "pseudobulk_counts_id",
            "pseudobulk_metadata_id",
            "cell_counts_table_id",
            "fold_1_table_id",
            "fold_2_table_id",
        ):
            val = rec.get(k)
            if isinstance(val, str) and val and val not in out_aids:
                out_aids.append(val)
        harvested = rec.get("harvested_outputs")
        if isinstance(harvested, list):
            for item in harvested:
                if isinstance(item, dict) and item.get("artifact_id"):
                    haid = str(item["artifact_id"])
                    if haid not in out_aids:
                        out_aids.append(haid)
        file_shas = self._safe_plan_input_file_shas(plan_obj, session_id=session_id)
        aim_val = rec.get("aim_id") or row["aim_id"]
        # A registered result may be visible before completion. On incomplete
        # attempts an observed artifact cannot rule out an even earlier disclosure.
        first_access = None
        if row["status"] == "completed" and rid in run_seqs and out_aids:
            registered = self._first_output_registration(
                rec, out_aids, registrations, run_seqs[rid]
            )
            # A partial fold registration is neither an outcome view nor the
            # completed publication used by the disjoint-fold exception.
            if row["kernel_id"] != "scrna_nb_countsplit":
                first_access = registered
        return RunAuditRecord(
            run_id=rid,
            plan_id=str(row["plan_id"]),
            branch_id=str(row["branch_id"]),
            aim_id=str(aim_val) if aim_val else None,
            kernel_id=str(row["kernel_id"]),
            execution_lane=row["execution_lane"],
            purpose=row["purpose"],
            status=row["status"],
            evidence_tier=row["evidence_tier"],
            event_seq=run_seqs.get(rid),
            first_access_seq=first_access,
            created_at=str(row["created_at"]),
            input_artifact_ids=tuple(in_aids),
            output_artifact_ids=tuple(out_aids),
            input_file_sha256s=file_shas,
            input_matrix_sha256=(
                str(rec["input_matrix_sha256"]) if rec.get("input_matrix_sha256") else None
            ),
            input_matrix_values_sha256=(
                str(rec["input_matrix_values_sha256"])
                if rec.get("input_matrix_values_sha256")
                else None
            ),
            input_matrix_centered_sha256=(
                str(rec["input_matrix_centered_sha256"])
                if rec.get("input_matrix_centered_sha256")
                else None
            ),
            input_matrix_feature_sketch=self._str_tuple_field(rec, "input_matrix_feature_sketch"),
            input_matrix_sample_sketch=self._str_tuple_field(rec, "input_matrix_sample_sketch"),
            biological_unit_hashes=self._str_tuple_field(rec, "biological_unit_hashes"),
            fold_1_artifact_id=(
                str(rec["fold_1_table_id"]) if rec.get("fold_1_table_id") else None
            ),
            fold_2_artifact_id=(
                str(rec["fold_2_table_id"]) if rec.get("fold_2_table_id") else None
            ),
            fold_1_sha256=(
                str(rec["fold_1_table_sha256"]) if rec.get("fold_1_table_sha256") else None
            ),
            fold_2_sha256=(
                str(rec["fold_2_table_sha256"]) if rec.get("fold_2_table_sha256") else None
            ),
        )

    def _load_forking_paths_input(self, session_id: str) -> ForkingPathsInput:
        self.validate_identifier(session_id, label="session_id")
        with self.ledger.transaction() as conn:
            ev_rows = conn.execute(
                "SELECT seq, kind, payload_json FROM events WHERE session_id = ? "
                "AND kind IN ('branch_created', 'branch_retired', 'plan_frozen', "
                "'run_started', 'run_completed', 'run_failed', 'run_abstained', "
                "'run_cancelled', 'epistemic_transition','artifact_registered') ORDER BY seq ASC",
                (session_id,),
            ).fetchall()
            branch_rows = conn.execute(
                "SELECT branch_id, parent_branch_id, status FROM branches "
                "WHERE session_id = ? ORDER BY created_at ASC, branch_id ASC",
                (session_id,),
            ).fetchall()
            plan_rows = conn.execute(
                "SELECT plan_id, branch_id, aim_id, purpose, execution_lane, kernel_id, "
                "plan_json,plan_sha256,calibration_status FROM plans "
                "WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
            art_rows = conn.execute(
                "SELECT artifact_id, sha256, source_lane, measurement_class, "
                "count_1_verified, metadata_json FROM artifacts WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            lin_rows = conn.execute(
                "SELECT l.child_artifact_id, l.parent_artifact_id, l.relation "
                "FROM artifact_lineage l JOIN artifacts a ON l.child_artifact_id = a.artifact_id "
                "WHERE a.session_id = ?",
                (session_id,),
            ).fetchall()
            dep_rows = conn.execute(
                "SELECT source_kind, source_id, target_kind, target_id FROM dependency_edges "
                "WHERE session_id = ? AND edge_use = 'compute'",
                (session_id,),
            ).fetchall()
            run_rows = conn.execute(
                "SELECT r.run_id, r.plan_id, r.status, r.evidence_tier, r.receipt_json, "
                "r.created_at,r.receipt_sha256,r.plan_sha256,p.branch_id, "
                "p.aim_id,p.purpose,p.execution_lane, "
                "p.kernel_id, p.plan_json "
                "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "WHERE r.session_id = ? ORDER BY r.created_at ASC, r.rowid ASC",
                (session_id,),
            ).fetchall()

        branch_forks, branch_retired, plan_frozen_seqs, run_seqs, transitions = (
            self._collect_event_maps(ev_rows)
        )
        events = {int(e["seq"]): self._safe_dict_json(e["payload_json"]) for e in ev_rows}
        registrations = {
            str(events[e["seq"]]["artifact_id"]): (int(e["seq"]), str(events[e["seq"]]["sha256"]))
            for e in ev_rows
            if e["kind"] == "artifact_registered"
        }
        if len(registrations) != sum(e["kind"] == "artifact_registered" for e in ev_rows) or any(
            registrations.get(a["artifact_id"], (None, None))[1] != a["sha256"] for a in art_rows
        ):
            raise ValueError("Ambiguous artifact registration")
        for pr in plan_rows:
            freeze = plan_frozen_seqs.get(pr["plan_id"])
            if freeze is not None and (
                events[freeze]["plan_sha256"] != pr["plan_sha256"]
                or sha256_json(self._safe_dict_json(pr["plan_json"])) != pr["plan_sha256"]
            ):
                raise ValueError("Unbound freeze event")
        for rr in run_rows:
            terminal = run_seqs.get(rr["run_id"])
            if terminal is not None and any(
                events[terminal].get(k) != rr[k]
                for k in ("plan_id", "plan_sha256", "receipt_sha256")
            ):
                raise ValueError("Unbound terminal event")
        branches = tuple(
            BranchSummary(
                branch_id=str(br["branch_id"]),
                parent_branch_id=(
                    str(br["parent_branch_id"]) if br["parent_branch_id"] is not None else None
                ),
                status=br["status"],
                fork_from_run_id=branch_forks.get(str(br["branch_id"]), (None, None))[0],
                created_seq=branch_forks.get(str(br["branch_id"]), (None, None))[1],
                retired_seq=branch_retired.get(str(br["branch_id"])),
            )
            for br in branch_rows
        )
        plans = tuple(
            PlanSummary(
                plan_id=str(pr["plan_id"]),
                branch_id=str(pr["branch_id"]),
                aim_id=str(pr["aim_id"]) if pr["aim_id"] is not None else None,
                purpose=pr["purpose"],
                execution_lane=pr["execution_lane"],
                kernel_id=str(pr["kernel_id"]),
                calibration_status=pr["calibration_status"],
                frozen_event_seq=plan_frozen_seqs.get(str(pr["plan_id"])),
                inputs_precommitted=self._peer_inputs_bound(
                    session_id,
                    self._safe_dict_json(pr["plan_json"]),
                    plan_frozen_seqs.get(pr["plan_id"]),
                    registrations,
                )
                if pr["purpose"] == "confirmatory"
                else False,
            )
            for pr in plan_rows
        )
        artifacts: list[ArtifactNode] = []
        for ar in art_rows:
            meta = self._safe_dict_json(ar["metadata_json"])
            fold_raw = meta.get("fold") if meta.get("fold") in (1, 2) else meta.get("fold_index")
            fold_idx: Literal[1, 2] | None = (
                int(fold_raw)  # type: ignore[assignment]
                if fold_raw in (1, 2) and not isinstance(fold_raw, bool)
                else None
            )
            op = meta.get("operation") or meta.get("transform_operation")
            artifacts.append(
                ArtifactNode(
                    artifact_id=str(ar["artifact_id"]),
                    sha256=str(ar["sha256"]),
                    source_lane=ar["source_lane"],
                    measurement_class=str(ar["measurement_class"]),
                    count_1_verified=bool(int(ar["count_1_verified"])),
                    fold_index=fold_idx,
                    input_matrix_sha256=(
                        str(meta["input_matrix_sha256"])
                        if meta.get("input_matrix_sha256")
                        else None
                    ),
                    input_matrix_values_sha256=(
                        str(meta["input_matrix_values_sha256"])
                        if meta.get("input_matrix_values_sha256")
                        else None
                    ),
                    input_matrix_centered_sha256=(
                        str(meta["input_matrix_centered_sha256"])
                        if meta.get("input_matrix_centered_sha256")
                        else None
                    ),
                    input_matrix_feature_sketch=self._str_tuple_field(
                        meta, "input_matrix_feature_sketch"
                    ),
                    input_matrix_sample_sketch=self._str_tuple_field(
                        meta, "input_matrix_sample_sketch"
                    ),
                    biological_unit_hashes=self._str_tuple_field(meta, "biological_unit_hashes"),
                    transform_operation=str(op) if op else None,
                )
            )
        lineage = tuple(
            LineageEdge(
                child_artifact_id=str(lr["child_artifact_id"]),
                parent_artifact_id=str(lr["parent_artifact_id"]),
                relation=str(lr["relation"]),
            )
            for lr in lin_rows
        )
        edge_inputs: dict[str, list[str]] = {}
        edge_outputs: dict[str, list[str]] = {}
        for dr in dep_rows:
            if str(dr["source_kind"]) == "artifact" and str(dr["target_kind"]) == "run":
                edge_inputs.setdefault(str(dr["target_id"]), []).append(str(dr["source_id"]))
            elif str(dr["source_kind"]) == "run" and str(dr["target_kind"]) == "artifact":
                edge_outputs.setdefault(str(dr["source_id"]), []).append(str(dr["target_id"]))
        runs = tuple(
            self._build_audit_run_record(
                r,
                session_id=session_id,
                run_seqs=run_seqs,
                registrations=registrations,
                edge_inputs=edge_inputs,
                edge_outputs=edge_outputs,
            )
            for r in run_rows
        )
        return ForkingPathsInput(
            session_id=session_id,
            branches=branches,
            plans=plans,
            runs=runs,
            artifacts=tuple(artifacts),
            artifact_lineage=lineage,
            transitions=tuple(transitions),
        )

    def audit_forking_paths(
        self,
        session_id: str,
        *,
        target_run_id: str | None = None,
        target_aim_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a read-only G5 forking-paths audit for a run, aim, or session."""
        fp_input = self._load_forking_paths_input(session_id)
        if target_run_id is not None:
            return audit_run_forking_paths(fp_input, target_run_id=target_run_id).to_report_dict()
        if target_aim_id is not None:
            matching = [
                r for r in fp_input.runs if r.aim_id == target_aim_id and r.status == "completed"
            ]
            conf_matching = [r for r in matching if r.purpose == "confirmatory"]
            chosen = (conf_matching or matching)[-1] if (conf_matching or matching) else None
            if chosen is not None:
                return audit_run_forking_paths(
                    fp_input, target_run_id=chosen.run_id
                ).to_report_dict()
        return summarize_session_forking_paths(fp_input).to_report_dict()

    def compare_branches(
        self,
        *,
        session_id: str,
        run_ids: Sequence[str] | None = None,
        compare_branch_ids: Sequence[str] | None = None,
        top_k: int | None = None,
    ) -> dict[str, Any]:
        """Run G6 deterministic cross-branch comparison and register a derived export table."""
        self.validate_identifier(session_id, label="session_id")
        with self.ledger.transaction() as conn:
            run_rows = conn.execute(
                "SELECT r.run_id, r.status, r.evidence_tier, r.receipt_json, r.created_at, "
                "p.branch_id, p.kernel_id, p.purpose, p.calibration_status, "
                "b.status AS branch_status "
                "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "JOIN branches b ON p.session_id = b.session_id AND p.branch_id = b.branch_id "
                "WHERE r.session_id = ? ORDER BY r.created_at ASC, r.rowid ASC",
                (session_id,),
            ).fetchall()
            ev_rows = conn.execute(
                "SELECT seq, kind, payload_json FROM events WHERE session_id = ? "
                "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled', "
                "'run_started') ORDER BY seq ASC",
                (session_id,),
            ).fetchall()
            rev_rows = conn.execute(
                "SELECT run_id, verdict, report_json FROM critic_reviews "
                "WHERE session_id = ? AND stale = 0 ORDER BY created_at ASC, rowid ASC",
                (session_id,),
            ).fetchall()

        _, _, _, run_seqs, _ = self._collect_event_maps(ev_rows)
        review_by_run: dict[str, tuple[str, dict[str, Any]]] = {}
        for rv in rev_rows:
            rv_rid = rv["run_id"]
            if rv_rid:
                review_by_run[str(rv_rid)] = (
                    str(rv["verdict"]),
                    self._safe_dict_json(rv["report_json"]),
                )

        candidates: list[BranchRunCandidate] = []
        rec_by_run: dict[str, dict[str, Any]] = {}
        for rr in run_rows:
            rid = str(rr["run_id"])
            rec = self._safe_dict_json(rr["receipt_json"])
            rec_by_run[rid] = rec
            tid = rec.get("table_id")
            tsha = rec.get("table_sha256")
            bio_cnt = rec.get("biological_unit_count")
            obs_cnt = rec.get("n_rows") or rec.get("n_obs") or rec.get("n_spots")
            c1 = rec.get("count_1_verified")
            candidates.append(
                BranchRunCandidate(
                    branch_id=str(rr["branch_id"]),
                    run_id=rid,
                    branch_status=rr["branch_status"],
                    kernel_id=str(rr["kernel_id"]),
                    run_status=rr["status"],
                    purpose=rr["purpose"],
                    table_id=str(tid) if isinstance(tid, str) and tid else None,
                    table_sha256=str(tsha) if isinstance(tsha, str) and tsha else None,
                    created_at=str(rr["created_at"]),
                    event_seq=run_seqs.get(rid),
                    calibration_status=rr["calibration_status"],
                    evidence_tier=rr["evidence_tier"],
                    biological_unit_count=int(bio_cnt) if bio_cnt is not None else None,
                    observation_count=int(obs_cnt) if obs_cnt is not None else None,
                    measurement_class=(
                        str(rec["measurement_class"]) if rec.get("measurement_class") else None
                    ),
                    model=str(rec["model"]) if rec.get("model") else None,
                    count_1_verified=c1 if isinstance(c1, bool) else None,
                )
            )

        selected = select_comparable_branch_runs(
            candidates,
            compare_branch_ids=compare_branch_ids,
            run_ids=run_ids,
        )
        inputs: list[BranchComparisonInput] = []
        source_table_ids: list[str] = []
        for cand in selected:
            assert cand.table_id is not None
            tpath = self.resolve_table(cand.table_id, session_id=session_id)
            if cand.table_sha256 and sha256_file(tpath) != cand.table_sha256:
                raise PermissionError(f"Source table digest mismatch for {cand.table_id!r}")
            df = read_tabular_file(tpath)
            source_table_ids.append(cand.table_id)
            rev_info = review_by_run.get(cand.run_id)
            verdict = rev_info[0] if rev_info else "not_reviewed"
            rev_report = rev_info[1] if rev_info else {}
            raw_holds_val = rev_report.get("holds")
            raw_holds: list[Any] = raw_holds_val if isinstance(raw_holds_val, list) else []
            raw_probes = (
                rev_report.get("probes") if isinstance(rev_report.get("probes"), dict) else None
            )
            probes = summarize_branch_probes(
                raw_probes,
                critic_verdict=verdict,  # type: ignore[arg-type]
                critic_holds=tuple(str(h) for h in raw_holds),
            )
            inputs.append(
                BranchComparisonInput(
                    branch_id=cand.branch_id,
                    run_id=cand.run_id,
                    table=df,
                    branch_status=cand.branch_status,
                    kernel_id=cand.kernel_id,
                    purpose=cand.purpose,
                    table_id=cand.table_id,
                    table_sha256=cand.table_sha256,
                    calibration_status=cand.calibration_status,
                    evidence_tier=cand.evidence_tier,
                    biological_unit_count=cand.biological_unit_count,
                    observation_count=cand.observation_count,
                    measurement_class=cand.measurement_class,
                    model=cand.model,
                    count_1_verified=cand.count_1_verified,
                    probes=probes,
                    critic_verdict=verdict,  # type: ignore[arg-type]
                    critic_holds=tuple(str(h) for h in raw_holds),
                )
            )

        result = bio_compare_branches(
            inputs,
            top_k=top_k if top_k is not None else DEFAULT_TOP_K,
        )
        cmp_tid = f"tbl_cmp_{uuid.uuid4().hex[:10]}"
        out_path = self.outputs_dir / f"{cmp_tid}.parquet"
        pq.write_table(pa.Table.from_pandas(result.feature_table, preserve_index=False), out_path)
        parents = tuple((tid, "branch_compare_source") for tid in dict.fromkeys(source_table_ids))
        summary_dict = result.to_json_dict()
        cmp_sha = self.register_derived_artifact(
            artifact_id=cmp_tid,
            session_id=session_id,
            path=out_path,
            fmt="parquet",
            source_lane="export",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            parents=parents,
            metadata={
                "kind": "branch_comparison",
                "compared_branch_ids": [c.branch_id for c in selected],
                "compared_run_ids": [c.run_id for c in selected],
                "source_table_ids": list(dict.fromkeys(source_table_ids)),
                "branch_column_map": summary_dict["branch_column_map"],
                "n_rows": int(len(result.feature_table)),
            },
        )
        obj_sha = self.dag.store_file(out_path)
        dag_payload: dict[str, Any] = {
            "session_id": session_id,
            "table_id": cmp_tid,
            "table_sha256": cmp_sha,
            "compared_branch_ids": [c.branch_id for c in selected],
            "compared_run_ids": [c.run_id for c in selected],
            "source_table_ids": list(dict.fromkeys(source_table_ids)),
            "clinical_release_allowed": False,
        }
        dag_node_sha = self.dag.record(
            kind="branch_comparison",
            payload=dag_payload,
            object_digests=(obj_sha,),
        )
        with self.ledger.transaction() as conn:
            self.ledger.append_event(
                conn,
                session_id=session_id,
                kind="branch_compared",
                payload={**dag_payload, "dag_node_sha256": dag_node_sha},
            )
        return {
            "table_id": cmp_tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": cmp_sha,
            "dag_node_sha256": dag_node_sha,
            "compared_branch_ids": [c.branch_id for c in selected],
            "compared_run_ids": [c.run_id for c in selected],
            "source_table_ids": list(dict.fromkeys(source_table_ids)),
            **summary_dict,
        }

    def recommend_backtrack_checkpoint(
        self,
        *,
        session_id: str,
        branch_id: str | None = None,
        failed_run_id: str | None = None,
        tainted_artifact_id: str | None = None,
        backtrack_trigger: BacktrackTrigger | None = None,
        require_count_1: bool | None = None,
    ) -> dict[str, Any]:
        """Delegate G8 checkpoint recommendation, inferring branch_id from failed_run_id."""
        self.validate_identifier(session_id, label="session_id")
        resolved_branch = branch_id
        if not resolved_branch:
            if failed_run_id:
                with self.ledger.transaction() as conn:
                    rrow = conn.execute(
                        "SELECT p.branch_id FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                        "WHERE r.session_id = ? AND r.run_id = ?",
                        (session_id, failed_run_id),
                    ).fetchone()
                if rrow is None:
                    raise KeyError(
                        f"Unknown failed_run_id {failed_run_id!r} in session {session_id!r}"
                    )
                resolved_branch = str(rrow["branch_id"])
            else:
                resolved_branch = f"{session_id}:main"
        return custody_recommend_checkpoint(
            self.ledger,
            session_id=session_id,
            branch_id=resolved_branch,
            failed_run_id=failed_run_id,
            tainted_artifact_id=tainted_artifact_id,
            backtrack_trigger=backtrack_trigger,
            require_count_1=require_count_1,
        ).model_dump(mode="json")

    def project_dead_ends(
        self,
        session_id: str,
        *,
        branch_id: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Delegate G8 dead-end memory projection to Layer 0 failure_memory."""
        self.validate_identifier(session_id, label="session_id")
        return custody_project_dead_ends(
            self.ledger,
            session_id=session_id,
            branch_id=branch_id,
            limit=limit,
        ).model_dump(mode="json")

    def backtrack_branch(
        self,
        *,
        session_id: str,
        source_branch_id: str,
        new_branch_id: str,
        title: str,
        reason: str,
        from_run_id: str | None = None,
        from_artifact_ids: Sequence[str] = (),
        retire_source: bool = True,
        invalidate_aim_ids: Sequence[str] = (),
        backtrack_trigger: BacktrackTrigger | None = None,
        failed_run_id: str | None = None,
        defect_code: str | None = None,
    ) -> dict[str, Any]:
        """Forward typed G8 backtrack call to Layer 0 epistemic.backtrack_branch."""
        return custody_backtrack_branch(
            self.ledger,
            self.dag,
            session_id=session_id,
            source_branch_id=source_branch_id,
            new_branch_id=new_branch_id,
            title=title,
            reason=reason,
            from_run_id=from_run_id,
            from_artifact_ids=from_artifact_ids,
            retire_source=retire_source,
            invalidate_aim_ids=invalidate_aim_ids,
            backtrack_trigger=backtrack_trigger,
            failed_run_id=failed_run_id,
            defect_code=defect_code,
        )
