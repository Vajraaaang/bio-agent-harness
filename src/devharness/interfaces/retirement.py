"""V2 presentation and reuse limits. Historical rows remain unchanged in custody."""

from __future__ import annotations

import sqlite3
from graphlib import CycleError, TopologicalSorter
from typing import Any

import pandas as pd

from devharness.bio.multiplicity import adjust_probabilities, validate_dataframe_integrity
from devharness.custody.canonical import parse_strict_json, sha256_json
from devharness.custody.v2_scope import RETIRED as RETIRED_AUTHORITY
from devharness.custody.v2_scope import RETIREMENT_POLICY as POLICY
from devharness.runtime.cache import TIER1_OUTPUT_ID_SHA_PAIRS

WITHDRAWN = "compute_evidence_withdrawn"
INVALID_FAMILY = "de_family_integrity_unverified"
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


def display_record(
    data: dict[str, Any], *, archived: bool, withdrawn: bool = False
) -> dict[str, Any]:
    if withdrawn or archived or historical(data):
        return {
            "historical_only": True,
            "current_authority": False,
            "hold": WITHDRAWN if withdrawn else RETIRED_AUTHORITY,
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


class UnverifiedFamily(PermissionError):
    """A committed table is retained for diagnosis but cannot support a finding."""

    def __init__(self, receipt: dict[str, Any]) -> None:
        super().__init__(INVALID_FAMILY)
        self.run_id = receipt["run_id"]
        self.table_id = receipt["table_id"]


def verify_standalone_family(df: pd.DataFrame, keys: list[str], excluded: set[str]) -> None:
    """R00 before U03. Replay the original ordered source axis and full BH denominator."""
    if (
        not keys
        or any(not key.strip() for key in keys)
        or len(set(keys)) != len(keys)
        or not df.columns.is_unique
        or df["feature_id"].tolist() != keys
        or not df["status"].isin(["estimated", "failed", "filtered"]).all()
        or not df["status"].eq("filtered").equals(df["feature_id"].isin(excluded))
    ):
        raise ValueError("DE source keys or eligibility mismatch")
    validate_dataframe_integrity(df)
    estimates = df["status"].eq("estimated")
    stats = ["effect", "p_value", "q_value"]
    stats.extend(c for c in ("se", "lower", "upper", "wald_stat", "t_stat") if c in df)
    if (
        df.loc[~estimates, stats].notna().any().any()
        or not estimates.equals(estimate_mask(df))
        or any(
            isinstance(x, bool) or not isinstance(x, (int, float))
            for column in stats
            for x in df.loc[estimates, column].dropna()
        )
    ):
        raise ValueError("Invalid DE estimate or failed row")
    eligible = df.loc[~df["status"].eq("filtered")]
    p = [None if pd.isna(x) else float(x) for x in eligible["p_value"]]
    q = [None if pd.isna(x) else float(x) for x in eligible["q_value"]]
    if adjust_probabilities(p, method="BH") != q:
        raise ValueError("Incorrect DE adjustment")


class WithdrawnCompute(PermissionError):
    """Custody and diagnostic access survive withdrawal of compute evidence."""

    def __init__(self) -> None:
        super().__init__(WITHDRAWN)


def compute_withdrawals(conn: sqlite3.Connection, sid: str) -> set[tuple[str, str]]:
    """Replay compute impacts and follow later descendants, never claim-only edges."""
    # Cache deliveries and parent runs have compute edges. Exports also have lineage,
    # including plots without a run id. UNION bounds traversal even on a cyclic graph.
    rows = conn.execute(
        """
        WITH RECURSIVE withdrawn(kind,id) AS (
            SELECT json_extract(impact.value,'$.kind'), json_extract(impact.value,'$.id')
            FROM events e, json_each(e.payload_json,'$.impact') impact
            WHERE e.session_id=:sid AND e.kind='epistemic_invalidation'
              AND COALESCE(json_extract(impact.value,'$.use'),'compute')='compute'
              AND json_extract(impact.value,'$.kind') IN ('run','artifact')
            UNION
            SELECT 'run',r.run_id FROM withdrawn w JOIN runs r
              ON w.kind='artifact' AND w.id=json_extract(r.receipt_json,'$.table_id')
            WHERE r.session_id=:sid
            UNION
            SELECT d.target_kind,d.target_id FROM withdrawn w JOIN dependency_edges d
              ON d.source_kind=w.kind AND d.source_id=w.id
            WHERE d.session_id=:sid AND d.edge_use='compute'
              AND d.target_kind IN ('run','artifact')
            UNION
            SELECT 'artifact',l.child_artifact_id FROM withdrawn w JOIN artifact_lineage l
              ON w.kind='artifact' AND w.id=l.parent_artifact_id
            JOIN artifacts a ON a.artifact_id=l.child_artifact_id AND a.session_id=:sid
        )
        SELECT kind,id FROM withdrawn
        """,
        {"sid": sid},
    )
    withdrawn = {(row[0], row[1]) for row in rows}
    if withdrawn:
        # Withdrawing only the primary output can stale the review while leaving
        # the historical E6 state in custody. Check the most recent seal per aim.
        seals = dict(
            conn.execute(
                "SELECT json_extract(payload_json,'$.aim_id'),"
                "json_extract(payload_json,'$.run_id') "
                "FROM events WHERE session_id=? AND kind='epistemic_transition' "
                "AND json_extract(payload_json,'$.to_state')='E6' ORDER BY seq",
                (sid,),
            )
        )
        withdrawn.update(("seal", aim) for aim, rid in seals.items() if ("run", rid) in withdrawn)
    return withdrawn


def mark_withdrawn_seals(
    aims: list[dict[str, Any]], stopping: dict[str, Any], withdrawn: set[tuple[str, str]]
) -> None:
    """Preserve recorded E6 state without presenting it as a current seal."""
    for aim in [*aims, *stopping["aims"]]:
        if aim["epistemic_state"] == "E6" and ("seal", aim["aim_id"]) in withdrawn:
            aim.update(current_authority=False, hold=WITHDRAWN, claim_tier="none")
            stopping.update(ready_to_seal=False, reason=WITHDRAWN)


def mark_withdrawn(
    records: list[dict[str, Any]], withdrawn: set[tuple[str, str]], kind: str = "run"
) -> None:
    """Annotate historical diagnostics without changing custody rows."""
    for item in records:
        if (kind, item[f"{kind}_id"]) in withdrawn:
            item.update(current_authority=False, hold=WITHDRAWN)


def require_available_run(conn: sqlite3.Connection, sid: str, rid: str) -> None:
    if ("run", rid) in compute_withdrawals(conn, sid):
        raise WithdrawnCompute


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


class QuarantinedOutput(PermissionError):
    """Registration alone does not publish an execution result."""

    def __init__(
        self, reason: str = "derived output lacks a matching committed L1 producer"
    ) -> None:
        super().__init__(f"{RETIRED_AUTHORITY}: {reason}")


def _completed_receipt(conn: sqlite3.Connection, sid: str, rid: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT p.*,r.receipt_json,r.receipt_sha256,e.payload_json FROM runs r "
        "JOIN plans p ON p.plan_id=r.plan_id AND p.session_id=r.session_id "
        "JOIN branches b ON b.session_id=p.session_id AND b.branch_id=p.branch_id "
        "JOIN events e ON e.session_id=r.session_id AND e.kind='run_completed' "
        "AND json_extract(e.payload_json,'$.run_id')=r.run_id "
        "WHERE r.session_id=? AND r.run_id=? AND r.status='completed' "
        "AND r.evidence_tier='L1'",
        (sid, rid),
    ).fetchone()
    require_available_run(conn, sid, rid)
    if row is None or retired_run(conn, sid, rid):
        raise QuarantinedOutput
    receipt = parse_strict_json(row["receipt_json"])
    plan = parse_strict_json(row["plan_json"])
    event = parse_strict_json(row["payload_json"])
    if (
        receipt.get("status") != "completed"
        or receipt.get("clinical_release_allowed") is not False
        or event.get("receipt_sha256") != row["receipt_sha256"]
        or event.get("plan_sha256") != row["plan_sha256"]
        or event.get("plan_id") != row["plan_id"]
        or event.get("branch_id") != row["branch_id"]
        or event.get("status") != "completed"
        or event.get("evidence_tier") != "L1"
        or event.get("retirement_policy") != POLICY
        or event.get("parent_run_id") != receipt.get("parent_run_id")
        or not event.get("dag_node_sha256")
        or plan.get("session_id") != sid
        or plan.get("parent_run_id") != receipt.get("parent_run_id")
        or any(
            receipt.get(k) != row[k] or plan.get(k) != row[k]
            for k in ("aim_id", "branch_id", "kernel_id", "execution_lane")
        )
    ):
        raise QuarantinedOutput
    return dict(receipt)


def _producer_receipt(conn: sqlite3.Connection, sid: str, rid: str) -> dict[str, Any]:
    receipt = _completed_receipt(conn, sid, rid)
    # A cache delivery references the original output. It cannot create one.
    if receipt.get("cache_hit") or receipt.get("cache_source_run_id"):
        raise QuarantinedOutput
    seen = {rid}
    parent = receipt.get("parent_run_id")
    while parent is not None:
        if (
            not isinstance(parent, str)
            or parent in seen
            or not conn.execute(
                "SELECT 1 FROM dependency_edges WHERE session_id=? AND source_kind='run' "
                "AND source_id=? AND target_kind='run' AND target_id=? AND edge_use='compute'",
                (sid, parent, rid),
            ).fetchone()
        ):
            raise QuarantinedOutput
        seen.add(parent)
        rid = parent
        parent = _completed_receipt(conn, sid, rid).get("parent_run_id")
    return receipt


def _check_output(
    row: sqlite3.Row, meta: dict[str, Any], receipt: dict[str, Any], parents: set[str]
) -> set[str]:
    aid = row["artifact_id"]
    if row["source_lane"] != receipt["execution_lane"] or any(
        meta.get(k) is not None and meta[k] != receipt.get(k)
        for k in ("run_id", "branch_id", "aim_id", "session_id")
    ):
        raise QuarantinedOutput
    inputs = receipt.get("input_artifact_ids", [])
    if not isinstance(inputs, list) or not all(isinstance(i, str) for i in inputs):
        raise QuarantinedOutput
    expected = set(inputs)
    if row["source_lane"] == "tier2_exploratory":
        outputs = receipt.get("harvested_outputs")
        if not isinstance(outputs, list) or meta.get("run_id") != receipt["run_id"]:
            raise QuarantinedOutput
        matches = [o for o in outputs if isinstance(o, dict) and o.get("artifact_id") == aid]
        if (
            len(matches) != 1
            or any(matches[0].get(k) != row[k] for k in ("sha256", "format", "measurement_class"))
            or matches[0].get("filename") != meta.get("filename")
        ):
            raise QuarantinedOutput
    else:
        keys = {
            key: sha_key for key, sha_key in TIER1_OUTPUT_ID_SHA_PAIRS if receipt.get(key) == aid
        }
        # Countsplit uses summary_table_id paired with table_sha256.
        if not keys:
            raise QuarantinedOutput
        for sha_key in keys.values():
            digest_key = sha_key or "table_sha256"
            if receipt.get(digest_key) != row["sha256"]:
                raise QuarantinedOutput(
                    f"artifact digest differs from committed receipt {digest_key}"
                )
        # Some curated outputs are children of another output of the same run.
        if "transform_summary_table_id" in keys:
            expected = {receipt.get("transformed_dataset_id")}
        elif "pseudobulk_metadata_id" in keys:
            expected = {receipt.get("pseudobulk_counts_id")}
        elif keys.keys() == {"rank_sensitivity_table_id"} and not parents:
            # The rank diagnostic records its parents only on the run.
            return expected
    if parents != expected:
        raise QuarantinedOutput
    return parents


def _receipt_names_source(receipt: dict[str, Any], source: str, digest: str) -> bool:
    if receipt["execution_lane"] == "tier2_exploratory":
        return any(
            isinstance(item, dict)
            and item.get("artifact_id") == source
            and item.get("sha256") == digest
            for item in receipt.get("harvested_outputs", [])
        )
    return any(
        receipt.get(key) == source and receipt.get(sha_key or "table_sha256") == digest
        for key, sha_key in TIER1_OUTPUT_ID_SHA_PAIRS
    )


def _check_export(
    conn: sqlite3.Connection, row: sqlite3.Row, meta: dict[str, Any], parents: set[str]
) -> None:
    if not parents:
        raise QuarantinedOutput
    if row["measurement_class"] == "plot_spec":
        source = meta.get("source_artifact_id")
        if (
            row["format"] not in ("png", "pdf", "svg")
            or not isinstance(source, str)
            or parents != {source}
        ):
            raise QuarantinedOutput
        if meta.get("run_id"):
            receipt = _completed_receipt(conn, row["session_id"], str(meta["run_id"]))
            parent = conn.execute(
                "SELECT sha256 FROM artifacts WHERE session_id=? AND artifact_id=?",
                (row["session_id"], source),
            ).fetchone()
            if parent is None or not _receipt_names_source(receipt, source, parent["sha256"]):
                raise QuarantinedOutput
        return
    event = conn.execute(
        "SELECT payload_json FROM events WHERE session_id=? AND kind='branch_compared' "
        "AND json_extract(payload_json,'$.table_id')=?",
        (row["session_id"], row["artifact_id"]),
    ).fetchone()
    if event is None or meta.get("kind") != "branch_comparison":
        raise QuarantinedOutput
    data = parse_strict_json(event["payload_json"])
    if (
        data.get("table_sha256") != row["sha256"]
        or data.get("source_table_ids") != meta.get("source_table_ids")
        or not isinstance(data.get("source_table_ids"), list)
        or set(data["source_table_ids"]) != parents
    ):
        raise QuarantinedOutput


def _artifact_binding(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    parents: set[str],
    de_sources: dict[str, dict[str, Any]] | None,
) -> tuple[str | None, set[str]]:
    sid, aid = row["session_id"], row["artifact_id"]
    meta = parse_strict_json(row["metadata_json"])
    require_current(meta)
    if not isinstance(meta, dict):
        raise QuarantinedOutput
    if row["source_lane"] == "intake":
        # Uploaded DE tables can be original inputs. Never infer a producer from their schema.
        if meta.get("run_id") and retired_run(conn, sid, str(meta["run_id"])):
            raise PermissionError(RETIRED_AUTHORITY)
        return None, parents
    if row["source_lane"] == "export":
        _check_export(conn, row, meta, parents)
        return meta.get("run_id"), parents
    producers = conn.execute(
        "SELECT source_id FROM dependency_edges WHERE session_id=? AND target_id=? "
        "AND source_kind='run' AND target_kind='artifact' AND edge_use='compute'",
        (sid, aid),
    ).fetchall()
    if len(producers) != 1:
        raise QuarantinedOutput
    rid = str(producers[0]["source_id"])
    receipt = _producer_receipt(conn, sid, rid)
    inputs = _check_output(row, meta, receipt, parents)
    if (
        de_sources is not None
        and receipt["kernel_id"] in DE_KERNELS
        and receipt.get("table_id") == aid
    ):
        de_sources[aid] = receipt
    return rid, inputs


def require_current_artifact(
    conn: sqlite3.Connection,
    artifact_id: str,
    *,
    de_sources: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """Verify every lineage node, including when no run was specified by the caller."""
    pending = [artifact_id]
    graph: dict[str, set[str]] = {}
    session = producer = None
    while pending:
        aid = pending.pop()
        if aid in graph:
            continue
        row = conn.execute("SELECT * FROM artifacts WHERE artifact_id=?", (aid,)).fetchone()
        if row is None or (session is not None and row["session_id"] != session):
            raise QuarantinedOutput
        if session is None:
            session = str(row["session_id"])
            withdrawn = compute_withdrawals(conn, session)
        if ("artifact", aid) in withdrawn:
            raise WithdrawnCompute
        parents = {
            str(p[0])
            for p in conn.execute(
                "SELECT parent_artifact_id FROM artifact_lineage WHERE child_artifact_id=?", (aid,)
            )
        }
        rid, graph[aid] = _artifact_binding(conn, row, parents, de_sources)
        if aid == artifact_id:
            producer = rid
        pending.extend(graph[aid])
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise QuarantinedOutput from exc
    return producer


def current_artifact_rows(
    conn: sqlite3.Connection, rows: list[sqlite3.Row]
) -> list[dict[str, Any]]:
    """Keep diagnostics in custody, outside Studio's inventory of usable artifacts."""
    visible = []
    for row in rows:
        try:
            producer = require_current_artifact(conn, row["artifact_id"])
        except (QuarantinedOutput, WithdrawnCompute):
            continue
        visible.append({**dict(row), "producer_run_id": producer})
    return visible
