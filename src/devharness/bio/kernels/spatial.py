"""Spatial tissue graphs, sparse SVG Moran's I, and compositional domain/deconv analysis."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
import pandas as pd
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from scipy.spatial import Delaunay, cKDTree
from scipy.stats import norm
from scipy.stats import t as t_dist
from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import unary_union

from devharness.bio.multiplicity import adjust_probabilities


def alpha_shape_polygon(points: np.ndarray, *, alpha: float) -> Polygon | MultiPolygon:
    """Build a concave Delaunay alpha-shape keeping triangles with circumradius <= 1/alpha."""
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 4:
        raise ValueError("alpha_shape_polygon requires >= 4 2D coordinates")
    if alpha <= 0.0 or not math.isfinite(alpha):
        raise ValueError("alpha must be positive and finite")
    inv_alpha = 1.0 / alpha
    tri = Delaunay(pts)
    kept_tris: list[Polygon] = []
    for a_i, b_i, c_i in tri.simplices:
        pa, pb, pc = pts[a_i], pts[b_i], pts[c_i]
        la = float(np.linalg.norm(pb - pc))
        lb = float(np.linalg.norm(pa - pc))
        lc = float(np.linalg.norm(pa - pb))
        s = 0.5 * (la + lb + lc)
        area_sq = max(0.0, s * (s - la) * (s - lb) * (s - lc))
        area = math.sqrt(area_sq)
        if area <= 1e-12:
            continue
        circum_r = (la * lb * lc) / (4.0 * area)
        if circum_r <= inv_alpha:
            kept_tris.append(Polygon([tuple(pa), tuple(pb), tuple(pc)]))
    if not kept_tris:
        raise ValueError("No Delaunay triangles satisfy the requested alpha radius")
    geom = unary_union(kept_tris)
    if isinstance(geom, Polygon):
        return geom
    polys = [g for g in getattr(geom, "geoms", ()) if isinstance(g, Polygon)]
    if not polys:
        raise ValueError("Alpha-shape union produced no polygon")
    return polys[0] if len(polys) == 1 else MultiPolygon(polys)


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
    polygons_by_section: dict[str, Polygon | MultiPolygon] | None = None,
    alpha: float | None = None,
    mode: str = "delaunay",
    radius: float | None = None,
    k_neighbors: int = 6,
) -> sparse.csr_matrix:
    """Build within-section spatial graph with per-section k and alpha/polygon clipping."""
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
        if poly is None and alpha is not None and len(idx) >= 4:
            poly = alpha_shape_polygon(xy[idx], alpha=alpha)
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


def _resolve_active_section_groups(
    w_norm: sparse.spmatrix,
    active_mask: np.ndarray,
    section_ids: Sequence[str] | None,
    n_spots: int,
) -> list[np.ndarray]:
    if section_ids is not None:
        if len(section_ids) != n_spots:
            raise ValueError("section_ids length must match n_spots")
        sec_arr = np.asarray([str(s) for s in section_ids])
        return [
            grp
            for s in sorted(set(sec_arr.tolist()))
            if (grp := np.flatnonzero((sec_arr == s) & active_mask)).size > 0
        ]
    _, comp_labels = connected_components(w_norm > 0, directed=False)
    active_spots = np.flatnonzero(active_mask)
    return [
        active_spots[comp_labels[active_spots] == c] for c in np.unique(comp_labels[active_spots])
    ]


def _prepare_svg_scaled_matrix(
    counts_csr: sparse.csr_matrix,
    graph: sparse.csr_matrix,
    gene_ids: Sequence[str],
    normalization: str,
) -> tuple[sparse.csr_matrix, sparse.csc_matrix, int, int]:
    if normalization not in ("library_size_log1p", "already_normalized"):
        raise ValueError(f"Unsupported spatial SVG normalization mode: {normalization!r}")
    if not sparse.isspmatrix_csr(counts_csr):
        counts_csr = counts_csr.tocsr()
    n_spots, n_genes = counts_csr.shape
    if n_genes != len(gene_ids):
        raise ValueError("gene_ids length must match counts columns")
    if graph.shape != (n_spots, n_spots):
        raise ValueError("Spatial graph shape must match spot count")
    if counts_csr.data.size and not np.all(np.isfinite(counts_csr.data)):
        raise ValueError("Spatial SVG expression values must be finite")
    if (
        normalization == "library_size_log1p"
        and counts_csr.data.size
        and np.any(counts_csr.data < 0.0)
    ):
        raise ValueError("Spatial SVG counts must be finite and nonnegative")
    if normalization == "library_size_log1p":
        # Sparse log1p(CP10K) per spot without densifying n_spots x n_genes.
        lib = np.asarray(counts_csr.sum(axis=1)).reshape(-1)
        scale = np.where(lib > 0.0, 1e4 / np.maximum(lib, 1.0), 0.0)
        scaled = (sparse.diags(scale) @ counts_csr).tocsc()
        scaled.data = np.log1p(scaled.data)
    else:
        scaled = counts_csr.tocsc()
    return counts_csr, scaled, n_spots, n_genes


def run_sparse_spatial_svg(
    counts_csr: sparse.csr_matrix,
    graph: sparse.csr_matrix,
    gene_ids: Sequence[str],
    *,
    min_nonzero_spots: int = 5,
    section_ids: Sequence[str] | None = None,
    normalization: Literal["library_size_log1p", "already_normalized"] = "library_size_log1p",
) -> dict[str, Any]:
    """Compute section-aware sparse Moran's I across full Visium panels (zero dense 5M cap)."""
    counts_csr, scaled, n_spots, n_genes = _prepare_svg_scaled_matrix(
        counts_csr, graph, gene_ids, normalization
    )

    # Row-normalize spatial weight matrix W and isolate active connected spots.
    row_sums = np.asarray(graph.sum(axis=1)).reshape(-1)
    inv_row = np.where(row_sums > 0.0, 1.0 / np.maximum(row_sums, 1e-12), 0.0)
    w_norm = sparse.diags(inv_row) @ graph
    s0 = float(w_norm.sum())
    if s0 <= 0.0:
        raise ValueError("Spatial graph has zero edge weight")

    active_mask = row_sums > 0.0
    n_active = float(np.sum(active_mask))
    if n_active < 4.0:
        raise ValueError("Spatial Moran's I requires >= 4 connected spots")

    sec_groups = _resolve_active_section_groups(w_norm, active_mask, section_ids, n_spots)

    w_sym = 0.5 * (w_norm + w_norm.T)
    s1 = float(2.0 * w_sym.multiply(w_sym).sum())
    w_in = np.asarray(w_norm.sum(axis=0)).reshape(-1)
    w_out = np.asarray(w_norm.sum(axis=1)).reshape(-1)
    s2 = float(np.sum((w_out + w_in) ** 2))

    n = n_active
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
        # Section-aware centering eliminates cross-section mean shift inflation.
        z = np.zeros(n_spots, dtype=float)
        z[col_rows] = col_vals
        for grp in sec_groups:
            if grp.size > 0:
                z[grp] -= float(np.mean(z[grp]))
        z[~active_mask] = 0.0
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


def _safe_welch_ttest(a: np.ndarray, b: np.ndarray) -> tuple[float | None, float | None]:
    """Warning-free Welch t-test returning (None, None) when both arms have zero variance."""
    n_a, n_b = int(a.size), int(b.size)
    if n_a < 2 or n_b < 2:
        return None, None
    mean_a = float(np.mean(a))
    mean_b = float(np.mean(b))
    var_a = float(np.sum((a - mean_a) ** 2)) / float(n_a - 1)
    var_b = float(np.sum((b - mean_b) ** 2)) / float(n_b - 1)
    tol = 1e-24 * max(1.0, mean_a * mean_a + mean_b * mean_b)
    if var_a <= tol:
        var_a = 0.0
    if var_b <= tol:
        var_b = 0.0
    vn_a = var_a / float(n_a)
    vn_b = var_b / float(n_b)
    se_sq = vn_a + vn_b
    if se_sq <= 0.0 or not math.isfinite(se_sq):
        return None, None
    denom = (vn_a * vn_a) / float(n_a - 1) + (vn_b * vn_b) / float(n_b - 1)
    if denom <= 0.0 or not math.isfinite(denom):
        return None, None
    df = (se_sq * se_sq) / denom
    if df <= 0.0 or not math.isfinite(df):
        return None, None
    t_val = (mean_a - mean_b) / math.sqrt(se_sq)
    p_val = float(2.0 * t_dist.sf(abs(t_val), df=df))
    if not (math.isfinite(t_val) and math.isfinite(p_val)):
        return None, None
    return float(t_val), float(min(1.0, max(0.0, p_val)))


def analyze_compositional_domains(
    donor_domain_counts: pd.DataFrame,
    donor_arms: pd.Series,
    *,
    numerator: str,
    denominator: str,
) -> dict[str, Any]:
    """Test donor-level spatial domain proportions using centered log-ratio (CLR) transforms."""
    if numerator == denominator:
        raise ValueError("numerator and denominator must be distinct")
    if donor_domain_counts.index.has_duplicates:
        raise ValueError("donor_domain_counts index must contain unique biological units")
    if not donor_domain_counts.index.equals(donor_arms.index):
        raise ValueError("donor_domain_counts index must align with donor_arms")
    # Multiplicative zero replacement + CLR respects the simplex compositional closure.
    raw = donor_domain_counts.to_numpy(dtype=float)
    if np.any(np.isinf(raw)):
        raise ValueError("donor_domain_counts cannot contain infinite values")
    finite_entries = np.isfinite(raw)
    if np.any(raw[finite_entries] < 0.0):
        raise ValueError("donor_domain_counts must be nonnegative")

    mask_num = donor_arms.astype(str).to_numpy() == numerator
    mask_den = donor_arms.astype(str).to_numpy() == denominator
    if min(int(mask_num.sum()), int(mask_den.sum())) < 2:
        raise ValueError("Need >= 2 donors per arm for compositional domain contrast")

    row_totals = raw.sum(axis=1)
    row_valid = np.all(finite_entries, axis=1) & (row_totals > 0.0)

    clr = np.full_like(raw, np.nan, dtype=float)
    if np.any(row_valid):
        valid_raw = raw[row_valid]
        row_tot = valid_raw.sum(axis=1, keepdims=True)
        prop = valid_raw / row_tot
        eps = min(1e-3, 0.5 / max(2, prop.shape[1]))
        zero_mask = prop <= 0.0
        n_zeros = zero_mask.sum(axis=1, keepdims=True)
        prop = np.where(zero_mask, eps, prop * (1.0 - n_zeros * eps))
        prop = prop / prop.sum(axis=1, keepdims=True)
        log_p = np.log(prop)
        clr[row_valid] = log_p - log_p.mean(axis=1, keepdims=True)

    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for col_idx, dom in enumerate(donor_domain_counts.columns):
        a = clr[mask_num & row_valid, col_idx]
        b = clr[mask_den & row_valid, col_idx]
        stat, p_val = _safe_welch_ttest(a, b)
        eff = (
            float(a.mean() - b.mean())
            if (p_val is not None and a.size > 0 and b.size > 0)
            else None
        )
        if eff is not None and not math.isfinite(eff):
            eff = None
            stat = None
            p_val = None
        rows.append(
            {
                "domain": str(dom),
                "status": "estimated" if p_val is not None else "failed",
                "clr_effect": eff,
                "t_stat": stat,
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
