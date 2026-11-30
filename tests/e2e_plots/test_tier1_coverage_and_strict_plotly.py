"""Tier 1 E2E tests: Domain & 59-kernel coverage, catalog integrity, strict-Plotly v4.3.0, and ledger binding.

Opaque-box assertions derived strictly from PROJECT.md, TEST_INFRA.md,
ORIGINAL_REQUEST.md, and AGENTS.md. Pre-M1..M4 gaps fail strictly without
xfail/skip.
"""
from __future__ import annotations

import json
import re

import pytest

from devbench.analysis import (
    figure_catalog,
    scientific_plot_suite,
    scientific_plot_verification,
)
from devbench.analysis.scientific_plot_contract import validate_workspace
from devbench.mcp import registry as mcp_registry
from devbench.mcp import runtime as mcp_runtime
from devbench.mcp.registry import catalog as mcp_registry_catalog
from devbench.platform import workbench_plotly, workbench_receipt_plots
from devbench.platform.rna_execution_coverage import COMMITTED_TIER1_CATALOGUE
from tests.e2e_plots.fixture_data import (
    ALL_DOMAIN_AXES,
    ASSETS_DIR,
    CANONICAL_59_KERNELS,
    FORBIDDEN_PLOTLY_TRACES,
    REPO_ROOT,
    STRICT_PLOTLY_V430_TRACES,
    build_domain_plot_packets,
    build_plotly_test_specs,
    build_scientific_workspace_fixture,
    extract_strict_plotly_bundle_info,
)

# ---------------------------------------------------------------------------
# 1. Domain (A0-A3, B1-B12, C1-C2, B_OPEN) & 59-Kernel Coverage
# ---------------------------------------------------------------------------


def test_canonical_59_kernels_match_committed_and_mcp_registry():
    """All 59 Tier 1 curated kernels match COMMITTED_TIER1_CATALOGUE and mcp.registry.catalog() 1:1."""
    reg = mcp_registry_catalog()
    assert len(CANONICAL_59_KERNELS) == 59
    assert set(CANONICAL_59_KERNELS) == set(COMMITTED_TIER1_CATALOGUE)
    assert set(CANONICAL_59_KERNELS) == set(reg)
    for kernel_id, expected_axes in CANONICAL_59_KERNELS.items():
        assert tuple(reg[kernel_id].axes) == expected_axes, (
            f"Axis mismatch for kernel {kernel_id}: expected {expected_axes}, got {reg[kernel_id].axes}"
        )


def test_all_domain_axes_have_registered_and_wired_plot_capabilities():
    """Every domain axis A0-A3, B1-B12, C1-C2, and B_OPEN maps to wired capabilities in scientific_plot_suite."""
    registered_ids = {item["id"] for item in scientific_plot_suite.capability_catalog()}
    packets = build_domain_plot_packets()
    assert set(packets) == set(ALL_DOMAIN_AXES)

    domain_aliases = {
        "B9": {"ccc_dotplot", "ccc_network", "scrna_ccc_liana"},
        "B12": {
            "prediction_roc_pr",
            "prediction_calibration",
            "survival_kaplan_meier",
            "phenotype_prediction",
            "roc_pr_calibration",
            "kaplan_meier",
        },
        "C1": {"meta_forest", "meta_funnel", "meta_loso", "cohort_meta"},
    }

    missing_by_domain: dict[str, list[str]] = {}
    for domain in ALL_DOMAIN_AXES:
        pkt = packets[domain]
        assert pkt["format"] == "devbench.scientific-plot-input/1"
        assert pkt["plots"], f"Domain {domain} has no plot requests"
        if domain in domain_aliases:
            if not (domain_aliases[domain] & registered_ids):
                missing_by_domain[domain] = sorted(domain_aliases[domain])
                continue
        missing = [req["capability"] for req in pkt["plots"] if req["capability"] not in registered_ids]
        if missing:
            missing_by_domain[domain] = missing

    assert not missing_by_domain, (
        f"Domains missing wired plot capabilities in scientific_plot_suite: {missing_by_domain}"
    )

    source = {"sha256": "a" * 64, "run_id": "tier1-domain-coverage", "kind": "synthetic"}
    for domain in ALL_DOMAIN_AXES:
        ws = scientific_plot_suite.prepare_scientific_plot_workspace(packets[domain], source=source)
        validate_workspace(ws)
        assert ws["panels"], f"Domain {domain} produced zero panels"


def test_figure_catalog_g01_to_g22_and_g19_to_g22_not_unavailable():
    """All 22 canonical families G01-G22 exist and G19-G22 are NOT marked 'unavailable'."""
    families = figure_catalog.figure_catalog()
    by_id = {fam["id"]: fam for fam in families}
    expected_ids = {f"G{i:02d}" for i in range(1, 23)}
    assert set(by_id) == expected_ids

    for gid in ("G19", "G20", "G21", "G22"):
        fam = by_id[gid]
        assert fam["legacy_producer_status"] != "unavailable", (
            f"{gid} legacy_producer_status is still 'unavailable' in figure_catalog"
        )
        assert fam["producer_status"] != "unavailable", (
            f"{gid} producer_status is 'unavailable' in figure_catalog"
        )
        assert fam["renderer_status"] == "implemented", (
            f"{gid} renderer_status must be 'implemented', got {fam['renderer_status']}"
        )
        assert fam["supported_subtypes"], f"{gid} must expose implemented supported_subtypes"


def test_all_59_tier1_kernels_support_plot_sidecar_in_mcp_registry(monkeypatch):
    """Every Tier 1 plot-producing kernel exposes supports_plot_sidecar=True in list_kernels_and_methods."""
    from types import SimpleNamespace

    ctx = SimpleNamespace(plugin=SimpleNamespace(mounted_image_id=None))
    monkeypatch.setattr(mcp_registry, "workspace_kernels", lambda *_: {})
    monkeypatch.setattr(mcp_runtime, "available_images", lambda _, **kwargs: [])
    listed = mcp_registry.list_kernels_and_methods(ctx, {"lane": "tier1_curated"})
    by_id = {row["kernel_id"]: row for row in listed["kernels"]}
    assert set(by_id) == set(CANONICAL_59_KERNELS)
    unsupported = [kid for kid in sorted(CANONICAL_59_KERNELS) if not by_id[kid].get("supports_plot_sidecar")]
    assert not unsupported, (
        f"Tier 1 kernels missing supports_plot_sidecar=True in mcp.registry: {unsupported}"
    )


def test_scientific_plot_sources_supports_extended_domain_projections():
    """scientific_plot_sources supports projecting saved outputs for newly wired domains (B9, B12, C1, plot_sidecar)."""
    from devbench.analysis import scientific_plot_sources

    packets = build_domain_plot_packets()
    registered_ids = {row["id"] for row in scientific_plot_suite.capability_catalog()}
    for domain in ("B9", "B12", "C1"):
        cap = packets[domain]["plots"][0]["capability"]
        assert cap in registered_ids, (
            f"Domain {domain} capability {cap!r} is not yet in scientific_plot_suite"
        )
        projected = scientific_plot_sources.prepare_plot_input_from_saved(packets[domain])
        assert projected["format"] == "devbench.scientific-plot-input/1"
        saved_caps = scientific_plot_sources.saved_plot_capabilities(packets[domain])
        assert cap in saved_caps, (
            f"scientific_plot_sources.saved_plot_capabilities did not project {cap!r} for {domain}"
        )

    # Check plot_sidecar projection support in scientific_plot_sources
    sidecar_doc = {
        "format": "devbench.plot-sidecar/1",
        "plot_kind": "bulk_volcano",
        "axis_labels": {"x": "log2FC", "y": "-log10(q)"},
        "transformations": ["DESeq2 RLE"],
        "sample_count": 6,
        "donor_count": 6,
        "columns": ["gene_symbol", "log2fc", "q_value"],
        "rows": [["GENE1", 1.5, 0.01], ["GENE2", -1.2, 0.03]],
    }
    caps = scientific_plot_sources.saved_plot_capabilities(sidecar_doc)
    assert caps, "scientific_plot_sources must support projecting plot_sidecar payloads"
    sidecar_packet = scientific_plot_sources.prepare_plot_input_from_saved(sidecar_doc)
    assert sidecar_packet["format"] == "devbench.scientific-plot-input/1"
    assert sidecar_packet["plots"]


# ---------------------------------------------------------------------------
# 2. Strict Plotly v4.3.0 Bundle & Trace Compatibility
# ---------------------------------------------------------------------------


def test_strict_plotly_bundle_exact_version_sha_and_47_traces():
    """plotly-strict.min.js.gz is exact v4.3.0 with matching SHA-256 and 47 compiled trace modules."""
    info = extract_strict_plotly_bundle_info()
    assert info["version"] == "4.3.0"
    assert info["byte_length"] == 5_185_335
    assert info["sha256"] == "df71db19347acf7e283ced77d1c54d06f1f9583219952319d8a6fd749e3b3927"
    assert len(info["trace_modules"]) == 47
    assert tuple(info["trace_modules"]) == STRICT_PLOTLY_V430_TRACES
    for forbidden in FORBIDDEN_PLOTLY_TRACES:
        assert forbidden not in info["trace_modules"]

    bundle_bytes = workbench_plotly._plotly_bundle()
    assert len(bundle_bytes) == info["byte_length"]


def test_no_forbidden_plotly_traces_in_python_or_js_emitters():
    """No production Python or JS emitter emits or permits removed Plotly v3/v4 trace types."""
    search_roots = [
        REPO_ROOT / "src" / "devbench" / "platform",
        REPO_ROOT / "src" / "devbench" / "analysis",
    ]
    offenders = []
    for root in search_roots:
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".js", ".html"}:
                continue
            if path.name == "plotly-strict.min.js.gz":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for trace_name in FORBIDDEN_PLOTLY_TRACES:
                if re.search(rf"""['"]{re.escape(trace_name)}['"]""", text):
                    offenders.append((str(path.relative_to(REPO_ROOT)), trace_name))
    assert not offenders, f"Forbidden Plotly trace types referenced in production code: {offenders}"


def test_emitted_plotly_traces_are_subset_of_v430_47_modules():
    """All trace types emitted by workbench_plotly, workbench_receipt_plots, and html_report are in the 47 v4.3.0 modules."""
    allowed = set(STRICT_PLOTLY_V430_TRACES)

    # Check workbench_plotly motor_umap_figure
    umap_csv = b"stage,state,umap_1,umap_2\ne09,Neuroblast,1.0,-2.0\ne10,Neuron,-1.0,2.0\n"
    umap_fig = workbench_plotly.motor_umap_figure(umap_csv)
    for trace in umap_fig["data"]:
        assert trace.get("type", "scatter") in allowed

    # Check workbench_receipt_plots
    tables = [
        {"caption": "QC retention by group", "columns": ["Group", "Input", "Retained"], "rows": [["A", 10, 8]]},
        {"caption": "Doublet predictions", "columns": ["Capture", "Cells", "Predictions", "Rate"], "rows": [["C1", 100, 5, 0.05]]},
        {"caption": "Expression audit", "columns": ["Metric", "Value"], "rows": [["nonzero_features_median", 1500]]},
        {"caption": "Composition effects", "columns": ["Cell type", "Covariate", "Coefficient"], "rows": [["Tcell", "cond", 0.4]]},
    ]
    for tbl in tables:
        fig = workbench_receipt_plots.receipt_figure(tbl)
        assert fig is not None
        for trace in fig["data"]:
            assert trace.get("type", "scatter") in allowed

    # Check html_report.py static trace declarations (excluding non-trace classes like Figure)
    html_report_src = (REPO_ROOT / "src" / "devbench" / "analysis" / "html_report.py").read_text(encoding="utf-8")
    non_trace_go_classes = {"Figure", "Layout", "FigureWidget"}
    go_matches = [
        match.group(1)
        for match in re.finditer(r"go\.([A-Za-z0-9_]+)\b", html_report_src)
        if match.group(1) not in non_trace_go_classes
    ]
    assert go_matches, "Expected at least one go.<Trace> declaration in html_report.py"
    for trace_cls in go_matches:
        assert trace_cls.lower() in allowed, f"Unsupported strict-Plotly trace go.{trace_cls} in html_report.py"
        assert trace_cls.lower() not in FORBIDDEN_PLOTLY_TRACES


def test_validated_plotly_figure_admits_modern_2d_and_statistical_traces():
    """workbench_plotly.validated_plotly_figure accepts all modern 2D/statistical v4.3.0 trace specs."""
    specs = build_plotly_test_specs()
    failures: dict[str, str] = {}
    for name, spec in specs.items():
        payload = json.dumps(spec, allow_nan=False).encode("utf-8")
        try:
            validated = workbench_plotly.validated_plotly_figure(payload)
            assert validated["data"]
        except ValueError as exc:
            failures[name] = str(exc)

    assert not failures, (
        f"workbench_plotly.validated_plotly_figure rejected valid strict-Plotly v4.3.0 specs: {failures}"
    )


@pytest.mark.parametrize("forbidden_trace", FORBIDDEN_PLOTLY_TRACES)
def test_validated_plotly_figure_rejects_removed_traces(forbidden_trace: str):
    """workbench_plotly.validated_plotly_figure rejects removed Plotly v3/v4 trace types."""
    spec = {
        "data": [{"type": forbidden_trace, "x": [1, 2], "y": [3, 4]}],
        "layout": {"title": {"text": "Forbidden"}},
    }
    with pytest.raises(ValueError):
        workbench_plotly.validated_plotly_figure(json.dumps(spec).encode("utf-8"))


@pytest.mark.parametrize(
    "bad_spec",
    [
        {"data": [{"type": "scatter", "x": [1.0, float("nan")], "y": [2.0, 3.0]}]},
        {"data": [{"type": "scatter", "x": [1.0, 2.0], "y": [float("inf"), 3.0]}]},
        {"data": [{"type": "scatter", "x": [1.0], "y": [2.0], "name": "<script>alert(1)</script>"}]},
        {"data": [{"type": "scatter", "x": ["https://evil.invalid/x"], "y": [2.0]}]},
        {"data": [{"type": "scatter", "x": ["javascript:alert(1)"], "y": [2.0]}]},
    ],
)
def test_validated_plotly_figure_rejects_nonfinite_and_xss_payloads(bad_spec: dict):
    """workbench_plotly.validated_plotly_figure rejects non-finite numbers, XSS labels, and external URLs."""
    with pytest.raises(ValueError):
        workbench_plotly.validated_plotly_figure(json.dumps(bad_spec).encode("utf-8"))


# ---------------------------------------------------------------------------
# 3. Workspace Contract + allow_nan=False + Verification Ledger Binding
# ---------------------------------------------------------------------------


def test_scientific_workspace_fixture_passes_contract_and_strict_finite_json():
    """build_scientific_workspace_fixture produces a valid, strictly finite devbench.scientific-plot-workspace/1."""
    ws = build_scientific_workspace_fixture()
    validate_workspace(ws)
    assert ws["format"] == "devbench.scientific-plot-workspace/1"
    assert len(ws["panels"]) >= 25
    serialized = json.dumps(ws, allow_nan=False, ensure_ascii=False)
    assert "NaN" not in serialized
    assert "Infinity" not in serialized

    ref = figure_catalog.scientific_plot_workspace_ref(ws)
    assert ref["format"] == "devbench.scientific-plot-workspace-ref/1"
    assert re.fullmatch(r"[0-9a-f]{64}", ref["sha256"])


def test_verification_ledger_exists_and_binds_verified_capability_catalog():
    """scientific-plot-verification.json exists and binds cleanly to implementation_identity()."""
    ledger_path = ASSETS_DIR / "scientific-plot-verification.json"
    assert ledger_path.is_file(), f"Missing software verification ledger: {ledger_path}"

    ws = build_scientific_workspace_fixture()
    catalog_doc = scientific_plot_verification.verified_capability_catalog(ws)
    assert catalog_doc["format"] == "devbench.plot-capability-catalog/1"
    assert catalog_doc["scientific_validity_established"] is False
    assert catalog_doc["verification_status"] == "local_software_evidence_bound", (
        f"Expected bound verification ledger, got {catalog_doc['verification_status']}"
    )
    verified = [c for c in catalog_doc["capabilities"] if c["verification_status"] == "verified"]
    assert verified, "Verification ledger bound zero verified capabilities"
