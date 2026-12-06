"""Embedding geometry, Venna-Kaski trustworthiness, and CSR neighbor-graph QC."""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import connected_components
from scipy.spatial.distance import cdist

EMBEDDING_THRESHOLDS: dict[str, float] = {
    "neighborhood_retention_warning": 0.6,
    "trustworthiness_warning": 0.8,
    "rank_relative_tolerance": 1e-8,
}


def embedding_rank(coordinates: np.ndarray, tolerance: float = 1e-8) -> int:
    """Estimate numerical rank after centering finite embedding coordinates."""
    centered = coordinates - coordinates.mean(axis=0)
    singular = np.linalg.svd(centered, compute_uv=False)
    if singular.size == 0 or singular[0] == 0:
        return 0
    return int(np.sum(singular > tolerance * singular[0]))


def neighborhood_metrics(
    reference: np.ndarray, candidate: np.ndarray, n_neighbors: int = 15
) -> dict[str, Any]:
    """Compare Euclidean neighborhoods on bounded aligned embeddings."""
    n = len(reference)
    if n < 4:
        return {
            "trustworthiness": None,
            "neighborhood_retention": None,
            "n_neighbors": None,
            "comparison_available": False,
        }
    k = min(n_neighbors, (n - 1) // 2)
    block = max(1, min(n, (16 * 1024**2) // (n * 32)))
    intrusion_penalty = 0
    retained = 0
    for start in range(0, n, block):
        stop = min(n, start + block)
        rows = np.arange(stop - start)
        cols = np.arange(start, stop)
        ref_dist = cdist(reference[start:stop], reference)
        cand_dist = cdist(candidate[start:stop], candidate)
        ref_dist[rows, cols] = np.inf
        cand_dist[rows, cols] = np.inf
        order = np.argsort(ref_dist, axis=1, kind="stable")
        neighbors = np.argsort(cand_dist, axis=1, kind="stable")[:, :k]
        ranks = np.empty_like(order)
        np.put_along_axis(ranks, order, np.arange(1, n + 1)[None, :], axis=1)
        cand_ranks = np.take_along_axis(ranks, neighbors, axis=1)
        intrusion_penalty += int(np.maximum(cand_ranks - k, 0).sum())
        retained += int(np.count_nonzero(cand_ranks <= k))

    norm_denom = n * k * (2 * n - 3 * k - 1)
    return {
        "trustworthiness": float(1.0 - 2.0 * intrusion_penalty / norm_denom),
        "neighborhood_retention": float(retained / (n * k)),
        "n_neighbors": k,
        "comparison_available": True,
    }


def loses_neighbors(metrics: dict[str, Any], thresholds: dict[str, float] | None = None) -> bool:
    """Return True if trustworthiness or neighborhood retention falls below thresholds."""
    limits = thresholds or EMBEDDING_THRESHOLDS
    return bool(
        metrics.get("comparison_available")
        and (
            metrics["trustworthiness"] < limits["trustworthiness_warning"]
            or metrics["neighborhood_retention"] < limits["neighborhood_retention_warning"]
        )
    )


def neighbor_graph_metrics(graph: sparse.csr_matrix, batch_codes: np.ndarray) -> dict[str, Any]:
    """Check undirected CSR graph connectivity and cross-batch edge mixing."""
    count = len(batch_codes)
    if not sparse.issparse(graph) or graph.format != "csr":
        raise ValueError("graph_csr_required")
    if graph.shape != (count, count) or graph.nnz > 64 * count:
        raise ValueError("graph_dimensions_or_edge_budget")
    graph.check_format(full_check=True)
    if graph.dtype.kind not in "biuf" or not np.isfinite(graph.data).all():
        raise ValueError("graph_nonfinite_or_non_numeric_weights")
    if np.any(graph.data < 0):
        raise ValueError("graph_negative_weights")
    edges = graph.astype(bool)
    edges.sum_duplicates()
    edges.setdiag(0)
    edges.eliminate_zeros()
    if (edges != edges.T).nnz:
        raise ValueError("graph_asymmetric_connectivities")
    components, membership = connected_components(edges, directed=False)
    degrees = np.diff(edges.indptr)
    cross_batch = int((np.repeat(batch_codes, degrees) != batch_codes[edges.indices]).sum())
    return {
        "connected_components": int(components),
        "largest_component_fraction": float(np.bincount(membership).max() / count),
        "isolated_observations": int(np.count_nonzero(degrees == 0)),
        "undirected_edges": int(edges.nnz // 2),
        "cross_batch_edge_fraction": float(cross_batch / edges.nnz) if edges.nnz else None,
    }
