"""Custody-verified Companion Studio report assembly and deterministic package export."""

from __future__ import annotations

import io
import math
import os
import re
import stat
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from devharness.custody.canonical import canonical_json_bytes, parse_strict_json, sha256_bytes
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import evaluate_stopping
from devharness.custody.fs import FILE_FLAGS
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy
from devharness.interfaces.workspace_ops import (
    WorkspaceKernelService,
    read_tabular_file,
    sanitize_finite_records,
    sanitize_finite_value,
)

_TABULAR_FORMATS = frozenset({"csv", "tsv", "parquet", "pq", "arrow", "ipc"})
_FIGURE_FORMATS = frozenset({"png", "svg", "pdf"})
_TIER_RANK = {"none": 0, "L1": 1, "L2": 2, "L3": 3}
_TIER_LABELS = {
    "L3": "L3 · Corroborated",
    "L2": "L2 · Calibrated",
    "L1": "L1 · Execution verified",
    "none": "Pending",
}
_FIXED_ZIP_TIME = (2025, 1, 1, 0, 0, 0)
_MAX_PROVENANCE_SIDECAR_BYTES = 1024 * 1024
_MAX_PREVIEW_TABLE_BYTES = 128 * 1024
_MAX_PREVIEW_TABLES = 3
_MAX_PREVIEW_ROWS = 12
_MAX_PREVIEW_COLS = 8


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = parse_strict_json(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _stat_workspace_file(
    ops: WorkspaceKernelService,
    rel_path: str,
) -> tuple[Path | None, int | None]:
    try:
        resolved = ops.resolve_ws_path(rel_path, allow_managed_state=True)
    except (PermissionError, ValueError, OSError):
        return None, None
    try:
        fd = os.open(resolved, FILE_FLAGS | os.O_RDONLY)
    except OSError:
        return None, None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, None
        return resolved, int(info.st_size)
    finally:
        os.close(fd)


def _read_provenance_sidecar(fig_path: Path) -> dict[str, Any]:
    sidecar = Path(f"{fig_path}.provenance.json")
    try:
        if sidecar.is_symlink() or not sidecar.is_file():
            return {}
        fd = os.open(sidecar, FILE_FLAGS | os.O_RDONLY)
    except OSError:
        return {}
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_PROVENANCE_SIDECAR_BYTES:
            return {}
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(_MAX_PROVENANCE_SIDECAR_BYTES + 1)
    except OSError:
        return {}
    if len(raw) > _MAX_PROVENANCE_SIDECAR_BYTES:
        return {}
    try:
        parsed = parse_strict_json(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _representation_label(
    *,
    measurement_class: str,
    count_1_verified: bool,
    fmt: str,
    meta: dict[str, Any],
    name: str,
) -> str:
    if count_1_verified and measurement_class == "raw_integer_counts":
        return "Raw integer counts (COUNT-1)"
    if count_1_verified and measurement_class == "length_scaled_expected_counts":
        return "Length-scaled expected counts (COUNT-1)"
    if measurement_class == "ambient_adjusted_counts":
        return "Ambient-adjusted counts"
    if measurement_class == "continuous_normalized":
        low_name = name.lower()
        reasons = meta.get("reasons")
        reason_str = " ".join(str(x).lower() for x in reasons) if isinstance(reasons, list) else ""
        if fmt.lower() == "h5ad" and ("integrated" in low_name or "latent" in reason_str):
            return "Integrated latent or graph"
        return "Continuous / normalized"
    if measurement_class == "metadata_only":
        return "Metadata table"
    if measurement_class == "plot_spec":
        return "Exported figure"
    return "Derived result"


def _sanitize_table_cell(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, bytes):
        try:
            return val.decode("utf-8")
        except UnicodeDecodeError:
            return "<binary>"
    cleaned = sanitize_finite_value(val)
    if isinstance(cleaned, (str, int, float, bool)) or cleaned is None:
        return cleaned
    return str(cleaned)


def _extract_literature_citations(conn: Any, session_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE kind = 'literature_search' AND session_id IN (?, '_workspace') "
        "ORDER BY seq DESC",
        (session_id,),
    ).fetchall()
    seen: set[tuple[str, str]] = set()
    citations: list[dict[str, Any]] = []
    for row in rows:
        payload = _parse_json_obj(row["payload_json"])
        provider = str(payload.get("provider") or "")
        raw_items = payload.get("results") or payload.get("items") or payload.get("citations") or []
        if not isinstance(raw_items, list):
            continue
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            doi = str(item.get("doi") or "").strip()
            pmid = str(item.get("pmid") or "").strip()
            ident = doi or pmid or str(item.get("identifier") or item.get("id") or "").strip()
            dedup_key = (title.casefold(), ident.casefold())
            if not (title or ident) or dedup_key in seen:
                continue
            seen.add(dedup_key)
            url = str(item.get("url") or "").strip()
            if not url and doi:
                url = doi if doi.startswith("https://") else f"https://doi.org/{doi}"
            elif not url and pmid:
                url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
            citations.append(
                {
                    "title": title or ident,
                    "authors": str(item.get("authors") or ""),
                    "year": str(item.get("year") or item.get("pubYear") or ""),
                    "journal": str(item.get("journal") or ""),
                    "identifier": ident,
                    "url": url,
                    "provider": provider or str(item.get("provider") or ""),
                }
            )
    return citations


def _process_aim_rows(
    aim_rows: list[Any], *, session_title: str
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
    str | None,
    str,
]:
    aims: list[dict[str, Any]] = []
    estimands: list[str] = []
    provenance_notes: list[str] = []
    abstained_aims: list[dict[str, Any]] = []
    unmet_gates: list[str] = []

    for r in aim_rows:
        defn = _parse_json_obj(r["definition_json"])
        outcome_obj = _parse_json_obj(r["outcome_json"])
        raw_gates = outcome_obj.get("blocking_gates")
        gates = [str(g) for g in raw_gates] if isinstance(raw_gates, list) else []
        est = str(r["estimand"] or "").strip()
        if est and est not in estimands:
            estimands.append(est)
        src_note = defn.get("cohort_and_parameters_source")
        if (
            isinstance(src_note, str)
            and src_note.strip()
            and src_note.strip() not in provenance_notes
        ):
            provenance_notes.append(src_note.strip())
        item = {
            "aim_id": str(r["aim_id"]),
            "kind": str(r["kind"]),
            "question": str(r["question"]),
            "estimand": est,
            "claim_type": str(r["claim_type"]),
            "epistemic_state": str(r["epistemic_state"]),
            "claim_tier": str(r["claim_tier"]),
            "disposition": str(r["disposition"]),
            "blocking_gates": gates,
        }
        aims.append(item)
        if item["epistemic_state"] == "E_ABSTAIN":
            abstained_aims.append(
                {
                    "aim_id": item["aim_id"],
                    "question": item["question"],
                    "blocking_gates": gates,
                }
            )
        for gate in gates:
            if gate not in unmet_gates:
                unmet_gates.append(gate)

    headline = session_title
    sealed_aims = [a for a in aims if a["epistemic_state"] == "E6"]
    active_aims = [a for a in aims if a["epistemic_state"] != "E_ABSTAIN"]
    if sealed_aims:
        headline = sealed_aims[0]["question"]
    elif active_aims:
        headline = active_aims[0]["question"]
    elif aims:
        headline = aims[0]["question"]

    design_parts: list[str] = []
    if estimands:
        design_parts.append("; ".join(estimands))
    if provenance_notes:
        design_parts.append(" ".join(provenance_notes))
    design_summary = " ".join(design_parts) if design_parts else None
    return aims, abstained_aims, unmet_gates, design_summary, headline


def _build_figure_card(
    *,
    session_id: str,
    aid: str,
    rel_path: str,
    fmt_low: str,
    sha: str,
    name: str,
    meta: dict[str, Any],
    resolved_path: Path | None,
) -> dict[str, Any]:
    sidecar = _read_provenance_sidecar(resolved_path) if resolved_path else {}
    hdr = sidecar.get("epistemic_header")
    hdr_obj = hdr if isinstance(hdr, dict) else {}
    plot_id = str(sidecar.get("plot_id") or Path(rel_path).stem or aid)
    title = str(sidecar.get("title") or meta.get("title") or name)
    chart_type = str(sidecar.get("chart_type") or meta.get("chart_type") or fmt_low)
    universe = hdr_obj.get("tested_universe_size")
    unit = hdr_obj.get("biological_unit_count", hdr_obj.get("observation_count"))
    ev_level = str(hdr_obj.get("evidence_level") or meta.get("evidence_level") or "")
    ep_status = str(hdr_obj.get("epistemic_status") or meta.get("epistemic_status") or "")
    return {
        "artifact_id": aid,
        "plot_id": plot_id,
        "title": title,
        "chart_type": chart_type,
        "format": fmt_low,
        "universe": int(universe) if isinstance(universe, (int, float)) else None,
        "unit": int(unit) if isinstance(unit, (int, float)) else None,
        "evidence_level": ev_level or None,
        "epistemic_status": ep_status or None,
        "figure_sha256": sha,
        "provenance_sha256": str(sidecar.get("provenance_sha256") or "") or None,
        "url": f"/api/sessions/{session_id}/figures/{aid}",
    }


def _read_table_preview(
    *,
    ops: WorkspaceKernelService,
    session_id: str,
    aid: str,
    name: str,
) -> dict[str, Any] | None:
    try:
        tpath, _ = ops.resolve_artifact(aid, session_id=session_id)
        df = read_tabular_file(tpath)
    except (FileNotFoundError, PermissionError, ValueError, OSError):
        return None
    if df.empty or len(df.columns) == 0:
        return None
    selected_cols = [str(c) for c in list(df.columns)[:_MAX_PREVIEW_COLS]]
    sliced = df[selected_cols].iloc[:_MAX_PREVIEW_ROWS]
    clean_rows = sanitize_finite_records(
        [
            {c: _sanitize_table_cell(row[c]) for c in selected_cols}
            for row in sliced.to_dict(orient="records")
        ]
    )
    return {
        "artifact_id": aid,
        "name": name,
        "total_rows": int(len(df)),
        "total_columns": int(len(df.columns)),
        "columns": selected_cols,
        "rows": clean_rows,
    }


def _collect_artifact_sections(
    *,
    art_rows: list[Any],
    ops: WorkspaceKernelService,
    session_id: str,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    datasets: list[dict[str, Any]] = []
    inventory: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    table_previews: list[dict[str, Any]] = []

    for r in art_rows:
        aid = str(r["artifact_id"])
        rel_path = str(r["relative_path"])
        fmt = str(r["format"])
        fmt_low = fmt.lower()
        meas_class = str(r["measurement_class"])
        count_1 = bool(int(r["count_1_verified"]))
        source_lane = str(r["source_lane"])
        meta = _parse_json_obj(r["metadata_json"])
        name = Path(rel_path).name or aid
        resolved_path, disk_size = _stat_workspace_file(ops, rel_path)
        meta_bytes = meta.get("bytes")
        size_bytes = (
            disk_size
            if disk_size is not None
            else (int(meta_bytes) if isinstance(meta_bytes, (int, float)) else None)
        )
        n_obs = meta.get("n_obs", meta.get("n_rows"))
        n_vars = meta.get("n_vars")
        if n_vars is None and isinstance(meta.get("columns"), list):
            n_vars = len(meta["columns"])

        inventory.append(
            {
                "artifact_id": aid,
                "name": name,
                "relative_path": rel_path,
                "format": fmt,
                "measurement_class": meas_class,
                "count_1_verified": count_1,
                "source_lane": source_lane,
                "size_bytes": size_bytes,
                "sha256": str(r["sha256"]),
                "created_at": str(r["created_at"]),
            }
        )

        if source_lane == "intake":
            datasets.append(
                {
                    "artifact_id": aid,
                    "name": name,
                    "format": fmt.upper(),
                    "n_obs": int(n_obs) if isinstance(n_obs, (int, float)) else None,
                    "n_vars": int(n_vars) if isinstance(n_vars, (int, float)) else None,
                    "representation": _representation_label(
                        measurement_class=meas_class,
                        count_1_verified=count_1,
                        fmt=fmt,
                        meta=meta,
                        name=name,
                    ),
                    "measurement_class": meas_class,
                    "count_1_verified": count_1,
                    "size_bytes": size_bytes,
                    "sha256": str(r["sha256"]),
                }
            )

        if meas_class == "plot_spec" or fmt_low in _FIGURE_FORMATS:
            figures.append(
                _build_figure_card(
                    session_id=session_id,
                    aid=aid,
                    rel_path=rel_path,
                    fmt_low=fmt_low,
                    sha=str(r["sha256"]),
                    name=name,
                    meta=meta,
                    resolved_path=resolved_path,
                )
            )

        if source_lane != "intake" and fmt_low in _TABULAR_FORMATS:
            cols = (
                [str(c) for c in meta["columns"]] if isinstance(meta.get("columns"), list) else None
            )
            tables.append(
                {
                    "artifact_id": aid,
                    "name": name,
                    "format": fmt_low,
                    "n_rows": int(n_obs) if isinstance(n_obs, (int, float)) else None,
                    "columns": cols,
                    "size_bytes": size_bytes,
                    "sha256": str(r["sha256"]),
                }
            )
            if (
                len(table_previews) < _MAX_PREVIEW_TABLES
                and size_bytes is not None
                and size_bytes <= _MAX_PREVIEW_TABLE_BYTES
            ):
                prev = _read_table_preview(ops=ops, session_id=session_id, aid=aid, name=name)
                if prev is not None:
                    table_previews.append(prev)

    return datasets, inventory, figures, tables, table_previews


def _process_plans_and_runs(
    plan_rows: list[Any], run_rows: list[Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    methods: list[dict[str, Any]] = []
    for r in plan_rows:
        plan_obj = _parse_json_obj(r["plan_json"])
        code_sha = plan_obj.get("code_sha256")
        raw_params = plan_obj.get("parameters")
        params = raw_params if isinstance(raw_params, dict) else {}
        methods.append(
            {
                "plan_id": str(r["plan_id"]),
                "aim_id": str(r["aim_id"]) if r["aim_id"] is not None else None,
                "kernel_id": str(r["kernel_id"]),
                "purpose": str(r["purpose"]),
                "execution_lane": str(r["execution_lane"]),
                "calibration_status": str(r["calibration_status"]),
                "plan_sha256": str(r["plan_sha256"]),
                "code_sha256": str(code_sha) if isinstance(code_sha, str) and code_sha else None,
                "parameters": params,
                "created_at": str(r["created_at"]),
            }
        )

    runs: list[dict[str, Any]] = []
    completed_runs: list[dict[str, Any]] = []
    for r in run_rows:
        rec_obj = _parse_json_obj(r["receipt_json"])
        raw_err = rec_obj.get("error")
        err_line = (
            str(raw_err).splitlines()[-1][:240]
            if isinstance(raw_err, str) and raw_err.strip()
            else None
        )
        run_item = {
            "run_id": str(r["run_id"]),
            "plan_id": str(r["plan_id"]),
            "status": str(r["status"]),
            "backend": str(r["backend"]),
            "evidence_tier": str(r["evidence_tier"]),
            "receipt_sha256": str(r["receipt_sha256"]) if r["receipt_sha256"] else None,
            "error": err_line,
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }
        runs.append(run_item)
        if run_item["status"] == "completed":
            completed_runs.append(run_item)
    return methods, runs, completed_runs


def _process_reviews_and_tier(
    *,
    review_rows: list[Any],
    aims: list[dict[str, Any]],
    abstained_aims: list[dict[str, Any]],
    completed_runs: list[dict[str, Any]],
    stopping: dict[str, Any],
    unmet_gates: list[str],
) -> tuple[list[dict[str, Any]], str, str, str, bool]:
    reviews: list[dict[str, Any]] = []
    for r in review_rows:
        rep_obj = _parse_json_obj(r["report_json"])
        raw_holds = rep_obj.get("holds")
        holds = [str(h) for h in raw_holds] if isinstance(raw_holds, list) else []
        for h in holds:
            if h not in unmet_gates:
                unmet_gates.append(h)
        reviews.append(
            {
                "review_id": str(r["review_id"]),
                "aim_id": str(r["aim_id"]),
                "run_id": str(r["run_id"]) if r["run_id"] is not None else None,
                "verdict": str(r["verdict"]),
                "claim_tier": str(r["claim_tier"]),
                "stale": bool(int(r["stale"])),
                "holds": holds,
                "report_sha256": str(r["report_sha256"]),
                "created_at": str(r["created_at"]),
            }
        )

    sealed_aims = [a for a in aims if a["epistemic_state"] == "E6"]
    if sealed_aims:
        outcome = "Completed"
        best_tier = max(
            (a["claim_tier"] for a in sealed_aims if a["claim_tier"] in _TIER_RANK),
            key=lambda t: _TIER_RANK[t],
            default="none",
        )
        provisional = False
    elif aims and len(abstained_aims) == len(aims):
        outcome = "Abstained"
        best_tier = "none"
        provisional = False
    else:
        outcome = "In Progress"
        best_tier = max(
            (r["evidence_tier"] for r in completed_runs if r["evidence_tier"] in _TIER_RANK),
            key=lambda t: _TIER_RANK[t],
            default="none",
        )
        provisional = best_tier != "none"

    if best_tier not in _TIER_LABELS:
        best_tier = "none"
    ev_label = _TIER_LABELS[best_tier]
    if provisional and best_tier != "none":
        ev_label = f"{ev_label} (provisional)"

    for reason in stopping.get("reasons", []) if isinstance(stopping, dict) else []:
        rs = str(reason)
        if rs and rs not in unmet_gates:
            unmet_gates.append(rs)

    return reviews, outcome, best_tier, ev_label, provisional


def build_session_report(
    *,
    policy: WorkspacePolicy,
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    ops: WorkspaceKernelService,
    session_id: str,
    read_only: bool,
    scrub_fn: Callable[[Any], Any],
) -> dict[str, Any]:
    """Assemble a custody-verified report payload for a Studio session."""
    with ledger.transaction() as conn:
        srow = conn.execute(
            "SELECT session_id, title, workspace_mode, revision, created_at, updated_at "
            "FROM sessions WHERE session_id = ? AND session_id != '_workspace'",
            (session_id,),
        ).fetchone()
        if srow is None:
            raise KeyError(f"Unknown session: {session_id}")

        aim_rows = conn.execute(
            "SELECT aim_id, kind, question, estimand, claim_type, epistemic_state, "
            "claim_tier, disposition, definition_json, outcome_json "
            "FROM aims WHERE session_id = ? ORDER BY rowid ASC",
            (session_id,),
        ).fetchall()
        art_rows = conn.execute(
            "SELECT artifact_id, relative_path, sha256, format, measurement_class, "
            "count_1_verified, source_lane, metadata_json, created_at "
            "FROM artifacts WHERE session_id = ? ORDER BY created_at ASC, artifact_id ASC",
            (session_id,),
        ).fetchall()
        plan_rows = conn.execute(
            "SELECT plan_id, aim_id, kernel_id, purpose, execution_lane, calibration_status, "
            "plan_json, plan_sha256, created_at "
            "FROM plans WHERE session_id = ? ORDER BY created_at DESC",
            (session_id,),
        ).fetchall()
        run_rows = conn.execute(
            "SELECT run_id, plan_id, status, backend, evidence_tier, receipt_json, "
            "receipt_sha256, created_at, updated_at "
            "FROM runs WHERE session_id = ? ORDER BY created_at DESC",
            (session_id,),
        ).fetchall()
        review_rows = conn.execute(
            "SELECT review_id, aim_id, run_id, verdict, claim_tier, stale, report_json, "
            "report_sha256, created_at "
            "FROM critic_reviews WHERE session_id = ? ORDER BY created_at DESC",
            (session_id,),
        ).fetchall()
        approval_rows = conn.execute(
            "SELECT a.approval_id, a.plan_id, a.signer_id, a.role, a.key_id, a.verified_at "
            "FROM approvals a JOIN plans p ON a.plan_id = p.plan_id "
            "WHERE p.session_id = ? ORDER BY a.verified_at DESC",
            (session_id,),
        ).fetchall()
        citations = _extract_literature_citations(conn, session_id)

    stopping = evaluate_stopping(ledger, session_id=session_id)
    ok_chain, n_events, head_sha = ledger.verify_chain()
    ok_dag, n_nodes = dag.verify_root()

    aims, abstained_aims, unmet_gates, design_summary, headline = _process_aim_rows(
        aim_rows, session_title=str(srow["title"] or session_id)
    )
    datasets, inventory, figures, tables, table_previews = _collect_artifact_sections(
        art_rows=art_rows, ops=ops, session_id=session_id
    )
    expr_datasets = [d for d in datasets if d["measurement_class"] != "metadata_only"]
    subtitle_datasets = [str(d["name"]) for d in (expr_datasets if expr_datasets else datasets)]

    methods, runs, completed_runs = _process_plans_and_runs(plan_rows, run_rows)
    reviews, outcome, best_tier, ev_label, provisional = _process_reviews_and_tier(
        review_rows=review_rows,
        aims=aims,
        abstained_aims=abstained_aims,
        completed_runs=completed_runs,
        stopping=stopping,
        unmet_gates=unmet_gates,
    )
    approvals = [
        {
            "approval_id": str(r["approval_id"]),
            "plan_id": str(r["plan_id"]),
            "signer_id": str(r["signer_id"]),
            "signer_role": str(r["role"]),
            "key_id": str(r["key_id"]),
            "created_at": str(r["verified_at"]),
        }
        for r in approval_rows
    ]

    report_raw: dict[str, Any] = {
        "ok": True,
        "read_only": read_only,
        "workspace_mode": policy.workspace_mode,
        "workspace_id": policy.workspace_id,
        "session": {
            "session_id": str(srow["session_id"]),
            "title": str(srow["title"]),
            "workspace_mode": str(srow["workspace_mode"]),
            "revision": int(srow["revision"]),
            "created_at": str(srow["created_at"]),
            "updated_at": str(srow["updated_at"]),
        },
        "headline": headline,
        "subtitle_datasets": subtitle_datasets,
        "kpis": {
            "outcome": outcome,
            "evidence_tier": best_tier,
            "evidence_label": ev_label,
            "evidence_provisional": provisional,
            "datasets": len(datasets),
            "completed_analyses": len(completed_runs),
            "figures": len(figures),
            "verified_citations": len(citations),
        },
        "data_and_design": {
            "datasets": datasets,
            "design_and_estimand": design_summary,
            "artifact_inventory": inventory,
        },
        "questions": aims,
        "methods": methods,
        "findings_and_figures": {
            "runs": runs,
            "figures": figures,
            "tables": tables,
            "table_previews": table_previews,
        },
        "conclusions_and_uncertainty": {
            "highest_evidence_tier": best_tier,
            "evidence_label": ev_label,
            "evidence_provisional": provisional,
            "stopping": stopping,
            "abstained_aims": abstained_aims,
            "reviews": reviews,
            "unmet_gates": unmet_gates,
            "clinical_release_allowed": False,
        },
        "references": {
            "citations": citations,
            "custody": {
                "ledger_verified": ok_chain,
                "ledger_events": n_events,
                "ledger_head_sha256": head_sha,
                "dag_verified": ok_dag,
                "dag_nodes": n_nodes,
                "approvals": approvals,
            },
        },
        "clinical_release_allowed": False,
    }
    scrubbed = scrub_fn(report_raw)
    if isinstance(scrubbed, dict):
        scrubbed["clinical_release_allowed"] = False
        conclusions = scrubbed.get("conclusions_and_uncertainty")
        if isinstance(conclusions, dict):
            conclusions["clinical_release_allowed"] = False
    return dict(scrubbed) if isinstance(scrubbed, dict) else report_raw


def _write_zip_entry(
    zf: zipfile.ZipFile,
    arcname: str,
    data: bytes,
    sha256sums: dict[str, str],
) -> None:
    info = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, data)
    sha256sums[arcname] = sha256_bytes(data)


def _safe_zip_component(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", Path(raw).name).lstrip(".")
    return cleaned[:96] or "artifact"


def build_session_package_zip(
    *,
    report: dict[str, Any],
    ops: WorkspaceKernelService,
    session_id: str,
    max_file_bytes: int = 25 * 1024 * 1024,
    max_total_bytes: int = 100 * 1024 * 1024,
) -> tuple[bytes, str]:
    """Build a custody-verified research package ZIP with SHA256SUMS.json."""
    buf = io.BytesIO()
    sha256sums: dict[str, str] = {}
    bundled_files: list[dict[str, Any]] = []
    referenced_inputs: list[dict[str, Any]] = []
    bundled_bytes = 0

    data_and_design = report.get("data_and_design")
    inventory = (
        data_and_design.get("artifact_inventory", []) if isinstance(data_and_design, dict) else []
    )
    references = report.get("references")
    custody = references.get("custody", {}) if isinstance(references, dict) else {}

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_zip_entry(zf, "report.json", canonical_json_bytes(report), sha256sums)
        _write_zip_entry(
            zf,
            "custody_verification.json",
            canonical_json_bytes({"custody": custody, "clinical_release_allowed": False}),
            sha256sums,
        )

        for item in inventory:
            if not isinstance(item, dict):
                continue
            aid = str(item.get("artifact_id") or "")
            if not aid:
                continue
            path, expected_sha = ops.resolve_artifact(aid, session_id=session_id)
            file_size = int(path.stat().st_size)
            source_lane = str(item.get("source_lane") or "")
            meas_class = str(item.get("measurement_class") or "")
            fmt = str(item.get("format") or "").lower()
            safe_name = _safe_zip_component(str(item.get("name") or path.name))

            if source_lane == "intake":
                referenced_inputs.append(
                    {
                        "artifact_id": aid,
                        "name": safe_name,
                        "sha256": expected_sha,
                        "size_bytes": file_size,
                        "reason": "intake_reference_only",
                    }
                )
                continue
            if file_size > max_file_bytes or bundled_bytes + file_size > max_total_bytes:
                referenced_inputs.append(
                    {
                        "artifact_id": aid,
                        "name": safe_name,
                        "sha256": expected_sha,
                        "size_bytes": file_size,
                        "reason": "exceeds_package_size_cap",
                    }
                )
                continue

            is_fig = meas_class == "plot_spec" or fmt in _FIGURE_FORMATS
            arcname = f"{'figures' if is_fig else 'tables'}/{aid}_{safe_name}"
            file_bytes = path.read_bytes()
            bundled_bytes += len(file_bytes)
            _write_zip_entry(zf, arcname, file_bytes, sha256sums)
            bundled_files.append(
                {
                    "artifact_id": aid,
                    "path": arcname,
                    "sha256": expected_sha,
                    "size_bytes": len(file_bytes),
                }
            )

            sidecar = Path(f"{path}.provenance.json")
            if sidecar.exists() and not sidecar.is_symlink() and sidecar.is_file():
                if int(sidecar.stat().st_size) <= _MAX_PROVENANCE_SIDECAR_BYTES:
                    sidecar_bytes = sidecar.read_bytes()
                    _write_zip_entry(zf, f"{arcname}.provenance.json", sidecar_bytes, sha256sums)

        manifest = {
            "schema_version": "devharness.package/2",
            "session_id": session_id,
            "bundled_files": bundled_files,
            "referenced_inputs": referenced_inputs,
            "clinical_release_allowed": False,
        }
        _write_zip_entry(zf, "MANIFEST.json", canonical_json_bytes(manifest), sha256sums)
        info = zipfile.ZipInfo(filename="SHA256SUMS.json", date_time=_FIXED_ZIP_TIME)
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(
            info,
            canonical_json_bytes({"files": sha256sums, "clinical_release_allowed": False}),
        )

    return buf.getvalue(), f"{_safe_zip_component(session_id)}-research-package.zip"
