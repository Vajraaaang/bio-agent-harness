"""Spatial tissue graphs, sparse SVG Moran's I, and compositional domain/deconv analysis."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd
from scipy import sparse
from scipy.spatial import Delaunay, cKDTree
from scipy.stats import norm, ttest_ind
from shapely.geometry import LineString, Polygon

from devharness.bio.multiplicity import adjust_probabilities


def _section_candidate_edges(
    sub_xy: np.ndarray,
    idx: np.ndarray,
    *,
    mode: str,
    radius: float | None,
    k_neighbors: int,
) -> set[tuple[int, int]]:
    candidates: set[tuple[int, int]] = set()
    if mode == "delaunay" and len(idx) >= 3:
        tri = Delaunay(sub_xy)
        for simplex in tri.simplices:
            for a, b in ((0, 1), (1, 2), (0, 2)):
                u, v = int(idx[simplex[a]]), int(idx[simplex[b]])
                if u != v:
                    candidates.add((min(u, v), max(u, v)))
        return candidates
    if mode == "radius" and radius is not None and radius > 0:
        tree = cKDTree(sub_xy)
        for a, b in tree.query_pairs(r=float(radius)):
            u, v = int(idx[a]), int(idx[b])
            candidates.add((min(u, v), max(u, v)))
        return candidates
    # Per-section adaptive k avoids global concave-mask collapse across sections.
    k_eff = min(max(1, k_neighbors), len(idx) - 1)
    tree = cKDTree(sub_xy)
    _, nbrs = tree.query(sub_xy, k=k_eff + 1)
    for local_i, row_nbrs in enumerate(nbrs):
        u = int(idx[local_i])
        for local_j in row_nbrs[1:]:
            v = int(idx[int(local_j)])
            if u != v:
                candidates.add((min(u, v), max(u, v)))
    return candidates


def build_tissue_graph(
    coords: np.ndarray,
    section_ids: Sequence[str],
    *,
    polygons_by_section: dict[str, Polygon] | None = None,
    mode: str = "delaunay",
    radius: float | None = None,
    k_neighbors: int = 6,
) -> sparse.csr_matrix:
    """Build within-section spatial graph with per-section k and polygon clipping."""
    xy = np.asarray(coords, dtype=float)
    n = len(xy)
    if xy.shape != (n, 2) or not np.isfinite(xy).all():
        raise ValueError("Coordinates must be finite (n, 2) array")
    if len(section_ids) != n:
        raise ValueError("section_ids length must match coordinates")

    rows: list[int] = []
    cols: list[int] = []
    weights: list[float] = []

    sec_arr = np.asarray([str(s) for s in section_ids])
    for sec in sorted(set(sec_arr.tolist())):
        idx = np.flatnonzero(sec_arr == sec)
        if len(idx) < 2:
            continue
        poly = polygons_by_section.get(sec) if polygons_by_section else None
        candidates = _section_candidate_edges(
            xy[idx], idx, mode=mode, radius=radius, k_neighbors=k_neighbors
        )
        for u, v in candidates:
            if poly is not None and not poly.covers(LineString([tuple(xy[u]), tuple(xy[v])])):
                continue
            dist = float(np.linalg.norm(xy[u] - xy[v]))
            w = 1.0 / max(dist, 1e-6)
            rows.extend((u, v))
            cols.extend((v, u))
            weights.extend((w, w))

    mat = sparse.csr_matrix((weights, (rows, cols)), shape=(n, n), dtype=float)
    mat.sum_duplicates()
    return mat


def run_sparse_spatial_svg(
    counts_csr: sparse.csr_matrix,
    graph: sparse.csr_matrix,
    gene_ids: Sequence[str],
    *,
    min_nonzero_spots: int = 5,
) -> dict[str, Any]:
    """Compute sparse Moran's I across full Visium gene panels (zero 5M dense cap)."""
    if not sparse.isspmatrix_csr(counts_csr):
        counts_csr = counts_csr.tocsr()
    n_spots, n_genes = counts_csr.shape
    if n_genes != len(gene_ids):
        raise ValueError("gene_ids length must match counts columns")
    if graph.shape != (n_spots, n_spots):
        raise ValueError("Spatial graph shape must match spot count")

    # Row-normalize spatial weight matrix W and compute library-size log-normalized sparse CSC.
    row_sums = np.asarray(graph.sum(axis=1)).reshape(-1)
    inv_row = np.where(row_sums > 0.0, 1.0 / np.maximum(row_sums, 1e-12), 0.0)
    w_norm = sparse.diags(inv_row) @ graph
    s0 = float(w_norm.sum())
    if s0 <= 0.0:
        raise ValueError("Spatial graph has zero edge weight")
    w_sym = 0.5 * (w_norm + w_norm.T)
    s1 = float(2.0 * w_sym.multiply(w_sym).sum())
    w_in = np.asarray(w_norm.sum(axis=0)).reshape(-1)
    w_out = np.asarray(w_norm.sum(axis=1)).reshape(-1)
    s2 = float(np.sum((w_out + w_in) ** 2))

    # Sparse log1p(CP10K) per spot without densifying n_spots x n_genes.
    lib = np.asarray(counts_csr.sum(axis=1)).reshape(-1)
    scale = np.where(lib > 0.0, 1e4 / np.maximum(lib, 1.0), 0.0)
    scaled = (sparse.diags(scale) @ counts_csr).tocsc()
    scaled.data = np.log1p(scaled.data)

    n = float(n_spots)
    exp_i = -1.0 / max(1.0, n - 1.0)
    rows_out: list[dict[str, Any]] = []
    p_vals: list[float | None] = []

    for g_idx, gid in enumerate(gene_ids):
        p0, p1 = int(scaled.indptr[g_idx]), int(scaled.indptr[g_idx + 1])
        nnz = p1 - p0
        if nnz < min_nonzero_spots:
            rows_out.append(
                {
                    "feature_id": gid,
                    "status": "filtered",
                    "moran_i": None,
                    "p_value": None,
                    "q_value": None,
                }
            )
            p_vals.append(None)
            continue
        col_rows = scaled.indices[p0:p1]
        col_vals = scaled.data[p0:p1]
        mean = float(col_vals.sum()) / n
        # Expand 1D gene vector (size n_spots = few thousand, never n_spots * n_genes!).
        z = np.full(n_spots, -mean, dtype=float)
        z[col_rows] = col_vals - mean
        m2 = float(np.dot(z, z))
        if m2 <= 1e-12:
            rows_out.append(
                {
                    "feature_id": gid,
                    "status": "filtered",
                    "moran_i": None,
                    "p_value": None,
                    "q_value": None,
                }
            )
            p_vals.append(None)
            continue
        wz = w_norm @ z
        moran_i = (n / s0) * float(np.dot(z, wz)) / m2
        m4 = float(np.sum(z**4))
        b2 = (m4 / n) / ((m2 / n) ** 2)
        denom = (n - 1.0) * (n - 2.0) * (n - 3.0) * (s0**2)
        if denom > 0.0:
            e_i2 = (
                n * ((n**2 - 3.0 * n + 3.0) * s1 - n * s2 + 3.0 * s0**2)
                - b2 * ((n**2 - n) * s1 - 2.0 * n * s2 + 6.0 * s0**2)
            ) / denom
            var_i = max(1e-12, e_i2 - exp_i**2)
        else:
            var_i = 1e-6
        z_stat = (moran_i - exp_i) / math.sqrt(var_i)
        p_val = float(norm.sf(z_stat))
        rows_out.append(
            {
                "feature_id": gid,
                "status": "estimated",
                "moran_i": float(moran_i),
                "p_value": p_val,
                "q_value": None,
            }
        )
        p_vals.append(p_val)

    q_vals = adjust_probabilities(p_vals, method="BH")
    for row, q in zip(rows_out, q_vals, strict=True):
        row["q_value"] = q
    return {
        "kernel_id": "spatial_svg",
        "method": "sparse_morans_i",
        "clinical_release_allowed": False,
        "n_spots": n_spots,
        "n_genes": n_genes,
        "rows": rows_out,
    }


def analyze_compositional_domains(
    donor_domain_counts: pd.DataFrame,
    donor_arms: pd.Series,
    *,
    numerator: str,
    denominator: str,
) -> dict[str, Any]:
    """Test donor-level spatial domain proportions using centered log-ratio (CLR) transforms."""
    if not donor_domain_counts.index.equals(donor_arms.index):
        raise ValueError("donor_domain_counts index must align with donor_arms")
    # Multiplicative zero replacement + CLR respects the simplex compositional closure.
    prop = donor_domain_counts.to_numpy(dtype=float) + 0.5
    prop = prop / prop.sum(axis=1, keepdims=True)
    log_p = np.log(prop)
    clr = log_p - log_p.mean(axis=1, keepdims=True)

    mask_num = donor_arms.astype(str).to_numpy() == numerator
    mask_den = donor_arms.astype(str).to_numpy() == denominator
    if min(int(mask_num.sum()), int(mask_den.sum())) < 2:
        raise ValueError("Need >= 2 donors per arm for compositional domain contrast")

    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for col_idx, dom in enumerate(donor_domain_counts.columns):
        a = clr[mask_num, col_idx]
        b = clr[mask_den, col_idx]
        stat, p = ttest_ind(a, b, equal_var=False)
        eff = float(a.mean() - b.mean())
        p_val = float(p) if np.isfinite(p) else None
        rows.append(
            {
                "domain": str(dom),
                "clr_effect": eff,
                "t_stat": float(stat) if np.isfinite(stat) else None,
                "p_value": p_val,
                "q_value": None,
            }
        )
        p_vals.append(p_val)
    q_vals = adjust_probabilities(p_vals, method="BH")
    for r, q in zip(rows, q_vals, strict=True):
        r["q_value"] = q
    return {
        "kernel_id": "spatial_domains_deconv",
        "method": "donor_clr_welch",
        "clinical_release_allowed": False,
        "count_1_verified": False,  # Never hardcode count_1_verified=True.
        "rows": rows,
    }


def require_cell2location_available() -> None:
    """Fail loudly if Cell2location is requested but unavailable (zero silent RCTD fallback)."""
    try:
        import cell2location  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "cell2location package is not installed; refusing silent fallback to another method"
        ) from exc
    _ = cell2location
