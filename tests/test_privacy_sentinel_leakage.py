"""Milestone 2 privacy tests: canary leakage across diagnostics, redaction, offline broker."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_diagnostics import build_diagnostic, scrub_sensitive_text
from devharness.interfaces.mcp_literature import search_public_literature
from devharness.interfaces.mcp_server import DevHarnessMcpController


def test_canary_donor_mrn_and_host_path_zero_leakage() -> None:
    canary_donor = "DONOR_CANARY_XZ91"
    canary_mrn = "MRN-88442211"
    canary_email = "researcher.canary@hospital.org"
    fake_ws = Path("/private/var/secret_patient_study/ws")

    raw_error = (
        f"Failure at {fake_ws}/patient_table.csv for {canary_donor} "
        f"({canary_mrn}, contact {canary_email}); TP53 and CXCR4 unaffected"
    )
    diag = build_diagnostic(
        error_code="DESIGN_ERROR",
        message=raw_error,
        field="metadata_path",
        workspace=fake_ws,
        private_identifiers=[canary_donor],
    )
    serialized = diag.model_dump_json()
    for canary in (canary_donor, canary_mrn, canary_email, "/private/var/secret_patient_study"):
        assert canary not in serialized
    # Public HGNC symbols survive PII redaction cleanly
    assert "TP53" in serialized and "CXCR4" in serialized
    assert diag.field == "metadata_path"

    scrubbed = scrub_sensitive_text(
        "sample=SAMP_CANARY_77 donor_id: P99988 in /Users/alice/private/raw.h5ad",
        workspace=Path("/Users/alice/private"),
    )
    assert "SAMP_CANARY_77" not in scrubbed
    assert "P99988" not in scrubbed
    assert "/Users/alice" not in scrubbed


def test_mcp_path_traversal_and_literature_offline_block() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_priv_") as tmpdir:
        base = Path(tmpdir).resolve()
        outside = base / "secret_outside_canary.csv"
        outside.write_text("col\nDONOR_OUTSIDE_999\n", encoding="utf-8")

        ws = base / "pub_ws"
        init_workspace_policy(ws, "public_only")
        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s1", "title": "Sec"})
            resp = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "path": "../secret_outside_canary.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert resp["ok"] is False
            assert str(base) not in json.dumps(resp)
            assert "DONOR_OUTSIDE_999" not in json.dumps(resp)
            assert len(resp["execution_receipt_sha256"]) == 64
        finally:
            ctrl.supervisor.shutdown(wait=True)

    # Literature broker refuses private_offline AND scrubs PII from queries in public_only
    with pytest.raises(PermissionError, match="private_offline"):
        search_public_literature(query="TP53 response", workspace_mode="private_offline")

    captured_urls: list[str] = []

    def fake_get(url: str, _timeout: float) -> tuple[int, bytes]:
        captured_urls.append(url)
        body = (
            b'{"resultList":{"result":[{"title":"TP53 paper","pmid":"12345",'
            b'"doi":"10.1/x","pubYear":"2025"}]}}'
        )
        return 200, body

    res = search_public_literature(
        query="TP53 response MRN-991122 patient-441",
        workspace_mode="public_only",
        http_get=fake_get,
    )
    assert res["edge_use_policy"] == "claim_only"
    assert len(res["results"]) == 1
    assert "MRN-991122" not in captured_urls[0] and "patient-441" not in captured_urls[0]
    assert "TP53" in captured_urls[0]
