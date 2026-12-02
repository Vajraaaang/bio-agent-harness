"""A synthetic normalized RNA study and the two programs frozen by the E2E test."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import anndata as ad
import numpy as np
import pandas as pd


def write_cohort(path: Path) -> None:
    stages = ["early", "middle", "late"]
    cells = ["motor", "precursor", "motor", "precursor", "motor"]
    obs = pd.DataFrame(
        {
            "stage": np.repeat(stages, len(cells)),
            "cell_type": cells * len(stages),
            "mito_fraction": [0.05, 0.10, 0.15, 0.30, 0.02] * len(stages),
        },
        index=[f"c{i:02}" for i in range(15)],
    )
    measurements = [
        [stage + 0.5, cell / 2, stage * cell / 2]
        for stage in range(3)
        for cell in range(5)
    ]
    matrix = ad.AnnData(
        np.asarray(measurements, dtype=np.float32),
        obs=obs,
        var=pd.DataFrame(index=["Mnx1", "Isl1", "Chat"]),
    )
    matrix.uns["log1p"] = {"base": None}
    matrix.write_h5ad(path)


# These functions are snapshotted as normal Python source and executed by the OCI
# worker. They use only declared inputs and outputs and the pinned scientific stack.
def emit(name, chart, title, axes, columns, rows, n, **fields):
    sidecar = dict(
        chart_type=chart,
        title=title,
        axis_labels=axes,
        columns=columns,
        rows=rows,
        transformations=["Descriptive summaries on the supplied normalized scale"],
        sample_count=n,
        donor_count=0,
        epistemic_status="descriptive",
        evidence_level="L1",
        clinical_release_allowed=False,
        **fields,
    )
    (Path("/outputs") / f"{name}_sidecar.json").write_text(
        json.dumps(sidecar, sort_keys=True, allow_nan=False), encoding="utf-8"
    )


def qc(cohort):
    keep = cohort.obs["mito_fraction"] <= 0.20
    subset = cohort[keep].copy()
    subset.write_h5ad("/outputs/filtered.h5ad")
    composition, quantiles, retention, totals = [], [], [], []
    for stage in ["early", "middle", "late"]:
        original = cohort.obs[cohort.obs["stage"] == stage]
        retained = subset.obs[subset.obs["stage"] == stage]
        for cell_type in ["motor", "precursor"]:
            fraction = int((retained["cell_type"] == cell_type).sum()) / len(retained)
            composition.append([stage, cell_type, fraction])
        points = np.quantile(original["mito_fraction"], [0, 0.25, 0.5, 0.75, 1])
        quantiles.append([stage, *points.tolist()])
        retention.extend(
            [[stage, "before", len(original)], [stage, "after", len(retained)]]
        )
        totals.append([stage, len(retained)])
    emit(
        "composition",
        "stacked_bar",
        "Retained cell composition",
        {"x": "Stage", "y": "Fraction retained by cell type"},
        ["stage", "cell_type", "fraction"],
        composition,
        subset.n_obs,
    )
    for name, title in [
        ("box", "Mitochondrial fraction quartiles"),
        ("violin", "Mitochondrial fraction distribution"),
    ]:
        emit(
            name,
            name,
            title,
            {"x": "Stage", "y": "Mitochondrial fraction"},
            ["group", "min", "q1", "median", "q3", "max"],
            quantiles,
            cohort.n_obs,
        )
    emit(
        "retention",
        "grouped_bar",
        "Cells before and after filtering",
        {"x": "Stage", "y": "Cells"},
        ["group", "series", "value"],
        retention,
        cohort.n_obs,
    )
    emit(
        "counts",
        "bar",
        "Retained cell counts",
        {"x": "Stage", "y": "Cells"},
        ["group", "value"],
        totals,
        subset.n_obs,
    )
    pd.DataFrame(totals, columns=["stage", "retained"]).to_parquet(
        "/outputs/stage_counts.parquet", index=False
    )


def markers(subset, stage_counts, composition):
    expression = np.asarray(subset.X)
    strata = []
    expected_mix = {
        (stage, cell): fraction for stage, cell, fraction in composition["rows"]
    }
    dots, heat, categorical, numeric, intervals = [], [], [], [], []
    for stage_no, stage in enumerate(["early", "middle", "late"]):
        mask = subset.obs["stage"] == stage
        values = expression[mask]
        assert len(values) == stage_counts.loc[stage, "retained"]
        for cell_type in ["motor", "precursor"]:
            selected = expression[mask & (subset.obs["cell_type"] == cell_type), 2]
            assert len(selected) / len(values) == expected_mix[(stage, cell_type)]
            strata.append([stage, cell_type, float(selected.mean())])
        for i, gene in enumerate(subset.var_names):
            vector = values[:, i]
            mean = float(vector.mean())
            fraction = float((vector > 0).mean())
            low, high = float(vector.min()), float(vector.max())
            dots.append([gene, stage, fraction, mean])
            heat.append([gene, stage, mean])
            categorical.append([stage, gene, mean, low, high])
            numeric.append([stage_no / 2, gene, mean, low, high])
            if gene == "Chat":
                intervals.append([stage, mean, low, high])
    emit(
        "dot",
        "dotplot",
        "Marker detection and expression",
        {
            "x": "Stage",
            "y": "Gene",
            "color": "Mean expression",
            "size": "Positive fraction",
        },
        ["gene", "group", "fraction", "mean"],
        dots,
        subset.n_obs,
    )
    emit(
        "heat",
        "heatmap",
        "Marker expression by stage",
        {"x": "Stage", "y": "Gene", "color": "Mean expression"},
        ["gene", "group", "value"],
        heat,
        subset.n_obs,
    )
    for name, coordinate, title, values in [
        ("stages", "stage", "Marker trajectories by stage", categorical),
        ("numeric", "pseudotime", "Marker profiles along the simulated axis", numeric),
    ]:
        emit(
            name,
            "line",
            title,
            {"x": coordinate.title(), "y": "Mean expression"},
            [coordinate, "series", "value", "lower", "upper"],
            values,
            subset.n_obs,
        )
    emit(
        "interval",
        "interval",
        "Chat expression ranges",
        {"x": "Mean and observed range", "y": "Stage"},
        ["label", "estimate", "lower", "upper"],
        intervals,
        subset.n_obs,
    )
    coordinates = expression[:, :2].astype(float).tolist()
    for name, chart, color, title, colors in [
        (
            "discrete",
            "scatter",
            "group",
            "Marker coordinates by cell type",
            subset.obs["cell_type"].tolist(),
        ),
        (
            "continuous",
            "scattergl",
            "expression",
            "Chat on marker coordinates",
            expression[:, 2].astype(float).tolist(),
        ),
    ]:
        emit(
            name,
            chart,
            title,
            {"x": "Mnx1 expression", "y": "Isl1 expression"},
            ["x", "y", color],
            [[*xy, val] for xy, val in zip(coordinates, colors, strict=True)],
            subset.n_obs,
            color_encoding=color,
        )
    pd.DataFrame(strata, columns=["stage", "cell_type", "chat_mean"]).to_parquet(
        "/outputs/stratified.parquet", index=False
    )


QC_CHARTS = ("composition", "box", "violin", "retention", "counts")
MARKER_CHARTS = (
    "dot",
    "heat",
    "stages",
    "numeric",
    "interval",
    "discrete",
    "continuous",
)


def program(step, image_id: str) -> dict:
    ports = QC_CHARTS if step is qc else MARKER_CHARTS
    invoke = (
        'qc(ad.read_h5ad(bindings["cohort"]["path"]))'
        if step is qc
        else 'markers(ad.read_h5ad(bindings["filtered"]["path"]), '
        'pd.read_parquet(bindings["counts"]["path"]).set_index("stage"), '
        'json.loads(Path(bindings["mix"]["path"]).read_text()))'
    )
    code = "\n".join(
        [
            "import json\nfrom pathlib import Path",
            "import anndata as ad\nimport numpy as np\nimport pandas as pd",
            inspect.getsource(emit),
            inspect.getsource(step),
            'bindings = json.loads(Path("/inputs/bindings.json").read_text())',
            invoke,
        ]
    )
    outputs = [
        {"path": f"{port}_sidecar.json", "kind": "plot_sidecar"} for port in ports
    ]
    if step is qc:
        outputs.append(
            {"path": "filtered.h5ad", "representation_class": "size_factor_normalized"}
        )
    outputs.append(
        {"path": "stage_counts.parquet" if step is qc else "stratified.parquet"}
    )
    return {
        "base_image_id": image_id,
        "language": "python",
        "source_code": code,
        "expected_outputs": outputs,
    }
