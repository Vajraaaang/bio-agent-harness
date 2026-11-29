"""Within-section spatial graphs clipped against the entire tissue polygon."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from importlib.util import find_spec
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix, triu
from scipy.sparse.csgraph import connected_components
from scipy.spatial import Delaunay, cKDTree

MAX_SPOTS = 250_000
MAX_EDGES = 2_000_000
MASK_KEYS = ("donor_id", "section_id", "tissue_mask_id")
Rows = Sequence[Mapping[str, Any]]
MaskKey = tuple[str, str, str]


def _label(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1024:
        raise ValueError("missing_or_invalid_spatial_identifier")
    return value


def mask_key(row: Mapping[str, Any]) -> MaskKey:
    return (
        _label(row.get("donor_id")),
        _label(row.get("section_id")),
        _label(row.get("tissue_mask_id")),
    )


def _polygons(masks: Rows) -> dict[MaskKey, Any]:
    from shapely.geometry import shape

    polygons: dict[MaskKey, Any] = {}
    for mask in masks:
        key, polygon = mask_key(mask), shape(mask["geometry"])
        if key in polygons or polygon.geom_type not in {"Polygon", "MultiPolygon"}:
            raise ValueError("invalid_or_duplicate_tissue_mask")
        if polygon.is_empty or not polygon.is_valid or polygon.has_z:
            raise ValueError("invalid_tissue_mask_polygon")
        polygons[key] = polygon
    return polygons


def validate_layout(spots: Rows, masks: Rows) -> tuple[np.ndarray, dict[MaskKey, Any]]:
    """Validate the registration and reject unlabeled, off-tissue or repeated spots."""
    import shapely

    if not 0 < len(spots) <= MAX_SPOTS or not 0 < len(masks) <= MAX_SPOTS:
        raise ValueError("spatial_layout_size_outside_budget")
    if len({_label(row.get("spot_id")) for row in spots}) != len(spots):
        raise ValueError("duplicate_spot_id")
    polygons = _polygons(masks)
    xy = np.asarray([(r["x"], r["y"]) for r in spots], dtype=float)
    if not np.isfinite(xy).all() or np.any(np.abs(xy) > 1e100):
        raise ValueError("invalid_spatial_coordinates")
    groups: dict[MaskKey, list[int]] = defaultdict(list)
    locations = set()
    for index, row in enumerate(spots):
        key = mask_key(row)
        if key not in polygons:
            raise ValueError("unknown_tissue_mask_for_donor_section")
        position = (*key[:2], *xy[index])
        if position in locations:
            raise ValueError("duplicate_spatial_coordinates_within_donor_section")
        locations.add(position)
        groups[key].append(index)
    for key, indices in groups.items():
        if not np.all(shapely.covers(polygons[key], shapely.points(xy[indices]))):
            raise ValueError("spot_outside_declared_tissue_mask")
    return xy, polygons


def _candidate_edges(
    xy: np.ndarray, tree: cKDTree, radius: float, mode: str, backend: str
) -> tuple[np.ndarray, str]:
    if mode == "delaunay" and np.linalg.matrix_rank(xy - xy[0]) < 2:
        # The 1-D Delaunay complex on distinct collinear points joins adjacent sites.
        order = np.argsort(xy[:, np.ptp(xy, axis=0).argmax()])
        return np.column_stack((order[:-1], order[1:])), "linear_delaunay"
    if backend == "squidpy":
        import anndata as ad
        import squidpy as sq

        data = ad.AnnData(shape=(len(xy), 0), obsm={"spatial": xy})
        if mode == "delaunay":
            adjacency, _ = sq.gr.spatial_neighbors_delaunay(data, copy=True)
        else:
            adjacency, _ = sq.gr.spatial_neighbors_radius(
                data, radius=radius, copy=True
            )
        edges = triu(adjacency.maximum(adjacency.T), k=1, format="coo")
        return np.column_stack((edges.row, edges.col)), backend
    if mode == "radius":
        return tree.query_pairs(radius, output_type="ndarray"), backend
    triangles = Delaunay(xy).simplices
    sides = np.concatenate([triangles[:, [i, (i + 1) % 3]] for i in range(3)])
    return np.unique(np.sort(sides, axis=1), axis=0), backend


def _clip(
    spots: Rows, xy: np.ndarray, edges: np.ndarray, polygons: dict[MaskKey, Any]
) -> np.ndarray:
    import shapely

    groups: dict[MaskKey, list[int]] = defaultdict(list)
    for index, (a, b) in enumerate(edges):
        key = mask_key(spots[a])
        if key == mask_key(spots[b]):
            groups[key].append(index)
    keep = np.zeros(len(edges), dtype=bool)
    for key, members in groups.items():
        polygon = polygons[key]
        shapely.prepare(polygon)
        for start in range(0, len(members), 8192):
            batch = members[start : start + 8192]
            lines = shapely.linestrings(xy[edges[batch]])
            keep[batch] = shapely.covers(polygon, lines)
    return keep


def _section(
    indices: list[int],
    spots: Rows,
    xy: np.ndarray,
    polygons: dict[MaskKey, Any],
    mode: str,
    radius: float | None,
    backend: str,
    budget: int,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    diag: dict[str, Any] = {
        "donor_id": spots[indices[0]]["donor_id"],
        "section_id": spots[indices[0]]["section_id"],
        "spots": len(indices),
        "max_radius": radius,
        "candidate_edges": 0,
        "radius_rejected": 0,
        "mask_rejected": 0,
        "edges": 0,
        "backend": None,
    }
    if len(indices) == 1:
        return np.empty((0, 2), dtype=int), np.empty(0), diag
    loc = xy[indices]
    order = np.lexsort((loc[:, 1], loc[:, 0]))
    loc, positions = loc[order], np.asarray(indices)[order]
    tree = cKDTree(loc)
    if radius is None:
        radius = float(2 * np.quantile(tree.query(loc, k=2)[0][:, 1], 0.9))
    bound = (
        (tree.count_neighbors(tree, radius) - len(loc)) // 2
        if mode == "radius"
        else max(1, 3 * len(loc) - 6)
    )
    if bound > budget:
        raise ValueError("spatial_graph_edge_budget_exceeded")
    local_edges, used = _candidate_edges(loc, tree, radius, mode, backend)
    edges = positions[local_edges]
    lengths = np.linalg.norm(xy[edges[:, 0]] - xy[edges[:, 1]], axis=1)
    in_radius = lengths <= radius
    edges, lengths = edges[in_radius], lengths[in_radius]
    inside = _clip(spots, xy, edges, polygons)
    diag.update(
        max_radius=radius,
        candidate_edges=len(local_edges),
        backend=used,
        radius_rejected=int((~in_radius).sum()),
        mask_rejected=int((~inside).sum()),
        edges=int(inside.sum()),
    )
    return edges[inside], lengths[inside], diag


def build_tissue_graph(
    spots: Rows,
    masks: Rows,
    *,
    graph_mode: str,
    max_radius: float | None = None,
    backend: str = "auto",
) -> tuple[csr_matrix, csr_matrix, dict[str, Any]]:
    """Return symmetric binary and Euclidean CSR graphs in original spot order."""
    if graph_mode not in {"radius", "delaunay"}:
        raise ValueError("expected_radius_or_delaunay")
    if max_radius is not None and (not np.isfinite(max_radius) or max_radius <= 0):
        raise ValueError("spatial_graph_requires_positive_finite_max_radius")
    if backend == "auto":
        backend = "squidpy" if find_spec("squidpy") is not None else "scipy"
    if backend not in {"squidpy", "scipy"}:
        raise ValueError("unknown_graph_backend")
    xy, polygons = validate_layout(spots, masks)
    blocks: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, spot in enumerate(spots):
        blocks[(spot["donor_id"], spot["section_id"])].append(index)
    all_edges, all_lengths, sections = [], [], []
    budget = MAX_EDGES
    for _, indices in sorted(blocks.items()):
        edges, lengths, diag = _section(
            indices, spots, xy, polygons, graph_mode, max_radius, backend, budget
        )
        budget -= diag["candidate_edges"]
        all_edges.append(edges)
        all_lengths.append(lengths)
        sections.append(diag)
    a, b = np.concatenate(all_edges).T
    lengths = np.concatenate(all_lengths)
    distances = csr_matrix(
        (np.tile(lengths, 2), (np.r_[a, b], np.r_[b, a])),
        shape=(len(spots), len(spots)),
    )
    connectivity = distances.copy()
    connectivity.data[:] = 1
    n_components = int(connected_components(connectivity, directed=False)[0])
    return (
        connectivity,
        distances,
        {
            "graph_mode": graph_mode,
            "backend": backend,
            "sections": sections,
            "n_undirected_edges": len(lengths),
            "clipped_cross_gap_edges": sum(s["mask_rejected"] for s in sections),
            "n_connected_components": n_components,
            "n_components": n_components,
            "isolated_spot_ids": [
                spots[int(i)]["spot_id"]
                for i in np.flatnonzero(np.diff(distances.indptr) == 0)
            ],
            "clinical_release_allowed": False,
        },
    )
