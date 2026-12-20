"""V2 presentation and reuse limits. Historical rows remain unchanged in custody."""

from __future__ import annotations

import sqlite3
from typing import Any

import pandas as pd

from devharness.custody.canonical import parse_strict_json, sha256_json
from devharness.custody.v2_scope import RETIRED as RETIRED_AUTHORITY
from devharness.custody.v2_scope import RETIREMENT_POLICY as POLICY

NO_ESTIMATE = "de_family_has_no_available_estimates"
DE_KERNELS = ("bulk_de", "scrna_pseudobulk_dreamlet")


def acknowledged(data: dict[str, Any]) -> bool:
    value = data.get("operator_acknowledged_l1", False)
    if not isinstance(value, bool):
        raise ValueError("operator_acknowledged_l1 must be a boolean")
    return value


def historical(value: Any) -> bool:
    """Inspect structured assertions, never user prose or requested diagnostic tiers."""
    if isinstance(value, (list, tuple)):
        return any(historical(child) for child in value)
    if not isinstance(value, dict):
        return False
    return (
        any(
            value.get(k) in ("L2", "L3", "L4")
            for k in ("evidence_level", "evidence_tier", "claim_tier", "highest_evidence_tier")
        )
        or value.get("calibration_status") == "calibrated_L2"
        or value.get("epistemic_status") == "confirmatory"
        or value.get("max_supported_tier") in ("L2", "L3", "L4")
        or value.get("historical_only") is True
        or value.get("clinical_release_allowed") is True
        or (value.get("tier") in ("L2", "L3", "L4") and value.get("current") is True)
        or any(historical(child) for child in value.values())
    )


def require_current(*values: Any) -> None:
    if historical(values):
        raise PermissionError(RETIRED_AUTHORITY)


def display_record(data: dict[str, Any], *, archived: bool) -> dict[str, Any]:
    if archived or historical(data):
        return {
            "historical_only": True,
            "current_authority": False,
            "hold": RETIRED_AUTHORITY,
            "historical_record": data,
            "clinical_release_allowed": False,
        }
    return data


def estimate_mask(df: pd.DataFrame) -> pd.Series[bool]:
    """Require available estimates, without treating failed or filtered rows as estimates."""
    mask = pd.Series(True, index=df.index)
    if "status" in df:
        mask &= df["status"].eq("estimated").fillna(False)
    if "effect" not in df or not {"p_value", "q_value"}.intersection(df.columns):
        return mask & False
    effect = pd.to_numeric(df["effect"], errors="coerce")
    mask &= effect.abs().lt(float("inf"))
    for column in ("p_value", "q_value"):
        if column in df:
            mask &= pd.to_numeric(df[column], errors="coerce").between(0, 1)
    if {"p_value", "q_value"}.issubset(df.columns):
        mask &= pd.to_numeric(df["p_value"], errors="coerce").le(
            pd.to_numeric(df["q_value"], errors="coerce")
        )
    return mask.fillna(False)


def de_census(df: pd.DataFrame) -> dict[str, int]:
    return {
        "rows": len(df),
        "estimated": int(estimate_mask(df).sum()),
        "failed": int(df["status"].eq("failed").sum()) if "status" in df else 0,
        "filtered": int(df["status"].eq("filtered").sum()) if "status" in df else 0,
    }


def retired_run(conn: sqlite3.Connection, session_id: str, run_id: str) -> bool:
    """Follow cache sources as well as the requesting plan. Cycles are never authority."""
    seen: set[str] = set()
    while run_id not in seen:
        seen.add(run_id)
        row = conn.execute(
            "SELECT p.plan_id,p.plan_sha256,p.calibration_status,p.plan_json,r.evidence_tier,"
            "r.receipt_json, "
            "r.receipt_sha256 FROM runs r JOIN plans p ON r.plan_id=p.plan_id "
            "AND r.session_id=p.session_id AND r.plan_sha256=p.plan_sha256 "
            "WHERE r.session_id=? AND r.run_id=?",
            (session_id, run_id),
        ).fetchone()
        if row is None:
            return True
        rec = parse_strict_json(row["receipt_json"] or "{}")
        plan = parse_strict_json(row["plan_json"])
        if (
            not isinstance(rec, dict)
            or not isinstance(plan, dict)
            or plan.get("retirement_policy") != POLICY
            or rec.get("retirement_policy") != POLICY
            or rec.get("run_id") != run_id
            or rec.get("session_id") != session_id
            or rec.get("plan_id") != row["plan_id"]
            or plan.get("plan_id") != row["plan_id"]
            or rec.get("plan_sha256") != row["plan_sha256"]
            or rec.get("plan_sha256") != sha256_json(plan)
            or rec.get("calibration_status") != row["calibration_status"]
            or rec.get("evidence_tier") != row["evidence_tier"]
            or sha256_json(rec) != row["receipt_sha256"]
            or historical((dict(row), rec, plan))
        ):
            return True
        source = rec.get("cache_source_run_id")
        if not source:
            return bool(rec.get("cache_hit"))
        run_id = str(source)
    return True


def retired_session(conn: sqlite3.Connection, session_id: str) -> bool:
    for table, field in (
        ("aims", "claim_tier"),
        ("critic_reviews", "claim_tier"),
        ("plans", "calibration_status"),
        ("runs", "evidence_tier"),
    ):
        if conn.execute(
            f"SELECT 1 FROM {table} WHERE session_id=? AND {field} IN "
            "('L2','L3','calibrated_L2') LIMIT 1",
            (session_id,),
        ).fetchone():
            return True
    for row in conn.execute("SELECT plan_json FROM plans WHERE session_id=?", (session_id,)):
        if parse_strict_json(row["plan_json"]).get("retirement_policy") != POLICY:
            return True
    for row in conn.execute(
        "SELECT report_json FROM critic_reviews WHERE session_id=? AND verdict='PASS'",
        (session_id,),
    ):
        report = parse_strict_json(row["report_json"])
        if report.get("retirement_policy") != POLICY or historical(report):
            return True
    for row in conn.execute("SELECT run_id FROM runs WHERE session_id=?", (session_id,)):
        if retired_run(conn, session_id, row["run_id"]):
            return True
    for row in conn.execute(
        "SELECT metadata_json FROM artifacts WHERE session_id=?", (session_id,)
    ):
        if historical(parse_strict_json(row["metadata_json"] or "{}")):
            return True
    return False


def require_current_artifact(conn: sqlite3.Connection, artifact_id: str) -> None:
    """Check the producing run even when the caller omits run_id or uses a descendant."""
    rows = conn.execute(
        "WITH RECURSIVE ancestry(id) AS (SELECT ? UNION SELECT parent_artifact_id "
        "FROM artifact_lineage JOIN ancestry ON child_artifact_id=ancestry.id) "
        "SELECT a.session_id,a.metadata_json,d.source_id FROM ancestry "
        "JOIN artifacts a ON a.artifact_id=ancestry.id LEFT JOIN dependency_edges d "
        "ON d.session_id=a.session_id AND d.target_id=a.artifact_id AND d.target_kind='artifact' "
        "AND d.source_kind='run'",
        (artifact_id,),
    )
    for row in rows:
        meta = parse_strict_json(row["metadata_json"] or "{}")
        require_current(meta)
        for rid in (row["source_id"], meta.get("run_id") if isinstance(meta, dict) else None):
            if rid and retired_run(conn, row["session_id"], str(rid)):
                raise PermissionError(RETIRED_AUTHORITY)
