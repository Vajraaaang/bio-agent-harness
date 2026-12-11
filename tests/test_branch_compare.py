"""Focused unit, edge-case, and Parquet query/plot round-trip tests for G6 branch_compare."""

from __future__ import annotations

import re
import warnings
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.branch_compare import (
    BranchComparisonInput,
    BranchRunCandidate,
    build_long_feature_table,
    compare_branches,
    resolve_result_table_columns,
    select_comparable_branch_runs,
    summarize_branch_probes,
)
from devharness.bio.multiplicity import validate_dataframe_integrity
from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import EpistemicPlotHeader, PlotSpecV2
from devharness.bio.viz.plotly_builder import build_plotly_figure
from devharness.custody.canonical import canonical_json_bytes, sha256_file
from devharness.interfaces.mcp_query import query_result_table

_SAFE_COL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PII_NORMALIZED = frozenset(
    {
        "donor",
        "donors",
        "donorid",
        "patient",
        "subject",
        "sample",
        "samples",
        "specimen",
        "mrn",
        "biologicalunitid",
        "biologicalunitids",
    }
)


def _de_table(
    genes: list[str],
    effects: list[float],
    p_vals: list[float],
    q_vals: list[float],
    statuses: list[str] | None = None,
) -> pd.DataFrame:
    data: dict[str, object] = {
        "feature_id": genes,
        "effect": effects,
        "p_value": p_vals,
        "q_value": q_vals,
    }
    if statuses is not None:
        data["status"] = statuses
    return pd.DataFrame(data)


def test_resolve_columns_all_kernels_and_aliases() -> None:
    cases = [
        (
            pd.DataFrame(
                {
                    "feature_id": ["G1"],
                    "effect": [1.0],
                    "p_value": [0.01],
                    "q_value": [0.02],
                    "status": ["estimated"],
                }
            ),
            "feature_id",
            False,
            "effect",
        ),
        (
            pd.DataFrame(
                {
                    "feature_id": ["G1"],
                    "pooled_effect": [0.5],
                    "p_value": [0.05],
                    "q_value": [0.1],
                    "status": ["estimated"],
                }
            ),
            "feature_id",
            False,
            "pooled_effect",
        ),
        (
            pd.DataFrame(
                {
                    "feature_id": ["G1"],
                    "moran_i": [0.4],
                    "p_value": [0.01],
                    "q_value": [0.03],
                    "status": ["estimated"],
                }
            ),
            "feature_id",
            False,
            "moran_i",
        ),
        (
            pd.DataFrame(
                {
                    "domain": ["D1"],
                    "clr_effect": [-0.3],
                    "p_value": [0.02],
                    "q_value": [0.04],
                    "status": ["estimated"],
                }
            ),
            "domain",
            False,
            "clr_effect",
        ),
        (
            pd.DataFrame(
                {
                    "cluster": ["C1"],
                    "effect": [0.8],
                    "p_value": [0.01],
                    "q_value": [0.02],
                    "status": ["estimated"],
                }
            ),
            "cluster",
            False,
            "effect",
        ),
        (
            pd.DataFrame(
                {
                    "sender": ["A"],
                    "receiver": ["B"],
                    "ligand": ["L1"],
                    "receptor": ["R1"],
                    "effect": [0.6],
                    "p_value": [0.01],
                    "q_value": [0.05],
                }
            ),
            "sender->receiver:ligand|receptor",
            True,
            "effect",
        ),
        (
            pd.DataFrame(
                {"source": ["TF1"], "activity_score": [2.1], "p_value": [0.001], "q_value": [0.01]}
            ),
            "source",
            False,
            "activity_score",
        ),
        (
            pd.DataFrame({"Gene": ["G1"], "logFC": [1.2], "PValue": [0.01], "padj": [0.05]}),
            "Gene",
            False,
            "logFC",
        ),
    ]
    for df, exp_fid, exp_ccc, exp_eff in cases:
        res = resolve_result_table_columns(df)
        assert res.feature_id_column == exp_fid
        assert res.is_composite_ccc is exp_ccc
        assert res.effect_column == exp_eff

    with pytest.raises(ValueError):
        resolve_result_table_columns(pd.DataFrame({"foo": ["x"], "bar": [1.0]}))


def test_pairwise_metrics_symmetry_and_multibranch() -> None:
    genes_a = ["G1", "G2", "G3", "G4", "G5", "G6"]
    genes_b = ["G2", "G3", "G4", "G5", "G6", "G7"]
    genes_c = ["G1", "G3", "G4", "G5", "G6"]

    df_a = _de_table(
        genes_a,
        [2.0, 1.5, 1.0, -1.2, -2.0, 0.5],
        [1e-4, 2e-4, 1e-3, 5e-3, 1e-5, 0.2],
        [5e-4, 8e-4, 2e-3, 0.01, 1e-4, 0.3],
    )
    df_b = _de_table(
        genes_b,
        [1.8, 0.9, -1.4, -2.2, 0.6, 3.0],
        [2e-4, 2e-3, 6e-3, 1e-5, 0.25, 1e-6],
        [7e-4, 4e-3, 0.012, 1e-4, 0.4, 1e-5],
    )
    df_c = _de_table(
        genes_c,
        [2.1, -0.8, 1.1, -1.9, 0.4],
        [1e-4, 0.01, 0.02, 2e-4, 0.3],
        [6e-4, 0.02, 0.03, 9e-4, 0.4],
    )

    inp_a = BranchComparisonInput(
        branch_id="b_a",
        run_id="r1",
        table=df_a,
        kernel_id="bulk_de",
        measurement_class="raw_counts",
    )
    inp_b = BranchComparisonInput(
        branch_id="b_b",
        run_id="r2",
        table=df_b,
        kernel_id="bulk_de",
        measurement_class="raw_counts",
    )
    inp_c = BranchComparisonInput(
        branch_id="b_c",
        run_id="r3",
        table=df_c,
        kernel_id="bulk_de",
        measurement_class="raw_counts",
    )

    ab = compare_branches([inp_a, inp_b], top_k=3)
    ba = compare_branches([inp_b, inp_a], top_k=3)
    p_ab, p_ba = ab.summary.pairwise[0], ba.summary.pairwise[0]
    assert p_ab.n_shared == p_ba.n_shared == 5
    assert p_ab.pearson_r == pytest.approx(p_ba.pearson_r or 0.0, abs=1e-12)
    assert p_ab.spearman_rho == pytest.approx(p_ba.spearman_rho or 0.0, abs=1e-12)
    assert p_ab.sign_concordance == pytest.approx(1.0)
    assert p_ab.top_k_jaccard == pytest.approx(p_ba.top_k_jaccard or 0.0)
    assert p_ab.fdr_hit_jaccard == pytest.approx(1.0)
    assert p_ab.hit_sign_concordance == pytest.approx(1.0)

    tri = compare_branches([inp_a, inp_b, inp_c], top_k=2)
    assert tri.summary.n_branches == 3
    assert len(tri.summary.pairwise) == 3
    assert tri.summary.common_all_features_count == 4  # G3, G4, G5, G6
    assert tri.summary.global_sign_evaluated_count == 4
    assert tri.summary.global_all_sign_concordance == pytest.approx(
        0.5
    )  # G5, G6 agree across all 3
    assert (
        tri.summary.matrices["pearson_r"]["b1"]["b2"]
        == tri.summary.matrices["pearson_r"]["b2"]["b1"]
    )
    assert tri.summary.matrices["pearson_r"]["b1"]["b1"] == pytest.approx(1.0)


def test_edge_cases_finite_json_and_zero_warnings() -> None:
    df_disjoint_a = _de_table(["A1", "A2"], [1.0, -1.0], [0.01, 0.02], [0.02, 0.03])
    df_disjoint_b = _de_table(["B1", "B2"], [1.0, -1.0], [0.01, 0.02], [0.02, 0.03])
    res_disjoint = compare_branches(
        [
            BranchComparisonInput(
                branch_id="b1", run_id="r1", table=df_disjoint_a, kernel_id="bulk_de"
            ),
            BranchComparisonInput(
                branch_id="b2", run_id="r2", table=df_disjoint_b, kernel_id="bulk_de"
            ),
        ]
    )
    assert res_disjoint.summary.pairwise[0].comparable is False
    assert "disjoint_feature_universes" in res_disjoint.summary.pairwise[0].diagnostics
    assert "empty_global_feature_intersection" in res_disjoint.summary.warnings

    # Constant vector + near-zero tol + n_shared=2 + missing q_value + filtered/failed rows + CCC
    df_const = pd.DataFrame(
        {
            "sender": ["T", "T", "T"],
            "receiver": ["M", "M", "B"],
            "ligand": ["L1", "L2", "L3"],
            "receptor": ["R1", "R2", "R3"],
            "effect": [1.0, 1.0, 99.0],
            "status": ["estimated", "estimated", "filtered"],
        }
    )
    df_two = pd.DataFrame(
        {
            "sender": ["T", "T"],
            "receiver": ["M", "M"],
            "ligand": ["L1", "L2"],
            "receptor": ["R1", "R2"],
            "effect": [0.5, -0.5],
        }
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        res_const = compare_branches(
            [
                BranchComparisonInput(
                    branch_id="b1",
                    run_id="r1",
                    table=df_const,
                    branch_status="retired",
                    kernel_id="scrna_ccc",
                    probes={"FP-LODO": {"probe": "FP-LODO", "status": "passed", "holds": []}},
                ),
                BranchComparisonInput(
                    branch_id="b2",
                    run_id="r2",
                    table=df_two,
                    kernel_id="pathways_ulm",
                    probes={
                        "FP-NULL": {
                            "probe": "FP-NULL",
                            "status": "failed",
                            "holds": ["null_inflated"],
                        }
                    },
                ),
            ],
            top_k=50,
            zero_effect_tol=0.6,
        )
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]
    pair = res_const.summary.pairwise[0]
    assert pair.pearson_r is None and pair.spearman_rho is None
    assert "constant_effect_vector_a" in pair.diagnostics
    assert pair.effective_top_k == 1
    assert "top_k_capped_for_non_degenerate_jaccard" in pair.diagnostics
    assert pair.n_sign_evaluated == 0
    assert "includes_retired_branch" in res_const.summary.warnings
    assert "heterogeneous_kernel_comparison" in res_const.summary.warnings
    assert res_const.summary.clinical_release_allowed is False
    raw = canonical_json_bytes(res_const.to_json_dict()).decode("utf-8")
    assert '"clinical_release_allowed":false' in raw
    for key in res_const.to_json_dict():
        assert re.sub(r"[^a-z0-9]", "", key.lower()) not in _PII_NORMALIZED

    # n_shared == 2 non-constant -> p-values omitted cleanly
    df_2a = _de_table(["G1", "G2"], [1.0, -2.0], [0.01, 0.02], [0.02, 0.04])
    df_2b = _de_table(["G1", "G2"], [2.0, -1.0], [0.02, 0.03], [0.03, 0.05])
    res_2 = compare_branches(
        [
            BranchComparisonInput(branch_id="a", run_id="r1", table=df_2a, kernel_id="bulk_de"),
            BranchComparisonInput(branch_id="b", run_id="r2", table=df_2b, kernel_id="bulk_de"),
        ]
    )
    assert res_2.summary.pairwise[0].pearson_r == pytest.approx(1.0)
    assert res_2.summary.pairwise[0].pearson_p_value is None
    assert "small_shared_universe_p_unavailable" in res_2.summary.pairwise[0].diagnostics

    probe_inc = summarize_branch_probes({"FP-LODO": {"status": "inconclusive", "holds": []}})
    assert probe_inc.status == "inconclusive"


def test_input_validation_rejects_bad_tables_and_bounds() -> None:
    good = _de_table(["G1", "G2"], [1.0, -1.0], [0.01, 0.02], [0.02, 0.04])
    dup = _de_table(["G1", "G1"], [1.0, -1.0], [0.01, 0.02], [0.02, 0.04])
    inf_df = _de_table(["G1", "G2"], [float("inf"), -1.0], [0.01, 0.02], [0.02, 0.04])
    bad_pq = _de_table(["G1", "G2"], [1.0, -1.0], [0.2, 0.02], [0.05, 0.04])

    for bad in (dup, inf_df, bad_pq):
        with pytest.raises(ValueError):
            compare_branches(
                [
                    BranchComparisonInput(branch_id="a", run_id="r1", table=good),
                    BranchComparisonInput(branch_id="b", run_id="r2", table=bad),
                ]
            )
    with pytest.raises(ValueError):
        compare_branches([BranchComparisonInput(branch_id="a", run_id="r1", table=good)])


def test_select_comparable_branch_runs() -> None:
    cands = [
        BranchRunCandidate(
            branch_id="main",
            run_id="r_prep",
            kernel_id="matrix_audit",
            run_status="completed",
            table_id="t0",
            event_seq=1,
        ),
        BranchRunCandidate(
            branch_id="main",
            run_id="r_main_de",
            kernel_id="bulk_de",
            run_status="completed",
            table_id="t1",
            event_seq=2,
        ),
        BranchRunCandidate(
            branch_id="b1",
            run_id="r_b1_de",
            kernel_id="bulk_de",
            run_status="completed",
            table_id="t2",
            event_seq=3,
        ),
        BranchRunCandidate(
            branch_id="b1",
            run_id="r_b1_pw",
            kernel_id="pathways_ulm",
            run_status="completed",
            table_id="t3",
            event_seq=4,
        ),
        BranchRunCandidate(
            branch_id="b2",
            run_id="r_b2_de",
            kernel_id="bulk_de",
            run_status="completed",
            table_id="t4",
            event_seq=5,
            branch_status="retired",
        ),
        BranchRunCandidate(
            branch_id="b_empty",
            run_id="r_cs",
            kernel_id="scrna_nb_countsplit",
            run_status="completed",
            table_id="t5",
            event_seq=6,
        ),
    ]
    # Shared-kernel preference picks bulk_de on both b1 and b2 despite b1's later pathways_ulm
    selected = select_comparable_branch_runs(cands, compare_branch_ids=["b1", "b2"])
    assert [c.run_id for c in selected] == ["r_b1_de", "r_b2_de"]

    # Explicit run_ids work across active/retired/prep and raise KeyError on unknown
    explicit = select_comparable_branch_runs(cands, run_ids=["r_b1_pw", "r_b2_de"])
    assert [c.run_id for c in explicit] == ["r_b1_pw", "r_b2_de"]
    with pytest.raises(KeyError):
        select_comparable_branch_runs(cands, run_ids=["r_b1_de", "missing_run"])
    with pytest.raises(ValueError):
        select_comparable_branch_runs(cands, compare_branch_ids=["b1", "b_empty"])


def test_query_table_and_plot_render_parquet_roundtrip(tmp_path: Path) -> None:
    df_a = _de_table(["G1", "G2", "G3"], [2.0, -1.5, 0.3], [1e-4, 2e-3, 0.4], [5e-4, 0.01, 0.6])
    df_b = _de_table(["G1", "G2", "G3"], [1.8, 1.2, 0.25], [2e-4, 0.01, 0.5], [1e-3, 0.02, 0.7])
    res = compare_branches(
        [
            BranchComparisonInput(
                branch_id="branch-alpha", run_id="r1", table=df_a, kernel_id="bulk_de"
            ),
            BranchComparisonInput(
                branch_id="branch:beta", run_id="r2", table=df_b, kernel_id="bulk_de"
            ),
        ],
        top_k=2,
    )
    long_df = build_long_feature_table(res)

    for df in (res.feature_table, res.pairwise_table, long_df):
        assert all(_SAFE_COL_RE.fullmatch(str(c)) for c in df.columns)
        validate_dataframe_integrity(df)

    ft_path = tmp_path / "feature_table.parquet"
    pw_path = tmp_path / "pairwise_table.parquet"
    long_path = tmp_path / "long_table.parquet"
    pq.write_table(pa.Table.from_pandas(res.feature_table, preserve_index=False), ft_path)
    pq.write_table(pa.Table.from_pandas(res.pairwise_table, preserve_index=False), pw_path)
    pq.write_table(pa.Table.from_pandas(long_df, preserve_index=False), long_path)

    q_res = query_result_table(
        ft_path, search="G", order_by="max_abs_effect_diff", descending=True, max_q=0.05
    )
    assert q_res["matched_rows"] == 2
    assert q_res["rows"][0]["feature_id"] == "G2"
    assert query_result_table(pw_path)["returned_rows"] == 1

    header = EpistemicPlotHeader(
        evidence_level="L1",
        epistemic_status="exploratory",
        biological_unit_count=4,
        observation_count=8,
        tested_universe_size=3,
    )
    scatter_spec = PlotSpecV2(
        plot_id="cmp_scatter",
        title="Branch Effect Scatter",
        chart_type="scatter",
        data_artifact_sha256=sha256_file(ft_path),
        x_field="effect_b1",
        y_field="effect_b2",
        color_field="sign_concordant",
        feature_field="feature_id",
        hover_fields=("feature_id", "max_abs_effect_diff", "rank_b1", "rank_b2"),
        epistemic_header=header,
    )
    assert build_plotly_figure(scatter_spec, res.feature_table)["data"]
    scatter_out = export_publication_figure(
        scatter_spec, output_path=tmp_path / "scatter.png", fmt="png", data=ft_path
    )
    assert Path(scatter_out["output_path"]).exists()

    bar_spec = PlotSpecV2(
        plot_id="cmp_bar",
        title="Pairwise Concordance",
        chart_type="grouped_bar",
        data_artifact_sha256=sha256_file(pw_path),
        x_field="pair_id",
        y_field="pearson_r",
        epistemic_header=header,
    )
    assert build_plotly_figure(bar_spec, res.pairwise_table)["data"]

    hm_spec = PlotSpecV2(
        plot_id="cmp_heatmap",
        title="Branch Effect Heatmap",
        chart_type="heatmap",
        data_artifact_sha256=sha256_file(long_path),
        feature_field="feature_id",
        group_field="branch_slot",
        color_field="effect",
        epistemic_header=header,
    )
    assert build_plotly_figure(hm_spec, long_df)["data"]
    hm_out = export_publication_figure(
        hm_spec, output_path=tmp_path / "heatmap.png", fmt="png", data=long_path
    )
    assert Path(hm_out["output_path"]).exists()

    # 0-row disjoint feature_table Parquet round-trip
    empty_res = compare_branches(
        [
            BranchComparisonInput(
                branch_id="b1", run_id="r1", table=_de_table(["X"], [1.0], [0.01], [0.02])
            ),
            BranchComparisonInput(
                branch_id="b2", run_id="r2", table=_de_table(["Y"], [1.0], [0.01], [0.02])
            ),
        ]
    )
    empty_pq = tmp_path / "empty_ft.parquet"
    pq.write_table(pa.Table.from_pandas(empty_res.feature_table, preserve_index=False), empty_pq)
    validate_dataframe_integrity(pq.read_table(empty_pq).to_pandas())
    assert query_result_table(empty_pq)["total_rows"] == 0
    assert build_long_feature_table(empty_res).empty
