"""Bounded per-figure MCP projections and Studio's sidecar identity binding."""

from __future__ import annotations

import base64
import hashlib
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import receipts
from devbench.mcp.schemas import PAYLOAD_BYTES
from devbench.mcp.server import _packet
from devbench.platform import control_plane_studio as studio
from devbench.platform.plugin_jobs import digest


def _receipt(tmp_path, count):
    outputs, pairs, paths = {}, [], {}
    for i in range(count):
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (i, 0, 0)).save(buf, format="PNG")
        raw = buf.getvalue()
        image = {
            "artifact_id": f"figure-{i}",
            "format": "png",
            "kind": "figure",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw),
            "claim_tier": "L1_execution_verified",
            "representation_class": "derived_summary",
        }
        path = tmp_path / f"{i}.png"
        path.write_bytes(raw)
        paths[image["artifact_id"]] = path
        side = {
            **image,
            "artifact_id": f"table-{i}",
            "format": "json",
            "kind": "plot_sidecar",
            "sha256": digest(["side", i]),
        }
        outputs[f"step-{i}.figure"] = image
        outputs[f"step-{i}.sidecar"] = side
        pairs.append({
            "artifact": image,
            "sidecar": side,
            "verification_state": "produced_unverified",
        })
    ctx = SimpleNamespace(artifact=lambda sid, aid, sha, db: {"path": paths[aid]})
    return ctx, {
        "session_id": "a" * 32,
        "outputs": outputs,
        "figure_artifacts": pairs,
        "metrics": {},
        "summary_tables": [],
        "limitations": [],
    }


def _pixel(doc):
    raw = base64.b64decode(doc["figure_preview"].split(",")[1], validate=True)
    with Image.open(io.BytesIO(raw)) as image:
        return image.convert("RGB").getpixel((0, 0))[0]


@pytest.mark.parametrize("count", [3, 40])
def test_each_requested_png_keeps_its_port_under_the_mcp_budget(tmp_path, count):
    ctx, receipt = _receipt(tmp_path, count)
    root = digest(receipt)
    default = receipts._fit_receipt_payload(ctx, None, receipt, {}, root)
    assert receipts._receipt_bytes(default) <= PAYLOAD_BYTES - 128
    assert default.get("figure_count", len(default["figure_artifacts"])) == count
    if count == 3:
        assert default == receipt
    first = receipts._fit_receipt_payload(
        ctx, None, receipt, {"include_figure_preview": True}, root
    )
    assert _pixel(first) == 0
    for i in range(count):
        port = f"step-{i}.figure"
        for selector in ({"figure_port": port}, {"figure_index": i}):
            doc = receipts._fit_receipt_payload(
                ctx, None, receipt, {"include_figure_preview": True, **selector}, root
            )
            assert doc["figure_preview_index"] == i
            assert doc["figure_preview_port"] == port
            assert doc["execution_receipt_sha256"] == root
            assert doc["outputs"][port] == receipt["outputs"][port]
            assert receipts._receipt_bytes(doc) <= PAYLOAD_BYTES - 128
            assert _pixel(doc) == i
            image = _packet(doc).content[1]
            assert image.type == "image" and image.mimeType == "image/png"
            assert image.data == doc["figure_preview"].split(",")[1]
    assert digest(receipt) == root


@pytest.mark.parametrize("args", [
    {"figure_port": "step-0.figure"},
    {"figure_index": 0, "figure_port": "step-0.figure", "include_figure_preview": True},
    {"figure_index": 2, "include_figure_preview": True},
    {"figure_index": False, "include_figure_preview": True},
    {"figure_port": "step-0.sidecar", "include_figure_preview": True},
    {"figure_port": "other-run.figure", "include_figure_preview": True},
])
def test_invalid_selector_cannot_fall_back_to_another_image(tmp_path, args):
    ctx, receipt = _receipt(tmp_path, 2)
    with pytest.raises(OperationBlocked, match="invalid_request"):
        receipts._fit_receipt_payload(ctx, None, receipt, args, digest(receipt))


def test_byte_identical_png_ports_keep_their_own_sidecars(tmp_path):
    ctx, receipt = _receipt(tmp_path, 2)
    raw = (tmp_path / "0.png").read_bytes()
    (tmp_path / "1.png").write_bytes(raw)
    receipt["outputs"]["step-1.figure"].update(
        sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)
    )
    # Force a projection to the selected pair, as with a large graph receipt.
    receipt["summary_tables"] = [{"rows": [["x" * 2000]] * 30}]
    args = {"figure_port": "step-1.figure", "include_figure_preview": True}
    doc = receipts._fit_receipt_payload(ctx, None, receipt, args, digest(receipt))
    assert doc["figure_preview_index"] == 1
    assert doc["figure_preview_port"] == args["figure_port"]
    assert doc["figure_artifacts"][0]["sidecar"] == receipt["outputs"]["step-1.sidecar"]
    assert _pixel(doc) == 0

    # An old indistinguishable port alias can still be inspected by its pair index.
    receipt["outputs"]["step-1.figure"] = receipt["outputs"]["step-0.figure"]
    receipt["figure_artifacts"][1]["artifact"] = receipt["outputs"]["step-0.figure"]
    with pytest.raises(OperationBlocked, match="invalid_request"):
        receipts._fit_receipt_payload(ctx, None, receipt, args, digest(receipt))
    indexed = receipts._fit_receipt_payload(
        ctx, None, receipt, {"figure_index": 1, "include_figure_preview": True},
        digest(receipt),
    )
    assert "figure_preview_port" not in indexed
    assert indexed["figure_artifacts"][0]["sidecar"] == (
        receipt["outputs"]["step-1.sidecar"]
    )


def test_studio_matches_same_named_figures_by_numeric_preview():
    docs = [
        {"title": "QC", "columns": ["group", "value"], "rows": [["A", i]]}
        for i in (1, 2)
    ]
    figures = [
        {"sidecar_doc": doc, "sidecar": {"sha256": digest(doc)}} for doc in docs
    ]
    tables = [
        {"caption": doc["title"], "columns": doc["columns"], "rows": doc["rows"][:]}
        for doc in reversed(docs)
    ]
    receipt = {"summary_tables": tables, "replay_bundle_sha256": "f" * 64}
    slots, fig_to_slot, _ = studio._run_plot_figures(receipt, figures)
    assert fig_to_slot == {0: 1, 1: 0}
    assert [source for _, source in slots] == [digest(doc) for doc in reversed(docs)]
    # A safe truncated table cannot bypass the full sidecar's custody veto.
    docs[1]["rows"].append(["patient_id", 9])
    slots, _, _ = studio._run_plot_figures(receipt, figures)
    assert slots[0][0] is None
    assert slots[1][0] is not None


def test_output_pages_recover_every_chaining_identity(tmp_path):
    ctx, original = _receipt(tmp_path, 40)
    original["outputs"]["filtered_cells"] = {
        **original["outputs"]["step-0.sidecar"], "kind": "expression_matrix",
        "format": "h5ad", "artifact_id": "derived-embedding", "sha256": "b" * 64,
    }
    root = digest(original)
    default = receipts._fit_receipt_payload(ctx, None, original, {}, root)
    assert default["next_output_offset"] == 0
    assert default["output_count"] == len(original["outputs"])
    seen, offset = {}, 0
    while offset is not None:
        args = {"output_offset": offset, "output_limit": 7}
        page = receipts._fit_receipt_payload(ctx, None, original, args, root)
        assert len(page["outputs"]) <= 7
        assert receipts._receipt_bytes(page) <= PAYLOAD_BYTES - 128
        assert not set(seen).intersection(page["outputs"])
        seen.update(page["outputs"])
        offset = page["next_output_offset"]
    assert seen == original["outputs"] and digest(original) == root


@pytest.mark.parametrize("script_first", [True, False])
def test_mixed_graph_checks_each_producers_lane(tmp_path, script_first):
    from devbench.mcp import research_package, review_evidence
    from devbench.platform.plugin_jobs import canonical

    run = "e" * 32
    rid = tmp_path / "runs" / run / "control-plane"
    script, curated = "tier2_exploratory_code", "tier1_kernel"
    root_kind, child_kind = (script, curated) if script_first else (curated, script)
    plan = {
        "plan_kind": root_kind,
        "graph_steps": [{"step_key": "child.sub", "plan_kind": child_kind}],
    }
    records, outputs, pairs = {}, {}, []

    def save(unit, port, kind, fmt, raw, host=False):
        key = f"{unit}.{port}"
        path = rid / unit / f"{port}.{fmt}"
        path.write_bytes(raw)
        ref = {
            "kind": kind, "format": fmt, "artifact_id": key, "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        records[key] = {"path": path, "detail": {"host_rendered": host}}
        outputs[key] = ref
        return ref

    for unit, kind in (("0-root", root_kind), ("0-child.sub", child_kind)):
        (rid / unit).mkdir(parents=True)
        buf = io.BytesIO()
        Image.new("RGB", (3, 3), "blue").save(buf, format="PNG")
        image = save(unit, "figure", "figure", "png", buf.getvalue(), True)
        side = save(unit, "plot_sidecar", "plot_sidecar", "json", canonical({
            "columns": ["group", "value"], "rows": [["A", 2]],
            "title": "Expression", "axis_labels": {"x": "Group", "y": "Value"},
            "transformations": [], "sample_count": 2, "donor_count": 0,
        }))
        source = save(unit, "summary", "table", "json", canonical({
            "rows": [{"group": "A", "value": 2}],
        }))
        if kind == script:
            source = side
        report = {
            "status": "rendered", "source_table_sha256": source["sha256"],
            "image_sha256": image["sha256"], "data_sha256": side["sha256"],
            "clinical_release_allowed": False,
            "plot_state": {"render_verified": True},
        }
        save(unit, "render_report", "table", "json", canonical({"plot": report}), True)
        pairs.append({"artifact": image, "sidecar": side})
    receipt = {
        "session_id": "a" * 32, "run_id": run, "plan_id": "b" * 32,
        "execution_lane": "tier2_exploratory" if script_first else "tier1_curated",
        "outputs": outputs, "figure_artifacts": pairs,
    }
    ctx = SimpleNamespace(
        jobs=SimpleNamespace(plan=lambda *_: plan), workspace=tmp_path,
        artifact=lambda sid, aid, sha, db: records[aid],
    )
    valid = review_evidence.figures(ctx, None, receipt)
    assert [item["expected_numeric_sha256"] for item in valid] == [
        pair["sidecar"]["sha256"] for pair in pairs
    ]
    verified, missing = research_package._figures(ctx, None, [receipt], {})
    assert len(verified) == 2 and missing == []
    forged = 0 if script_first else 1
    records[pairs[forged]["artifact"]["artifact_id"]]["detail"]["host_rendered"] = False
    from_review = review_evidence.figures(ctx, None, receipt)
    assert from_review[forged] == {} and from_review[1 - forged]
    verified, missing = research_package._figures(ctx, None, [receipt], {})
    assert len(verified) == len(missing) == 1
