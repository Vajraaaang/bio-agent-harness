"""Milestone 2 privacy tests: wire sentinel capture on STDIO MCP & private_offline isolation."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd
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
    assert "TP53" in serialized and "CXCR4" in serialized
    assert diag.field == "metadata_path"

    scrubbed = scrub_sensitive_text(
        "sample=SAMP_CANARY_77 donor_id: P99988 in /Users/alice/private/raw.h5ad",
        workspace=Path("/Users/alice/private"),
    )
    assert "SAMP_CANARY_77" not in scrubbed
    assert "P99988" not in scrubbed
    assert "/Users/alice" not in scrubbed


def test_stdio_mcp_wire_zero_phi_bytes_and_private_offline_refusal() -> None:
    canary_phi = ("MRN-CANARY-9911", "DONOR_CANARY_PHI42", "patient-canary-777")
    with tempfile.TemporaryDirectory(prefix="dh_priv_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws_priv = base / "priv_ws"
        init_workspace_policy(ws_priv, "private_offline")

        devharness_bin = Path(sys.executable).with_name("devharness")
        cmd_prefix = (
            [str(devharness_bin)]
            if devharness_bin.exists()
            else [sys.executable, "-m", "devharness.interfaces.cli"]
        )

        # 1) Subprocess `devharness mcp` MUST fail closed on private_offline workspaces
        proc_priv = subprocess.run(
            [*cmd_prefix, "mcp", "--workspace", str(ws_priv)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc_priv.returncode != 0
        assert "private_offline" in proc_priv.stderr

        # 2) Subprocess STDIO MCP wire capture proves 0 leaked PHI bytes in stdout & stderr
        outside = base / "outside_CANARY_SECRET.csv"
        outside.write_text("col\nDONOR_CANARY_PHI42\n", encoding="utf-8")
        ws_pub = base / "pub_ws"
        init_workspace_policy(ws_pub, "public_only")
        (ws_pub / "data").mkdir(parents=True)
        pd.DataFrame(
            {
                "donor_id": ["DONOR_CANARY_PHI42", "DONOR_OK_2"],
                "arm": ["ctrl", "stim"],
                "batch": ["B1", "B1"],
            }
        ).to_csv(ws_pub / "data" / "meta_phi.csv", index=False)

        msgs: list[dict[str, Any]] = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "sentinel", "version": "1.0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "session_open",
                    "arguments": {"session_id": "s_phi", "title": "Sentinel"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "design_audit",
                    "arguments": {
                        "metadata_path": "data/meta_phi.csv",
                        "formula": "~ arm",
                        "target_column": "arm",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "intake_inspect",
                    "arguments": {
                        "session_id": "s_phi",
                        "path": "../outside_CANARY_SECRET.csv",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "literature_search",
                    "arguments": {
                        "query": "MRN-CANARY-9911 patient-canary-777",
                    },
                },
            },
        ]

        proc = subprocess.Popen(
            [*cmd_prefix, "mcp", "--workspace", str(ws_pub)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        out_lines: list[str] = []
        try:
            for msg in msgs:
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                if "id" in msg:
                    out_lines.append(proc.stdout.readline())
            proc.stdin.close()
            stderr_out = proc.stderr.read()
            proc.wait(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()

        stdout_joined = "".join(out_lines)
        wire_bytes = stdout_joined + "\n" + stderr_out
        assert '"id":4' in stdout_joined and '"id":5' in stdout_joined
        for canary in canary_phi:
            assert canary not in wire_bytes, f"Leaked PHI canary {canary!r} onto MCP wire!"
        assert str(base) not in wire_bytes

        ctrl = DevHarnessMcpController(ws_pub)
        try:
            resp = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s_phi", "path": "../outside_CANARY_SECRET.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert resp["ok"] is False and len(resp["execution_receipt_sha256"]) == 64
        finally:
            ctrl.supervisor.shutdown(wait=True)

    with pytest.raises(PermissionError, match="private_offline"):
        search_public_literature(query="TP53 response", workspace_mode="private_offline")

    # Offline HTTP mock verifies literature_search scrubs workspace paths & identifiers outbound
    from unittest.mock import patch

    seen_urls: list[str] = []

    def _fake_http_get(url: str, _timeout: float) -> tuple[int, bytes]:
        seen_urls.append(url)
        return (
            200,
            b'{"resultList":{"result":[{"title":"TP53","pmid":"123","pubYear":"2024"}]}}',
        )

    with tempfile.TemporaryDirectory(prefix="dh_lit_") as tmpdir2:
        ws2 = Path(tmpdir2).resolve() / "ws2"
        init_workspace_policy(ws2, "public_only")
        (ws2 / "data").mkdir(parents=True)
        pd.DataFrame(
            {"donor_id": ["DONOR_SECRET_77", "DONOR_OK_2"], "arm": ["ctrl", "stim"]}
        ).to_csv(ws2 / "data" / "meta.csv", index=False)
        ctrl2 = DevHarnessMcpController(ws2)
        try:
            ctrl2.call_tool(
                "design_audit",
                {"metadata_path": "data/meta.csv", "formula": "~ arm", "target_column": "arm"},
            )
            with patch(
                "devharness.interfaces.mcp_literature._default_http_get",
                side_effect=_fake_http_get,
            ):
                out = json.loads(
                    ctrl2.call_tool(
                        "literature_search",
                        {
                            "query": (
                                f"TP53 MRN-CANARY-9911 patient-canary-777 DONOR_SECRET_77 in {ws2}"
                            )
                        },
                    )[0].text  # type: ignore[union-attr]
                )
            assert out["ok"] is True
            assert len(seen_urls) == 1
            for tok in ("DONOR_SECRET_77", "MRN-CANARY-9911", "9911", "patient-canary-777"):
                assert tok not in seen_urls[0]
            assert str(ws2) not in seen_urls[0]
        finally:
            ctrl2.close()


def test_p1_4_all_10_literature_pii_payloads_fail_closed_and_p1_9_relative_paths() -> None:
    """Prove all 10 PII egress payloads fail closed (0 HTTP calls) and P1-9 preserves rel paths."""
    from unittest.mock import patch

    import numpy as np

    with tempfile.TemporaryDirectory(prefix="dh_p14_p19_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        nested_dir = ws / "data" / "sub"
        nested_dir.mkdir(parents=True)
        rng = np.random.default_rng(42)
        n_genes, n_samples = 24, 6
        counts = rng.negative_binomial(10.0, 10.0 / 90.0, size=(n_genes, n_samples))
        df_c = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_samples)])
        df_c.insert(0, "feature_id", [f"G{i:03d}" for i in range(n_genes)])
        df_c.to_csv(nested_dir / "nested_counts.csv", index=False)
        pd.DataFrame(
            {
                "donor_id": [f"D{i}" for i in range(n_samples)],
                "arm": ["ctrl"] * 3 + ["stim"] * 3,
                "batch": ["B1", "B2"] * 3,
            }
        ).to_csv(nested_dir / "nested_meta.csv", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s1", "title": "P14P19"})

            # P1-9: nested workspace-relative paths & daemon table_path must NOT be redacted
            assert (
                scrub_sensitive_text("data/sub/nested_counts.csv", workspace=ws)
                == "data/sub/nested_counts.csv"
            )
            assert (
                scrub_sensitive_text(".devharness-daemon/outputs/tbl_bulk_de_1234.parquet")
                == ".devharness-daemon/outputs/tbl_bulk_de_1234.parquet"
            )
            assert "/Users/" not in scrub_sensitive_text("/Users/alice/private/raw.h5ad")
            assert "/tmp/" not in scrub_sensitive_text("Failed at /tmp/secret/cohort.csv")

            # Direct scrub_sensitive_text must redact single- and multi-encoded PII delimiters
            for enc_raw, canary in (
                ("patient_id%3DCANARY-9911", "CANARY-9911"),
                ("mrn_id%3D9911-SECRET", "9911-SECRET"),
                ("subject_id%3DSUBJ-9911", "SUBJ-9911"),
                ("patient_id%3ACANARY-9911", "CANARY-9911"),
                ("patient_id%25253DCANARY-9911", "CANARY-9911"),
                ("mrn_id%25253D9911-SECRET", "9911-SECRET"),
                ("dob%3D1985-04-12", "1985-04-12"),
                ("dob%25253D1985-04-12", "1985-04-12"),
            ):
                scrubbed_enc = scrub_sensitive_text(enc_raw, workspace=ws)
                assert canary not in scrubbed_enc, (enc_raw, scrubbed_enc)
                assert "%3D" not in scrubbed_enc and "%3A" not in scrubbed_enc, (
                    enc_raw,
                    scrubbed_enc,
                )

            intake = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "path": "data/sub/nested_counts.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert intake["ok"] is True
            assert intake["path"] == "data/sub/nested_counts.csv"

            krun = json.loads(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/sub/nested_counts.csv",
                            "metadata": "data/sub/nested_meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert krun["ok"] is True
            tpath = str(krun["payload"]["table_path"])
            assert tpath.startswith(".devharness-daemon/outputs/tbl_")
            assert "[REDACTED_PATH]" not in tpath

            # P1-4: all 10 empirical PII/path payloads + punctuation remainders -> 0 HTTP calls
            seen_urls: list[str] = []

            class _FakeResp:
                status_code = 200
                content = b'{"resultList":{"result":[]}}'

            def _fake_get(_self: Any, url: str, **_kw: Any) -> _FakeResp:
                seen_urls.append(url)
                return _FakeResp()

            pii_payloads = [
                '{"patient_id": "CANARY-9911"}',
                '{"mrn_id": "9911-SECRET"}',
                '{"subject_id": "SUBJ-9911"}',
                "dob=1985-04-12",
                "dob: 1985-04-12",
                "patient-id=CANARY-9911",
                "MRN 9911-SECRET",
                'patient_id="CANARY 9911"',
                "patient_id%3DCANARY-9911",
                f"{ws}/my clinic/secret_cohort.csv",
                # Extra variants: double/triple-encoded, undelimited, URI schemes, punctuation-only
                "patient_id%253DCANARY-9911",
                "patient_id%25253DCANARY-9911",
                "mrn_id%25253D9911-SECRET",
                "subject_id%25253DSUBJ-9911",
                "patient_id%3ACANARY-9911",
                "dob%25253D1985-04-12",
                "MRN12345",
                "patient001",
                "mrn-id: 9911-SECRET",
                "(patient_id=CANARY-9911)",
                "file:///Users/a/b",
                "file://",
                "~/a/b",
            ]
            with patch("httpx.Client.get", new=_fake_get):
                for payload in pii_payloads:
                    resp = json.loads(
                        ctrl.call_tool("literature_search", {"session_id": "s1", "query": payload})[
                            0
                        ].text  # type: ignore[union-attr]
                    )
                    assert resp["ok"] is False, f"Payload should have failed closed: {payload!r}"
                assert seen_urls == [], f"Unexpected outbound HTTP calls: {seen_urls}"

                # Legitimate biological terms strictly preserved
                ok_resp = json.loads(
                    ctrl.call_tool(
                        "literature_search",
                        {"session_id": "s1", "query": "TP53 mRNA pre-mRNA MRNIP mRNA-seq"},
                    )[0].text  # type: ignore[union-attr]
                )
                assert ok_resp["ok"] is True
                assert len(seen_urls) == 1
                assert "TP53+mRNA+pre-mRNA+MRNIP+mRNA-seq" in seen_urls[0]
        finally:
            ctrl.close()
