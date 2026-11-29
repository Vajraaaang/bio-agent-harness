"""ADR-40 local-store queries and cohort synthesis through worker entry points."""

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import norm, t

from rna_kernels import meta_analysis as meta
from rna_kernels import soma_intake as soma


def studies():
    result = []
    for i, (name, effect) in enumerate(zip("abc", (1.0, 2.0, -6.0), strict=True)):
        genes = ["G", "zero", "missing"]
        effects = [
            {"gene_id": "G", "effect": effect, "se": 1.0},
            {"gene_id": "zero", "effect": 0.0, "se": 2.0},
        ]
        if i < 2:
            effects.append({"gene_id": "missing", "effect": i + 1.0, "se": 0.5})
        if i == 0:
            genes.append("private_gene")
            effects.append({"gene_id": "private_gene", "effect": 1.0, "se": 0.8})
        result.append(
            {
                "study_id": name,
                "numerator": "case" if i < 2 else "ctrl",
                "denominator": "ctrl" if i < 2 else "case",
                "gene_universe": genes,
                "effects": effects,
                "effect_scale": "log2_fold_change",
            }
        )
    return result


def run_meta(tmp, data, **params):
    path = tmp.resolve() / "studies.json"
    path.write_text(json.dumps({"studies": data}))
    return meta.execute(
        "cohort_meta",
        {"studies": path},
        {
            "numerator": "case",
            "denominator": "ctrl",
            "gene_universe": "shared",
            **params,
        },
        tmp,
    )


def test_hksj_reml_dl_closed_form_loso_and_bh(tmp_path):
    from statsmodels.stats.multitest import multipletests

    res = run_meta(tmp_path, studies())
    rows = {r["gene_id"]: r for r in res["rows"]}
    assert res["polarity_by_study"] == {"a": 1, "b": 1, "c": -1}
    assert set(rows) == {"G", "zero", "missing"}
    assert not res["clinical_release_allowed"]
    for fit in rows["G"]["models"].values():
        # For equal known variances REML and DL equal the excess sample variance.
        assert fit["tau2"] == pytest.approx(6.0)
        assert fit["pooled_effect"] == pytest.approx(3)
        margin = t.ppf(0.975, 2) * np.sqrt(7 / 3)
        assert fit["ci_95"] == pytest.approx([3 - margin, 3 + margin])
        assert fit["Q"] == pytest.approx(14)
        assert fit["Q_p_value"] == pytest.approx(np.exp(-7))
        assert fit["I2_percent"] == pytest.approx(100 * 12 / 14)
        assert fit["direction_concordance"] == 1
    loso = rows["G"]["leave_one_study_out"]
    assert [r["estimates"]["fixed_effect"]["pooled_effect"] for r in loso] == [
        4.0,
        3.5,
        1.5,
    ]
    p = [r["p_value"] for r in res["rows"]]
    assert [r["q_value"] for r in res["rows"]] == pytest.approx(
        multipletests(p, method="fdr_bh")[1]
    )
    assert "unit-scale" in rows["zero"]["models"]["REML"]["warning"]
    assert rows["missing"]["missing_estimates"] == ["c"]
    small = rows["missing"]["models"]["fixed_effect"]
    assert small["pooled_effect"] == pytest.approx(1.5)
    assert small["ci_95"][1] == pytest.approx(1.5 + norm.ppf(0.975) * np.sqrt(1 / 8))
    assert small["warning"]
    json.dumps(res, allow_nan=False)


def test_heterogeneous_se_reml_stationarity_dl_and_loso(tmp_path):
    from statsmodels.stats.meta_analysis import combine_effects

    data = studies()
    extra = dict(
        data[0], study_id="d", effects=[{"gene_id": "G", "effect": 2, "se": 0.7}]
    )
    data.append(extra)
    data[1]["effects"][0]["se"] = 2.3
    data[2]["effects"][0]["se"] = 0.9
    row = run_meta(tmp_path, data, estimator="DL")["rows"][0]
    y, v = np.array([1.0, 2.0, 6.0, 2.0]), np.square([1.0, 2.3, 0.9, 0.7])
    dl = combine_effects(y, v, method_re="chi2", use_t=True)
    fit = row["models"]["DL"]
    assert fit["tau2"] == pytest.approx(dl.tau2)
    assert fit["pooled_effect"] == pytest.approx(dl.mean_effect_re)
    assert fit["ci_95"] == pytest.approx(dl.conf_int(use_t=True)[3])
    reml = row["models"]["REML"]
    w = 1 / (v + reml["tau2"])
    assert sum((w * (y - reml["pooled_effect"])) ** 2) == pytest.approx(
        sum(w) - sum(w**2) / sum(w)
    )
    assert row["selected_model"] == "DL"
    assert row["p_value"] == fit["p_value"]
    assert row["q_value"] == fit["q_value"]
    assert all(
        set(r["estimates"]) == {"REML", "DL"} for r in row["leave_one_study_out"]
    )


def test_union_keeps_unestimable_gene_and_exclusion_reason(tmp_path):
    row = run_meta(tmp_path, studies(), gene_universe="union")["rows"][2]
    assert row["gene_id"] == "private_gene"
    assert row["status"] == "insufficient_studies"
    assert row["p_value"] is None and row["q_value"] is None
    assert row["absent_from_universe"] == ["b", "c"]


@pytest.mark.parametrize(
    "mutator,match",
    [
        (lambda d: d.pop(0) or None, None),  # separately verify k=2 succeeds
        (lambda d: d.clear(), "two independent"),
        (lambda d: d[0].update(study_id="b"), "duplicate study"),
        (lambda d: d[1].update(numerator="elderly"), "contrast identity"),
        (lambda d: d[1].pop("denominator"), "denominator"),
        (lambda d: d[0].update(gene_universe=[]), "gene_universe"),
        (lambda d: d[0].update(effect_scale="odds_ratio"), "effect scale"),
        (lambda d: d[0]["effects"][0].update(se=0), "positive"),
        (lambda d: d[0]["effects"][0].update(p_value=0.01), "inverse-variance"),
        (lambda d: d[1]["effects"][0].update(gene_id="outside"), "gene_id"),
    ],
)
def test_cohort_contract(tmp_path, mutator, match):
    data = studies()
    mutator(data)
    if match:
        with pytest.raises(ValueError, match=match):
            run_meta(tmp_path, data)
    else:
        assert run_meta(tmp_path, data)["rows"][0]["selected_model"] == "fixed_effect"


def test_reject_vote_counting_and_k_one(tmp_path):
    with pytest.raises(ValueError, match="inverse-variance"):
        run_meta(tmp_path, studies(), vote_count=True)
    with pytest.raises(ValueError, match="two independent"):
        run_meta(tmp_path, studies()[:1])


@pytest.fixture
def experiment(tmp_path):
    import anndata
    import pandas as pd
    pytest.importorskip("tiledbsoma")
    import tiledbsoma.io
    from scipy import sparse

    root = tmp_path.resolve() / "experiment"
    data = anndata.AnnData(
        sparse.csr_matrix(np.arange(12).reshape((4, 3))),
        obs=pd.DataFrame({"tissue": ["lung", "liver"] * 2}, index=list("abcd")),
        var=pd.DataFrame({"symbol": ["XX", "YY", "ZZ"]}, index=list("xyz")),
    )
    tiledbsoma.io.from_anndata(
        str(root), data, measurement_name="RNA", use_relative_uri=True
    )
    return root


@pytest.mark.parametrize("fmt", ["h5ad", "zarr"])
def test_real_soma_pushdown_and_export_receipt(experiment, tmp_path, fmt):
    import anndata

    params = {
        "format": fmt,
        "obs_value_filter": "tissue == 'lung'",
        "var_value_filter": "symbol != 'XX'",
        "obs_coords": [0, 1, 2],
        "var_coords": [0, 2],
        "classification": "private",
        "offline_only": True,
        "control_peak_rss_bytes": 100_000_000,
    }
    res = soma.execute(
        "soma_slice", {"experiment": experiment}, params, tmp_path.resolve()
    )
    assert res["predicate"] == {
        "obs": {"value_filter": params["obs_value_filter"], "coords": [0, 1, 2]},
        "var": {"value_filter": params["var_value_filter"], "coords": [0, 2]},
    }
    assert res["soma_uri"] == experiment.as_uri()
    assert (
        res["experiment_version"] == f"tiledb-timestamp-ms:{res['soma_timestamp_ms']}"
    )
    assert res["slice_sha256"] == res["sha256"]
    assert res["rss_peak_bytes"] == res["worker_peak_rss_bytes"] > 0
    assert (res["n_obs"], res["n_vars"]) == (2, 1)
    assert res["worker_peak_rss_bytes"] <= 4 << 30 and res["soma_timestamp_ms"] > 0
    assert res["soma_encoding_version"] and res["soma_package_version"]
    assert not res["clinical_release_allowed"]
    path = tmp_path / res["artifact"]
    if fmt == "h5ad":
        assert hashlib.sha256(path.read_bytes()).hexdigest() == res["sha256"]
        exported = anndata.read_h5ad(path)
    else:
        from devharness_core.provenance import hash_artifact

        assert hash_artifact(path)["sha256"] == res["sha256"]
        exported = anndata.read_zarr(path)
    assert exported.obs.tissue.tolist() == ["lung", "lung"]
    assert exported.var.symbol.tolist() == ["ZZ"]
    np.testing.assert_array_equal(exported.X.toarray(), [[2], [8]])


@pytest.mark.parametrize(
    "extra,reason",
    [
        ({"max_obs": 1}, "dimension bound"),
        ({"max_vars": 1}, "dimension bound"),
        ({"max_entries": 2}, "entry bound"),
        ({"var_value_filter": "symbol == 'absent'"}, "empty axis"),
        ({"control_peak_rss_bytes": (2 << 30) + 1}, "control_peak_rss"),
    ],
)
def test_soma_bounds_without_export(experiment, tmp_path, extra, reason):
    with pytest.raises(ValueError, match=reason):
        soma.execute(
            "soma_slice",
            {"experiment": experiment},
            {"obs_value_filter": "tissue == 'lung'", **extra},
            tmp_path.resolve(),
        )
    assert not (tmp_path / "slice.h5ad").exists()


@pytest.mark.parametrize("scheme", ["s3", "http", "https", "census", "tiledb"])
@pytest.mark.parametrize(
    "classification", ["public", "private", "clinical", "unclassified"]
)
def test_remote_soma_rejected_before_open(scheme, classification, tmp_path):
    with pytest.raises(ValueError, match="^soma_remote_egress_blocked$"):
        soma.execute(
            "soma_slice",
            {"experiment": Path(f"{scheme}://elsewhere/a")},
            {"classification": classification, "obs_coords": [0]},
            tmp_path.resolve(),
        )


def test_indirect_remote_soma_rejected_before_experiment_open(
    experiment, tmp_path, monkeypatch
):
    import tiledb
    import tiledbsoma

    # A typed member can be registered without contacting its URI.
    with tiledb.Group(str(experiment / "ms" / "RNA"), mode="w") as group:
        group.add(
            "s3://forbidden.invalid/never-open", name="external", type=tiledb.Array
        )
    monkeypatch.setattr(
        tiledbsoma.Experiment,
        "open",
        lambda *a, **kw: pytest.fail("opened before URI validation"),
    )
    with pytest.raises(ValueError, match="^soma_remote_egress_blocked$"):
        soma.execute(
            "soma_slice",
            {"experiment": experiment},
            {"classification": "clinical", "obs_coords": [0]},
            tmp_path.resolve(),
        )


def test_meta_receipt_matches_full_output_and_stays_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(meta, "INLINE_LIMIT", 6144)
    data = studies()
    for study in data:
        for i in range(12):
            gene = f"gene{i}"
            study["gene_universe"].append(gene)
            study["effects"].append({"gene_id": gene, "effect": 0.1, "se": 0.9})
    result = run_meta(tmp_path, data)
    content = (tmp_path / result["artifact"]).read_bytes()
    assert result["rows_inline"] is False and result["rows"] == []
    assert result["sha256"] == hashlib.sha256(content).hexdigest()
    assert result["row_counts"] == {"fitted": 15}
    assert all(
        0 <= r["p_value"] <= r["q_value"] <= 1
        for r in map(json.loads, content.splitlines())
    )


def test_soma_symlink_rejected_before_open(tmp_path, monkeypatch):
    alias = tmp_path.resolve() / "pointer"
    alias.symlink_to("s3://forbidden.invalid/store")
    monkeypatch.setattr(
        soma, "_read_slice", lambda *args: pytest.fail("opened an indirect source")
    )
    with pytest.raises(ValueError, match="^soma_remote_egress_blocked$"):
        soma.execute(
            "soma_slice",
            {"experiment": alias / "child"},
            {"classification": "private", "obs_coords": [0]},
            tmp_path.resolve(),
        )


@pytest.mark.parametrize("scale", [None, "odds_ratio", "fold_change", "beta", []])
def test_meta_rejects_even_unanimous_missing_or_unsigned_effect_scale(tmp_path, scale):
    data = studies()
    for study in data:
        if scale is None:
            del study["effect_scale"]
        else:
            study["effect_scale"] = scale
    with pytest.raises(ValueError, match="signed additive effect scale"):
        run_meta(tmp_path, data)
    assert not (tmp_path / "cohort-meta.jsonl").exists()


def test_meta_common_units_for_dimensional_effect_scale(tmp_path):
    data = studies()
    for study in data:
        study.update(effect_scale="mean_difference", effect_unit="mg/mL")
    data[0]["effect_unit"] = "ug/mL"
    with pytest.raises(ValueError, match="common effect scale and unit"):
        run_meta(tmp_path, data)
    data[0]["effect_unit"] = "mg/mL"
    result = run_meta(tmp_path, data)
    assert (
        result["effect_scale"] == "mean_difference" and result["effect_unit"] == "mg/mL"
    )
    assert result["rows"][0]["pooled_effect"] == pytest.approx(3)


def test_soma_reports_original_uri_without_dereference(
    experiment, tmp_path, monkeypatch
):
    original = Path("/operator/staged input.soma")
    original_symlink_check = Path.is_symlink

    def guard(path):
        if str(path).startswith("/operator"):
            pytest.fail("worker consulted the original host path")
        return original_symlink_check(path)

    monkeypatch.setattr(Path, "is_symlink", guard)
    result = soma.execute(
        "soma_slice",
        {"experiment": experiment},
        {"source_soma_uri": original.as_uri(), "obs_coords": [0]},
        tmp_path.resolve(),
    )
    assert result["soma_uri"] == result["uri"] == original.as_uri()


@pytest.mark.parametrize(
    "uri,reason",
    [
        ("https://example.invalid", "soma_remote_egress_blocked"),
        ("file://remote.invalid/store", "soma_remote_egress_blocked"),
        ("file:////remote/store", "soma_remote_egress_blocked"),
        ("file:///ok/%2e%2e/x", "soma_remote_egress_blocked"),
        ("file:///bad%00", "soma_remote_egress_blocked"),
        ("file:///" + "a" * 17_000, "source_soma_uri size"),
    ],
)
def test_soma_rejects_invalid_original_uri_before_open(
    tmp_path, monkeypatch, uri, reason
):
    monkeypatch.setattr(soma, "_read_slice", lambda *args: pytest.fail("opened store"))
    with pytest.raises(ValueError, match=reason):
        soma.execute(
            "soma_slice",
            {"experiment": tmp_path.resolve() / "mount"},
            {"source_soma_uri": uri, "obs_coords": [0]},
            tmp_path.resolve(),
        )
