"""Privacy isolation tests: wire sentinel capture on STDIO MCP and private_offline enforcement."""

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
                "sample_id": df_c.columns[1:],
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


def test_p1_a_all_25_pii_egress_bypasses_dict_keys_sha256_and_filenames() -> None:
    """Close all 25 Stage 2 PII egress bypasses, dict-key scrubbing, d00 SHA-256, sample_counts."""
    from unittest.mock import patch

    import numpy as np

    with tempfile.TemporaryDirectory(prefix="dh_p1a_25_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        sub = ws / "data" / "sub"
        sub.mkdir(parents=True)
        rng = np.random.default_rng(101)
        counts = rng.negative_binomial(10.0, 10.0 / 90.0, size=(20, 6))
        df_c = pd.DataFrame(counts, columns=[f"S{i}" for i in range(6)])
        df_c.insert(0, "feature_id", [f"G{i:03d}" for i in range(20)])
        df_c.to_csv(sub / "sample_counts.csv", index=False)
        pd.DataFrame(
            {
                "sample_id": df_c.columns[1:],
                "donor_id": ["CLINIC_ALPHA_9911", "SUBJ_PRIV_42", "d00", "d01", "d02", "d03"],
                "arm": ["ctrl"] * 3 + ["stim"] * 3,
                "batch": ["B1", "B2"] * 3,
            }
        ).to_csv(sub / "meta.csv", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s1", "title": "P1A25"})
            ctrl.call_tool(
                "design_audit",
                {
                    "metadata_path": "data/sub/meta.csv",
                    "formula": "~ arm + batch",
                    "target_column": "arm",
                },
            )

            # Benign relative filename sample_counts.csv MUST NOT be clobbered
            intake = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "path": "data/sub/sample_counts.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert intake["ok"] is True
            assert intake["path"] == "data/sub/sample_counts.csv"

            # Short hex donor ID "d00" MUST NOT corrupt 64-hex plan_sha256
            ctrl.call_tool(
                "aim_propose",
                {
                    "session_id": "s1",
                    "aim_id": "a_hex",
                    "kind": "bulk_de",
                    "question": "Hex digest test",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )
            frozen = json.loads(
                ctrl.call_tool(
                    "plan_freeze",
                    {
                        "session_id": "s1",
                        "aim_id": "a_hex",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "parameters": {
                            "expression": "data/sub/sample_counts.csv",
                            "metadata": "data/sub/meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert frozen["ok"] is True
            assert len(frozen["plan_sha256"]) == 64
            assert all(ch in "0123456789abcdef" for ch in frozen["plan_sha256"])
            digest_with_d00 = "055c3fd00762" + "a" * 52
            assert (
                scrub_sensitive_text(
                    digest_with_d00, workspace=ws, private_identifiers=["d00", "CLINIC_ALPHA_9911"]
                )
                == digest_with_d00
            )

            # Direct scrub_sensitive_text on nested/encoded PII & space-delimited labels
            for enc_raw, canary in (
                ("%2522patient_id%2522%253A%2520%2522CANARY-9911%2522", "CANARY-9911"),
                ("patient_id%2520%253D%2520CANARY-9911", "CANARY-9911"),
                ("patient%5Fid%3DCANARY-9911", "CANARY-9911"),
                ("CLINIC%5FALPHA%5F9911", "CLINIC_ALPHA_9911"),
                ("TP53 donor id=SECRET_X99", "SECRET_X99"),
                ("patient id=PT_8821", "PT_8821"),
                ("subject id: SUBJ_42", "SUBJ_42"),
                ("sample id=SMP_77", "SMP_77"),
            ):
                scrubbed = scrub_sensitive_text(
                    enc_raw,
                    workspace=ws,
                    private_identifiers=["CLINIC_ALPHA_9911", "SUBJ_PRIV_42", "d00"],
                )
                assert canary not in scrubbed, (enc_raw, scrubbed)

            # MCP _scrub_value MUST scrub dict keys as well as values
            scrubbed_dict = ctrl._scrub_value(
                {
                    "DONOR_KEY_SECRET_99": "patient_id=CANARY-9911",
                    "clinic_alpha_9911": {"patient_id=INNER-77": "ok"},
                    "donor_count": 6,
                }
            )
            serialized_dict = json.dumps(scrubbed_dict)
            for secret_tok in (
                "DONOR_KEY_SECRET_99",
                "CANARY-9911",
                "clinic_alpha_9911",
                "INNER-77",
            ):
                assert secret_tok not in serialized_dict
            assert scrubbed_dict["donor_count"] == 6

            # All 25+ PII egress vectors MUST fail closed with 0 outbound HTTP calls
            seen_urls: list[str] = []

            class _FakeResp:
                status_code = 200
                content = b'{"resultList":{"result":[]}}'

            def _fake_get(_self: Any, url: str, **_kw: Any) -> _FakeResp:
                seen_urls.append(url)
                return _FakeResp()

            vectors_25 = [
                "clinic_alpha_9911",
                "subj_priv_42",
                '{"patient_id": ["CANARY-9911"]}',
                '{"mrn_id": ["9911-SECRET"]}',
                '{"dob": ["1985-04-12"]}',
                '{"patient": {"id": "CANARY-9911"}}',
                "patient_id+CANARY-9911",
                "MRN+9911-SECRET",
                "patient_id+=+CANARY-9911",
                "patient_id+%3D+CANARY-9911",
                "dob+1985-04-12",
                "patient_id\uff1dCANARY-9911",
                "patient_id\uff1aCANARY-9911",
                "dob\uff1d1985-04-12",
                "pat\u200bient_id=CANARY-9911",
                'patient_id="\nCANARY-9911"',
                "patient_id%3D%22%0ACANARY-9911%22",
                'sample_id="' + ("A" * 70) + ' CANARY-9911"',
                "patient_id%25%253DCANARY-9911",
                "subject 9911-SECRET",
                "donor 9911-SECRET",
                "date_of_birth=1985-04-12",
                f"{ws}/my clinic/secret patient cohort.csv",
                "~alice/secret_cohort.csv",
                "donor id=SECRET_X99",
                "patient id=PT_8821",
                "subject id: SUBJ_42",
                "sample id=SMP_77",
                "donor%20id%3DSECRET_X99",
            ]
            with patch("httpx.Client.get", new=_fake_get):
                for vec in vectors_25:
                    resp = json.loads(
                        ctrl.call_tool("literature_search", {"session_id": "s1", "query": vec})[
                            0
                        ].text  # type: ignore[union-attr]
                    )
                    assert resp["ok"] is False, f"Vector should have failed closed: {vec!r}"
                assert seen_urls == [], f"Unexpected outbound HTTP calls: {seen_urls}"

                # Mixed queries strip canaries cleanly while preserving gene symbol
                for mixed_q, forbidden in (
                    ("TP53 clinic_alpha_9911", "clinic_alpha_9911"),
                    ("TP53 donor%20id%3DSECRET_X99", "SECRET_X99"),
                ):
                    r_mix = json.loads(
                        ctrl.call_tool("literature_search", {"session_id": "s1", "query": mixed_q})[
                            0
                        ].text  # type: ignore[union-attr]
                    )
                    assert r_mix["ok"] is True
                    assert forbidden.lower() not in seen_urls[-1].lower()
                    assert "query=TP53&" in seen_urls[-1]

                # Biological allowlist remains intact
                r_bio = json.loads(
                    ctrl.call_tool(
                        "literature_search",
                        {"session_id": "s1", "query": "TP53 mRNA pre-mRNA MRNIP"},
                    )[0].text  # type: ignore[union-attr]
                )
                assert r_bio["ok"] is True
                assert "TP53+mRNA+pre-mRNA+MRNIP" in seen_urls[-1]
        finally:
            ctrl.close()


def test_stage2_p0_6_1_numeric_and_keyed_pii_egress_blocked_via_mcp_query_table() -> None:
    """P0 #6.1: numeric private IDs and sensitive PII keys (any case/type) redacted in MCP."""
    with tempfile.TemporaryDirectory(prefix="dh_p061_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True)

        # Numeric PII table matching exact #150/#153 reproduction + unlabeled numeric private IDs
        pd.DataFrame(
            [
                {
                    "feature_id": "TP53",
                    "effect": 1.5,
                    "se": 0.25,
                    "p_value": 0.001,
                    "q_value": 0.002,
                    "status": "estimated",
                    "donor_count": 6,
                    "sample_count": 12,
                    "donor_id": 10042,
                    "mrn": 99887766,
                    "patient_id": 776655,
                    "dob": "1980-05-12",
                    "other_int_col": 99887766,
                    "other_float_col": 10042.0,
                    "small_zero": 0,
                    "small_one": 1,
                }
            ]
        ).to_csv(ws / "data" / "numeric_pii.csv", index=False)

        # Capitalized columns not registered in lowercase-only SENSITIVE_ID_COLUMNS
        pd.DataFrame(
            [
                {
                    "feature_id": "BRCA1",
                    "effect": -1.25,
                    "p_value": 0.004,
                    "q_value": 0.008,
                    "Patient_ID": "PAT_CAPS_991",
                    "MRN": 55443322,
                    "dob": "1979-03-15",
                    "specimen_id": "SPEC_771",
                }
            ]
        ).to_csv(ws / "data" / "clinical_meta.csv", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s_pii", "title": "P061"})
            ctrl.call_tool(
                "intake_inspect",
                {"session_id": "s_pii", "artifact_id": "num_tbl", "path": "data/numeric_pii.csv"},
            )
            ctrl.call_tool(
                "intake_inspect",
                {"session_id": "s_pii", "artifact_id": "cap_tbl", "path": "data/clinical_meta.csv"},
            )

            q_num = json.loads(
                ctrl.call_tool("query_table", {"session_id": "s_pii", "table_id": "num_tbl"})[
                    0
                ].text  # type: ignore[union-attr]
            )
            assert q_num["ok"] is True
            raw_num = json.dumps(q_num)
            for forbidden in ("10042", "99887766", "776655", "1980-05-12"):
                assert forbidden not in raw_num, f"Leaked {forbidden!r} in query_table output"
            row = q_num["rows"][0]
            assert row["donor_id"] == "[REDACTED_PII]"
            assert row["mrn"] == "[REDACTED_PII]"
            assert row["patient_id"] == "[REDACTED_PII]"
            assert row["dob"] == "[REDACTED_PII]"
            assert row["other_int_col"] == "[REDACTED_UNIT]"
            assert row["other_float_col"] == "[REDACTED_UNIT]"
            # Legitimate biological stats and small numbers stay intact
            assert row["feature_id"] == "TP53"
            assert row["effect"] == 1.5
            assert row["se"] == 0.25
            assert row["p_value"] == 0.001
            assert row["q_value"] == 0.002
            assert row["status"] == "estimated"
            assert row["donor_count"] == 6
            assert row["sample_count"] == 12
            assert row["small_zero"] == 0
            assert row["small_one"] == 1

            q_cap = json.loads(
                ctrl.call_tool("query_table", {"session_id": "s_pii", "table_id": "cap_tbl"})[
                    0
                ].text  # type: ignore[union-attr]
            )
            assert q_cap["ok"] is True
            raw_cap = json.dumps(q_cap)
            for forbidden in ("PAT_CAPS_991", "55443322", "1979-03-15", "SPEC_771"):
                assert forbidden not in raw_cap, f"Leaked {forbidden!r} in capitalized query_table"
            cap_row = q_cap["rows"][0]
            assert cap_row["Patient_ID"] == "[REDACTED_PII]"
            assert cap_row["MRN"] == "[REDACTED_PII]"
            assert cap_row["dob"] == "[REDACTED_PII]"
            assert cap_row["specimen_id"] == "[REDACTED_PII]"
            assert cap_row["feature_id"] == "BRCA1"
            assert cap_row["effect"] == -1.25

            # Nested dicts/lists under sensitive keys & non-bool numeric protection
            nested_scrubbed = ctrl._scrub_value(
                {
                    "donors": ["DNR_X1", "DNR_X2"],
                    "patient_ids": ["PT_ALPHA1", "PT_BETA2"],
                    "patient": {"a": {"b": {"id": "DEEP_PT_42"}}},
                    "date_of_birth": "1980-05-12",
                    "mrns": [99887766, 11223344],
                    "subjects": ["SUBJ_A"],
                    "email": "clinic@hospital.org",
                    "phone": "555-0199",
                    "ssn": "123-45-6789",
                    "flag_true": True,
                    "flag_false": False,
                    "feature_id": "TP53",
                    "donor_count": 6,
                    "sample_count": 12,
                }
            )
            nested_raw = json.dumps(nested_scrubbed)
            for forbidden in (
                "DNR_X1",
                "DNR_X2",
                "PT_ALPHA1",
                "PT_BETA2",
                "DEEP_PT_42",
                "1980-05-12",
                "99887766",
                "11223344",
                "SUBJ_A",
                "clinic@hospital.org",
                "555-0199",
                "123-45-6789",
            ):
                assert forbidden not in nested_raw
            assert nested_scrubbed["donors"] == ["[REDACTED_PII]", "[REDACTED_PII]"]
            assert nested_scrubbed["patient"] == {"a": {"b": {"id": "[REDACTED_PII]"}}}
            assert nested_scrubbed["flag_true"] is True
            assert nested_scrubbed["flag_false"] is False
            assert nested_scrubbed["feature_id"] == "TP53"
            assert nested_scrubbed["donor_count"] == 6
            assert nested_scrubbed["sample_count"] == 12
        finally:
            ctrl.close()


def test_stage2_p1_6_2_p1_6_3_and_p2_3_4_bidi_sibling_json_yaml_oci_empty_string() -> None:
    """Close P1 #6.2 (Bidi/CGJ/ctrl), P1 #6.3 (sibling/JSON/YAML/+/path), and P2 #3/#4."""
    from unittest.mock import patch

    from devharness.bio.kernels.registry import list_kernels
    from devharness.runtime.images import EngineProbe

    with tempfile.TemporaryDirectory(prefix="dh_s2_priv_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data" / "sub").mkdir(parents=True)
        pd.DataFrame(
            {
                "donor_id": ["DNR_SECRET_42", "d00"],
                "arm": ["ctrl", "stim"],
            }
        ).to_csv(ws / "data" / "sub" / "meta.csv", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s2", "title": "Stage2"})
            ctrl.call_tool(
                "design_audit",
                {
                    "metadata_path": "data/sub/meta.csv",
                    "formula": "~ arm",
                    "target_column": "arm",
                },
            )
            priv = ["DNR_SECRET_42", "d00"]

            # P1 #6.2: all 6 Bidi/CGJ/control/percent-encoded bypasses + extra variants
            p1_62_cases = [
                ("p\u202eatient_id=PT_LIT99", "PT_LIT99"),
                ("123-\u202e45-6789", "6789"),
                ("mr%00n=998877", "998877"),
                ("mr%E2%80%AEn=99887766", "99887766"),
                ("pa\u034ftient_id=PT_66666", "PT_66666"),
                ("DNR\u202e_SECRET_42", "SECRET_42"),
                ("mr%2500n=998877", "998877"),
                ("mr%25E2%2580%25AEn=99887766", "99887766"),
                ("p\u2066atient_id=PT_LRI1", "PT_LRI1"),
                ("p\u061catient_id=PT_ALM1", "PT_ALM1"),
                ("p\x07atient_id=PT_BEL1", "PT_BEL1"),
            ]
            # P1 #6.3: sibling workspace prefix, plural/nested JSON, escaped quote, YAML, +, path
            p1_63_cases = [
                (f"{ws}_patient_smith/records.csv", "patient_smith"),
                (f"{ws}_secret_cohort/data.csv", "_secret_cohort"),
                (f"{ws}-patient_smith/records.csv", "patient_smith"),
                ('{"donors": ["DNR_X1", "DNR_X2"]}', "DNR_X1"),
                ('{"donors": ["DNR_X1", "DNR_X2"]}', "DNR_X2"),
                ('{"patient_ids": ["PT_ALPHA1", "PT_BETA2"]}', "PT_ALPHA1"),
                ('{"patient_ids": ["PT_ALPHA1", "PT_BETA2"]}', "PT_BETA2"),
                ('{"patient": {"a": {"b": {"id": "DEEP_PT_42"}}}}', "DEEP_PT_42"),
                ('{"patient": "O\\"Brien, SecretName"}', "SecretName"),
                ('{"patient": "O\\"Brien, SecretName"}', "Brien"),
                ("patient_id:\n  - PT_YAML_01", "PT_YAML_01"),
                ("patient_name: Jane Doe", "Jane"),
                ("patient_name: Jane Doe", "Doe"),
                ("patient+id=PT_PLUS99", "PT_PLUS99"),
                ("patient_id=PT+PLUS88", "PLUS88"),
                ("/Users/alice/Patient Study/secret cohort notes", "cohort"),
                ("/Users/alice/Patient Study/secret cohort notes", "notes"),
            ]

            for raw, canary in [*p1_62_cases, *p1_63_cases]:
                scrubbed = scrub_sensitive_text(raw, workspace=ws, private_identifiers=priv)
                assert canary not in scrubbed, (raw, scrubbed)
                assert "<WORKSPACE>_" not in scrubbed, (raw, scrubbed)
                assert "<WORKSPACE>-" not in scrubbed, (raw, scrubbed)

            seen_urls: list[str] = []

            def _fake_http_get(url: str, _timeout: float) -> tuple[int, bytes]:
                seen_urls.append(url)
                return (
                    200,
                    b'{"resultList":{"result":[{"title":"TP53","pmid":"123","doi":"","pubYear":"2024"}]}}',
                )

            with patch(
                "devharness.interfaces.mcp_literature._default_http_get",
                side_effect=_fake_http_get,
            ):
                for raw, _canary in [*p1_62_cases, *p1_63_cases]:
                    resp = json.loads(
                        ctrl.call_tool("literature_search", {"session_id": "s2", "query": raw})[
                            0
                        ].text  # type: ignore[union-attr]
                    )
                    assert resp["ok"] is False, f"Expected fail-closed for {raw!r}, got {resp}"
                assert seen_urls == [], f"Unexpected HTTP calls: {seen_urls}"

                # Mixed queries strip all P1 #6.2 / #6.3 payloads and keep only TP53
                for mixed_q, forbidden in (
                    ("TP53 p\u202eatient_id=PT_LIT99", "PT_LIT99"),
                    ("TP53 DNR\u202e_SECRET_42", "SECRET_42"),
                    (f"TP53 {ws}_secret_cohort/data.csv", "_secret_cohort"),
                    ("TP53 patient_id=PT+PLUS88", "PLUS88"),
                    ('TP53 {"donors": ["DNR_LIT1"]}', "DNR_LIT1"),
                ):
                    r_mix = json.loads(
                        ctrl.call_tool("literature_search", {"session_id": "s2", "query": mixed_q})[
                            0
                        ].text  # type: ignore[union-attr]
                    )
                    assert r_mix["ok"] is True
                    assert forbidden.lower() not in seen_urls[-1].lower(), (mixed_q, seen_urls[-1])
                    # P2 #4: empty string {"doi": ""} MUST NOT become "diagnostic_recorded"
                    assert r_mix["results"][0]["doi"] == ""

                # Biological & custody allowlist strictly preserved
                r_bio = json.loads(
                    ctrl.call_tool(
                        "literature_search",
                        {"session_id": "s2", "query": "TP53 mRNA pre-mRNA MRNIP mRNA-seq"},
                    )[0].text  # type: ignore[union-attr]
                )
                assert r_bio["ok"] is True
                assert "TP53+mRNA+pre-mRNA+MRNIP+mRNA-seq" in seen_urls[-1]
                assert r_bio["results"][0]["doi"] == ""

            # Benign strings, formulas, SHA-256 containing d00, relative path, and "" preserved
            digest_d00 = "055c3fd00762" + "a" * 52
            for benign in (
                "mRNA",
                "pre-mRNA",
                "MRNIP",
                "mRNA-seq",
                digest_d00,
                "data/sub/sample_counts.csv",
                "~ arm + batch",
                "C++",
                "x+1",
                "",
            ):
                assert (
                    scrub_sensitive_text(benign, workspace=ws, private_identifiers=priv) == benign
                )
            assert build_diagnostic(error_code="EMPTY", message="").message == "diagnostic_recorded"

            # P2 #3: workspace_status & kernel_catalog filter out apptainer (docker/podman only)
            fake_probes = [
                EngineProbe(
                    engine="docker", binary_path=None, ready=False, rootless=False, detail="absent"
                ),
                EngineProbe(
                    engine="podman", binary_path=None, ready=False, rootless=True, detail="absent"
                ),
                EngineProbe(
                    engine="apptainer",
                    binary_path="/usr/bin/apptainer",
                    ready=True,
                    rootless=True,
                    detail="apptainer 1.3",
                ),
            ]
            with (
                patch("devharness.interfaces.mcp_server.probe_engines", return_value=fake_probes),
                patch(
                    "devharness.interfaces.mcp_server.list_kernels", wraps=list_kernels
                ) as mock_lk,
            ):
                ws_stat = json.loads(ctrl.call_tool("workspace_status", {})[0].text)  # type: ignore[union-attr]
                assert ws_stat["ok"] is True
                assert {e["engine"] for e in ws_stat["oci_engines"]} == {"docker", "podman"}
                assert "apptainer" not in json.dumps(ws_stat)
                kcat = json.loads(ctrl.call_tool("kernel_catalog", {})[0].text)  # type: ignore[union-attr]
                assert kcat["ok"] is True
                mock_lk.assert_called_once_with(oci_available=False)
        finally:
            ctrl.close()
