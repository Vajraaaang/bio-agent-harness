"""Render bounded matrix diagnostics and retain their exact numeric inputs."""

from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Any

import numpy as np

from devbench.analysis.plot_palettes import (
    OKABE_ITO,
    OTHER_COLOR,
    OTHER_LABEL,
    SHAPES,
    collapse_categories,
)
from devbench.analysis.scientific_plot_verification import diagnostic_plot_state
from devbench.core._hashing import contract_json_bytes
from devbench.core.protected_partitions import PartitionVault

_ARTIFACT_DIR = "matrix-audit-artifacts"
_MAX_BYTES = 8 * 1024**2
_MAX_PCA_SAMPLES = 500
_MAX_PARTIAL_GENES = 100
_SAMPLE_SEED = 9445
ARTIFACT_MEDIA = {"batch-pca.png": "image/png", "batch-pca.json": "application/json"}


def _absent(reason: str) -> dict[str, Any]:
    return {
        "figure": None,
        "numeric_sidecar": None,
        "reason": reason,
        "plot_state": diagnostic_plot_state(
            rendered=False, render_verified=False, image_accessible=False,
            scientific_assessment="unavailable",
        ),
    }


def _absence_reason(batch: dict[str, Any] | None) -> str | None:
    if batch is None:
        return "batch_not_requested"
    if batch["status"] == "not_identifiable":
        return "batch_comparison_not_identifiable"
    if batch["status"] != "descriptive":
        return "batch_comparison_unavailable"
    pca = batch["pca"]
    if pca is None:
        return "pca_unavailable"
    ratios = pca["variance_ratio"]
    if (
        len(ratios) != 2
        or any(
            type(value) is bool
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            for value in ratios
        )
        or float(ratios[1]) <= 0
    ):
        return "pca_two_components_required"
    if not any(row["batch_partial_r2"] is not None for row in batch["genes"]):
        return "batch_partial_r2_unavailable"
    return None


def _stratified_sample_indices(
    batch_labels: list[Any],
    max_samples: int = _MAX_PCA_SAMPLES,
    seed: int = _SAMPLE_SEED,
) -> list[int]:
    n_total = len(batch_labels)
    if n_total <= max_samples:
        return list(range(n_total))
    rng = np.random.default_rng(seed)
    by_group: dict[str, list[int]] = {}
    for idx, label in enumerate(batch_labels):
        by_group.setdefault(str(label), []).append(idx)
    groups = sorted(by_group.keys())
    selected: list[int] = []
    # Guarantee at least 1 per group when number of groups <= max_samples
    if len(groups) <= max_samples:
        quotas: dict[str, int] = {}
        remaining = max_samples - len(groups)
        for g in groups:
            quotas[g] = 1
        extra_weights = {g: max(0, len(by_group[g]) - 1) for g in groups}
        total_extra = sum(extra_weights.values())
        if total_extra > 0 and remaining > 0:
            raw_alloc = {g: remaining * extra_weights[g] / total_extra for g in groups}
            for g in groups:
                add = min(extra_weights[g], int(raw_alloc[g]))
                quotas[g] += add
            leftover = max_samples - sum(quotas.values())
            order = sorted(
                groups,
                key=lambda g: (-(raw_alloc[g] - int(raw_alloc[g])), g),
            )
            for g in order:
                if leftover <= 0:
                    break
                if quotas[g] < len(by_group[g]):
                    quotas[g] += 1
                    leftover -= 1
        for g in groups:
            pool = by_group[g]
            k = min(len(pool), quotas[g])
            chosen = rng.choice(len(pool), size=k, replace=False)
            selected.extend(pool[int(i)] for i in chosen)
    else:
        chosen = rng.choice(n_total, size=max_samples, replace=False)
        selected = [int(i) for i in chosen]
    return sorted(selected)


def _numeric_inputs(batch: dict[str, Any], audit_id: str) -> dict[str, Any]:
    pca = batch["pca"]
    genes = batch["genes"]
    sample_ids = pca["sample_ids"]
    if len(sample_ids) < 2 or len(genes) < 1:
        raise ValueError("Batch figure inputs require at least two samples and one gene")

    coords = np.asarray(pca["coordinates"], dtype=float)
    labels = pca["batch_labels"]
    if (
        coords.shape != (len(sample_ids), 2)
        or len(sample_ids) != len(set(sample_ids))
        or len(labels) != len(sample_ids)
        or not np.isfinite(coords).all()
    ):
        raise ValueError("PCA coordinates require a finite, exact observation axis")

    for row in genes:
        r2 = row.get("batch_partial_r2")
        if r2 is not None:
            val = float(r2)
            if not np.isfinite(val) or not (0.0 <= val <= 1.0):
                raise ValueError("Batch partial R² values require finite unit interval bounds")

    sample_projection = None
    out_pca = pca
    if len(sample_ids) > _MAX_PCA_SAMPLES:
        indices = _stratified_sample_indices(list(labels), _MAX_PCA_SAMPLES, _SAMPLE_SEED)
        out_pca = dict(pca)
        for key, val in pca.items():
            if isinstance(val, list) and len(val) == len(sample_ids):
                out_pca[key] = [val[i] for i in indices]
        sample_projection = {
            "n_shown": len(indices),
            "n_total": len(sample_ids),
            "seed": _SAMPLE_SEED,
            "method": "stratified_by_batch",
        }

    gene_projection = None
    out_genes = genes
    if len(genes) > _MAX_PARTIAL_GENES:
        evaluated_all = [row for row in genes if row["batch_partial_r2"] is not None]
        if len(evaluated_all) >= _MAX_PARTIAL_GENES:
            top_genes = sorted(
                evaluated_all,
                key=lambda row: (-float(row["batch_partial_r2"]), str(row["gene_id"])),
            )[:_MAX_PARTIAL_GENES]
        else:
            missing_rows = [row for row in genes if row["batch_partial_r2"] is None]
            need = _MAX_PARTIAL_GENES - len(evaluated_all)
            top_missing = sorted(
                missing_rows,
                key=lambda row: (-float(row.get("variance", 0.0) or 0.0), str(row["gene_id"])),
            )[:need]
            top_genes = evaluated_all + top_missing
        out_genes = top_genes
        gene_projection = {
            "n_shown": len(out_genes),
            "n_total": len(genes),
            "method": "top_batch_partial_r2",
        }

    evaluated = sorted(
        (row for row in out_genes if row["batch_partial_r2"] is not None),
        key=lambda row: (row["batch_partial_r2"], row["gene_id"]),
    )
    payload: dict[str, Any] = {
        "format": "devbench.workbench-batch-pca/1",
        "audit_id": audit_id,
        "pca": out_pca,
        "batch": {
            "column": batch["column"],
            "adjusted_for": batch["adjusted_for"],
            "status": batch["status"],
            "genes": out_genes,
        },
        "partial_r2_plot_order": [row["gene_id"] for row in evaluated],
    }
    if sample_projection is not None:
        payload["sample_projection"] = sample_projection
    if gene_projection is not None:
        payload["gene_projection"] = gene_projection
    return payload


def _checked_scatter(ax: Any, points: np.ndarray, **kwargs: Any) -> None:
    drawn = ax.scatter(points[:, 0], points[:, 1], **kwargs).get_offsets()
    if not np.array_equal(np.asarray(drawn), points):
        raise ValueError("Rendered points differ from the numeric sidecar")


def _draw_pca(
    ax: Any,
    pca: dict[str, Any],
    sample_projection: dict[str, Any] | None = None,
) -> None:
    coords = np.asarray(pca["coordinates"], dtype=float)
    labels = np.asarray(pca["batch_labels"], dtype=object)
    if (
        coords.shape != (len(pca["sample_ids"]), 2)
        or len(pca["sample_ids"]) != len(set(pca["sample_ids"]))
        or len(labels) != len(coords)
        or not np.isfinite(coords).all()
    ):
        raise ValueError("PCA coordinates require a finite, exact observation axis")
    groups = sorted(set(str(label) for label in labels))
    str_labels = np.asarray([str(label) for label in labels], dtype=object)
    if len(groups) <= 1:
        _checked_scatter(ax, coords, color=OKABE_ITO[0], marker=SHAPES[0], s=24)
    elif len(groups) <= 8:
        for index, group in enumerate(groups):
            _checked_scatter(
                ax,
                coords[str_labels == group],
                color=OKABE_ITO[index],
                marker=SHAPES[index],
                label=group,
                s=24,
            )
        ax.legend(title="Batch", loc="best", fontsize="small")
    else:
        collapsed = collapse_categories(str_labels.tolist(), max_categories=8)
        mapped = np.asarray(collapsed["mapped_values"], dtype=object)
        color_map = collapsed["color_map"]
        ordered_groups = list(collapsed["kept_labels"]) + [OTHER_LABEL]
        for index, group in enumerate(ordered_groups):
            mask = mapped == group
            if not np.any(mask):
                continue
            color = OTHER_COLOR if group == OTHER_LABEL else color_map[group]
            marker = "s" if group == OTHER_LABEL else SHAPES[index % len(SHAPES)]
            lbl = (
                f"{OTHER_LABEL} ({collapsed['collapsed_count']} batches)"
                if group == OTHER_LABEL
                else group
            )
            _checked_scatter(
                ax,
                coords[mask],
                color=color,
                marker=marker,
                label=lbl,
                s=24,
            )
        ax.legend(title="Batch", loc="best", fontsize="x-small")
    variance = pca["variance_ratio"]
    title = "PCA of observed profiles"
    if sample_projection:
        title += f" ({sample_projection['n_shown']} shown / {sample_projection['n_total']} total)"
    ax.set(
        title=title,
        xlabel=f"PC1 ({variance[0]:.1%} of variance)",
        ylabel=f"PC2 ({variance[1]:.1%} of variance)",
    )


def _draw_partial_r2(ax: Any, numeric: dict[str, Any]) -> None:
    partial = {
        row["gene_id"]: row["batch_partial_r2"] for row in numeric["batch"]["genes"]
    }
    values = np.asarray([partial[gene] for gene in numeric["partial_r2_plot_order"]])
    if not np.isfinite(values).all() or not np.all((0 <= values) & (values <= 1)):
        raise ValueError("Batch partial R² values require finite unit interval bounds")
    _checked_scatter(
        ax, np.column_stack((1 + np.arange(len(values)), values)),
        color=OKABE_ITO[0], s=20,
    )
    gene_proj = numeric.get("gene_projection")
    if gene_proj:
        title = (
            f"Batch partial R² ({len(values)} evaluated; "
            f"{gene_proj['n_shown']} shown / {gene_proj['n_total']} total)"
        )
    else:
        title = f"Batch partial R² ({len(values)} of {len(partial)} genes)"
    ax.set(
        title=title,
        xlabel="Genes ordered by partial R²", ylabel="Partial R²", ylim=(-0.03, 1.03),
    )


def _render_png(numeric: dict[str, Any]) -> bytes:
    from matplotlib import rc_context
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from PIL import Image

    from devbench.analysis.scientific_plot_artifacts import _LOCK

    with _LOCK, rc_context({"text.usetex": False, "text.parse_math": False}):
        figure = Figure(figsize=(9, 4.2), dpi=150, layout="constrained")
        FigureCanvasAgg(figure)
        pca, partial = figure.subplots(1, 2)
        _draw_pca(pca, numeric["pca"], numeric.get("sample_projection"))
        _draw_partial_r2(partial, numeric)
        figure.supxlabel(
            "Descriptive L1 · clinical_release_allowed = false",
            fontsize=8,
            color="#475569",
        )
        with io.BytesIO() as buffer:
            figure.savefig(buffer, format="png", metadata={"Software": "devbench"})
            png = buffer.getvalue()
    with Image.open(io.BytesIO(png)) as image:
        if image.format != "PNG":
            raise ValueError("Matrix diagnostic renderer did not produce a PNG")
        image.verify()
    return png


def _artifact_descriptor(
    vault: PartitionVault, url: str, name: str, raw: bytes,
) -> dict[str, str]:
    sha256 = vault.put(raw)
    return {"name": name, "sha256": sha256, "url": f"{url}/{sha256}/{name}"}


def retain_matrix_audit_plot(
    workspace: Path, investigation_id: str, audit_id: str, batch: dict[str, Any] | None,
) -> dict[str, Any]:
    """Use only the registered diagnostic output, with no refit or matrix reads."""
    reason = _absence_reason(batch)
    if reason is not None:
        return _absent(reason)
    assert batch is not None
    numeric = _numeric_inputs(batch, audit_id)
    try:
        png = _render_png(numeric)
    except ImportError:
        return _absent("plot_runtime_unavailable")
    url = f"/api/investigations/{investigation_id}/matrix-audit/{audit_id}"
    vault = PartitionVault(workspace / _ARTIFACT_DIR, max_bytes=_MAX_BYTES)
    return {
        "figure": _artifact_descriptor(vault, url, "batch-pca.png", png),
        "numeric_sidecar": _artifact_descriptor(
            vault, url, "batch-pca.json", contract_json_bytes(numeric),
        ),
        "reason": None,
        "plot_state": diagnostic_plot_state(
            rendered=True, render_verified=True, image_accessible=False,
            scientific_assessment="pending",
        ),
    }


def read_matrix_plot_blob(workspace: Path, sha256: str) -> bytes:
    root = workspace / _ARTIFACT_DIR
    if not root.is_dir():
        raise FileNotFoundError("Matrix diagnostic artifacts are unavailable")
    with PartitionVault(root, max_bytes=_MAX_BYTES).open(sha256) as handle:
        return handle.read()
