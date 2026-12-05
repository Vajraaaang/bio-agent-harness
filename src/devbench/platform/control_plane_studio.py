"""Read-only Companion Studio projection and verification for 13-tool MCP sessions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from collections import Counter
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Any

from devbench.core._files import hash_bounded_file, read_bounded_file, read_bounded_json
from devbench.engine.partition_authority import embargoed
from devbench.engine.scientific_authority import _row, verify_frozen_plan
from devbench.engine.workflow_operations import (
    LEDGER_NAME,
    OperationBlocked,
    WorkflowOperationLedger,
)

from .plugin_jobs import JobStore, _orphaned_worker, canonical, digest

_SESSION_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ERROR_CODE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_PUBLIC = frozenset({"public", "synthetic"})
_ACTIVE_STATUS = frozenset({"queued", "starting", "running", "finishing", "cancelling"})
_SESSION_LIMIT = 32
_PLAN_LIMIT = 24
_PACKAGE_LIMIT = 4
_DOCUMENT_LIMIT = 64 * 1024
_PACKAGE_METADATA_LIMIT = 512 * 1024
_MANIFEST_LIMIT = 1024 * 1024
_SIDECAR_LIMIT = 4 * 1024 * 1024
_PNG_LIMIT = 8 * 1024 * 1024
_SCRIPT_LIMIT = 512 * 1024
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _basename(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return ""
    return Path(value.replace("\\", "/")).name[:180]


def _error_code(value: Any, default: str = "control_plane_worker_failed") -> str:
    if isinstance(value, str) and _ERROR_CODE.fullmatch(value):
        return value
    return default


def _ledger_path(app: Any) -> Path | None:
    scientific = getattr(app, "scientific", None)
    root = getattr(scientific, "root", None)
    if isinstance(root, Path):
        path = root / LEDGER_NAME
    else:
        workspace = getattr(app, "workspace", None)
        if not isinstance(workspace, Path):
            return None
        path = workspace / "methods" / LEDGER_NAME
    if path.is_symlink():
        raise ValueError("Scientific workflow ledger cannot be a symlink")
    return path if path.exists() else None


def _open_readonly_ledger(app: Any) -> WorkflowOperationLedger | None:
    path = _ledger_path(app)
    if path is None:
        return None
    return WorkflowOperationLedger(path, readonly=True)


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def is_control_plane_session(app: Any, session_id: str) -> bool:
    """Return True when session_id belongs to the 13-tool MCP control plane."""
    if not isinstance(session_id, str) or _SESSION_ID.fullmatch(session_id) is None:
        return False
    try:
        ledger = _open_readonly_ledger(app)
    except ValueError:
        return False
    if ledger is None:
        return False
    try:
        return bool(
            ledger._read(
                lambda db: _has_table(db, "mcp_sessions")
                and db.execute(
                    "SELECT 1 FROM mcp_sessions WHERE session_id=?", (session_id,)
                ).fetchone()
                is not None
            )
        )
    except sqlite3.DatabaseError:
        return False


def _session_privacy(
    db: sqlite3.Connection,
    workspace: Path,
    sid: str,
    digests: tuple[str, ...] = (),
) -> tuple[str, bool]:
    from devbench.mcp.context import guarded_digest, roots_query

    from .plugin_workflows import studio_job_readback

    row = db.execute(
        "SELECT classification FROM mcp_sessions WHERE session_id=?", (sid,)
    ).fetchone()
    if row is None:
        raise KeyError("Unknown control-plane session")
    classification = str(row["classification"])
    if classification not in _PUBLIC or guarded_digest(db, sid, digests):
        return (
            "private" if classification in _PUBLIC else classification,
            True,
        )
    roots = {
        item[0]
        for item in roots_query(db, sid, digests, "SELECT sha256 FROM ancestry")
        if isinstance(item[0], str)
    }
    if roots:
        try:
            with studio_job_readback(workspace) as plugin_db:
                if plugin_db is not None and JobStore._has_private_input(
                    plugin_db, roots, session_id=sid
                ):
                    return "private", True
        except (PermissionError, sqlite3.DatabaseError):
            # Fail closed if the companion job store is unreadable.
            return "private", True
    return classification, False


def _require_studio_access(app: Any, *, is_private: bool) -> None:
    if is_private and (
        getattr(app, "offline_only", False) is not True
        or getattr(app, "evidence_delivery", None) is not None
    ):
        raise PermissionError("Private session requires offline Studio")


def _check_foreign_embargo(app: Any, hashes: set[str]) -> None:
    if not hashes:
        return
    from devbench.analysis.scientific_publication import _visible_publication_ledgers
    from devbench.engine.scientific_authority import check_schema

    owned = _ledger_path(app)
    owned_resolved = owned.resolve() if owned is not None else None
    owner = getattr(app, "scientific", None) or app
    for path in _visible_publication_ledgers(owner):
        if owned_resolved is not None and path == owned_resolved:
            continue
        other = WorkflowOperationLedger(path, readonly=True)
        with other._database() as db:
            db.execute("BEGIN")
            if check_schema(db) and any(embargoed(db, sha) for sha in hashes):
                raise PermissionError("publication_source_withheld")


def _check_broker_source(
    ledger: WorkflowOperationLedger, db: sqlite3.Connection, sid: str, sha: str
) -> None:
    from devbench.analysis.evidence_access import AccessDenied, EvidenceBroker
    from devbench.engine.scientific_authority import check_schema
    from devbench.mcp.joint_multiplicity import seal_denied

    if seal_denied(db, sha):
        raise OperationBlocked("thesis_joint_bh_member_unpublished")
    if embargoed(db, sha):
        raise PermissionError("publication_source_withheld")
    if not _has_table(db, "mcp_broker_sources"):
        return
    rows = db.execute(
        "SELECT source_id, context_id FROM mcp_broker_sources "
        "WHERE session_id=? AND sha256=?",
        (sid, sha),
    ).fetchall()
    if not rows:
        raise OperationBlocked("input_scope_violation")
    if not check_schema(db) or not _has_table(db, "scientific_disclosure_schema"):
        raise PermissionError("publication_source_withheld")
    # Re-use broker's read-only delivery check against the already-open snapshot.
    broker = EvidenceBroker.__new__(EvidenceBroker)
    broker.authority = ledger.scientific
    for row in rows:
        try:
            broker._check_delivery(
                db, row["context_id"], row["source_id"], sid, "scientist"
            )
        except AccessDenied as error:
            raise PermissionError("publication_source_withheld") from error


def _relative_run_path(
    candidate: Path, run_root: Path, runs_base: Path
) -> tuple[Path, Path]:
    for base in (run_root, runs_base):
        try:
            rel = candidate.relative_to(base)
        except ValueError:
            continue
        if any(part in ("", ".", "..") for part in rel.parts):
            raise OperationBlocked("input_scope_violation")
        return base, rel
    raise OperationBlocked("input_scope_violation")


def _safe_run_file(workspace: Path, run_id: str, raw_path: str) -> Path:
    runs_base = workspace / "runs" / run_id
    try:
        run_root = runs_base.resolve(strict=True)
        workspace_resolved = workspace.resolve(strict=True)
    except FileNotFoundError as error:
        raise OperationBlocked("verified_receipt_unavailable") from error
    if not run_root.is_relative_to(workspace_resolved):
        raise OperationBlocked("input_scope_violation")
    candidate = Path(raw_path)
    if candidate.is_symlink():
        raise OperationBlocked("input_scope_violation")
    cur, rel = _relative_run_path(candidate, run_root, runs_base)
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise OperationBlocked("input_scope_violation")
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.lstat()
    except FileNotFoundError as error:
        raise OperationBlocked("verified_receipt_unavailable") from error
    if (
        not resolved.is_relative_to(run_root)
        or resolved != run_root / rel
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
    ):
        raise OperationBlocked("input_scope_violation")
    return resolved


def _sealed_record_id(run_id: str, status: str) -> str:
    return f"mcp-receipt-{run_id}-{status}"


def _load_sealed_receipt(
    workspace: Path, db: sqlite3.Connection, sid: str, run_row: sqlite3.Row
) -> tuple[dict[str, Any], str]:
    rid = run_row["run_id"]
    if _SESSION_ID.fullmatch(rid or "") is None:
        raise OperationBlocked("plan_identity_mismatch")
    if not run_row["receipt_json"]:
        raise OperationBlocked("verified_receipt_unavailable")
    retained = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id=?",
        (sid, _sealed_record_id(rid, "completed")),
    ).fetchone()
    if retained is None:
        raise OperationBlocked("verified_receipt_unavailable")
    record = _row(retained)["record"]["state"]
    receipt = json.loads(run_row["receipt_json"])
    receipt_sha = digest(receipt)
    mismatched = (
        not isinstance(receipt, dict)
        or receipt_sha != record.get("receipt_sha256")
        or receipt.get("replay_bundle_sha256") != record.get("replay_bundle_sha256")
        or receipt.get("clinical_release_allowed") is not False
        or any(
            receipt.get(key) != run_row[key]
            for key in ("session_id", "run_id", "plan_id", "plan_sha256", "status")
        )
    )
    if mismatched:
        raise OperationBlocked("verified_receipt_unavailable")
    manifest_path = workspace / "runs" / rid / "control-plane" / "manifest.json"
    _safe_run_file(workspace, rid, str(manifest_path))
    manifest_bytes = read_bounded_file(manifest_path, _MANIFEST_LIMIT)
    if hashlib.sha256(manifest_bytes).hexdigest() != record["replay_bundle_sha256"]:
        raise OperationBlocked("verified_receipt_unavailable")
    return receipt, receipt_sha


def _verify_receipt_outputs(
    ledger: WorkflowOperationLedger,
    db: sqlite3.Connection,
    workspace: Path,
    sid: str,
    rid: str,
    receipt: dict[str, Any],
    *,
    is_private: bool,
) -> tuple[dict[str, Path], set[str], set[str]]:
    from devbench.mcp.joint_multiplicity import seal_denied

    verified_paths: dict[str, Path] = {}
    output_hashes: set[str] = set()
    host_outputs: set[str] = set()
    for ref in (receipt.get("outputs") or {}).values():
        if not isinstance(ref, dict):
            raise OperationBlocked("verified_receipt_unavailable")
        aid = ref.get("artifact_id")
        sha = ref.get("sha256")
        size_bytes = ref.get("size_bytes")
        if (
            not isinstance(aid, str)
            or not isinstance(sha, str)
            or type(size_bytes) is not int
        ):
            raise OperationBlocked("verified_receipt_unavailable")
        art = db.execute(
            "SELECT path,sha256,status,detail_json,producer_step_id FROM mcp_artifacts "
            "WHERE session_id=? AND artifact_id=?",
            (sid, aid),
        ).fetchone()
        if (
            art is None
            or art["sha256"] != sha
            or art["status"] not in {"current", "stale"}
        ):
            raise OperationBlocked("verified_receipt_unavailable")
        if embargoed(db, sha) or seal_denied(db, sha):
            raise PermissionError("publication_source_withheld")
        if not is_private:
            _check_broker_source(ledger, db, sid, sha)
        resolved = _safe_run_file(workspace, rid, art["path"])
        if hash_bounded_file(resolved, size_bytes) != sha:
            raise OperationBlocked("verified_receipt_unavailable")
        verified_paths[aid] = resolved
        output_hashes.add(sha)
        if (
            art["producer_step_id"] == rid
            and json.loads(art["detail_json"]).get("host_rendered") is True
        ):
            host_outputs.add(aid)
    return verified_paths, output_hashes, host_outputs


def _check_host_figure_report(receipt, pair, verified_paths, host_outputs):
    from devbench.mcp.review_evidence import (
        figure_render_report,
        host_render_matches,
        rendered_source_table,
    )

    report = figure_render_report(receipt, pair)
    if report is None or report["artifact_id"] not in host_outputs:
        raise OperationBlocked("verified_receipt_unavailable")
    raw = read_bounded_json(verified_paths[report["artifact_id"]], _DOCUMENT_LIMIT)
    plot = raw.get("plot") if isinstance(raw, dict) else None
    if not host_render_matches(plot, pair) or rendered_source_table(
        receipt, pair, plot.get("source_table_sha256")
    ) is None:
        raise OperationBlocked("verified_receipt_unavailable")


def _figure_sidecar(ref: dict[str, Any], path: Path) -> dict[str, Any] | None:
    if ref.get("format") != "json":
        return None
    try:
        doc = read_bounded_json(path, _SIDECAR_LIMIT)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _extract_verified_figures(
    receipt: dict[str, Any], verified_paths: dict[str, Path], host_outputs: set[str],
    unit_lanes: dict[str, str], run_root: Path,
) -> list[dict[str, Any]]:
    from devbench.mcp.review_evidence import figure_receipt_scope

    verified_figures: list[dict[str, Any]] = []
    outputs = receipt["outputs"]
    refs = {ref["artifact_id"]: ref for ref in outputs.values()}
    ports: dict[str, str | None] = {}
    for port, ref in outputs.items():
        aid = ref["artifact_id"]
        ports[aid] = None if aid in ports else port
    for index, pair in enumerate(receipt.get("figure_artifacts") or ()):
        if not isinstance(pair, dict):
            continue
        fig_ref = pair.get("artifact")
        side_ref = pair.get("sidecar")
        if not isinstance(fig_ref, dict) or not isinstance(side_ref, dict):
            continue
        fig_aid = fig_ref.get("artifact_id")
        side_aid = side_ref.get("artifact_id")
        if fig_aid not in verified_paths or side_aid not in verified_paths:
            continue
        if refs[fig_aid] != fig_ref or refs[side_aid] != side_ref:
            raise OperationBlocked("verified_receipt_unavailable")
        host_rendered = fig_aid in host_outputs
        if host_rendered:
            scope = figure_receipt_scope(
                receipt,
                unit_lanes,
                run_root,
                verified_paths[fig_aid],
                sidecar_path=verified_paths[side_aid],
                pair=pair,
            )
            _check_host_figure_report(scope, pair, verified_paths, host_outputs)
        verified_figures.append(
            {
                "figure_index": index,
                "figure_port": ports[fig_aid],
                "host_rendered": host_rendered,
                "artifact": fig_ref,
                "sidecar": side_ref,
                "figure_path": verified_paths[fig_aid],
                "sidecar_path": verified_paths[side_aid],
                "sidecar_doc": _figure_sidecar(side_ref, verified_paths[side_aid]),
                "verification_state": pair.get("verification_state", "verified"),
            }
        )
    return verified_figures


def _verify_completed_receipt(
    app: Any,
    ledger: WorkflowOperationLedger,
    db: sqlite3.Connection,
    sid: str,
    plan: dict[str, Any],
    run_row: sqlite3.Row,
    *,
    is_private: bool,
) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    """Verify sealed terminal receipt, manifest, outputs, and figure sidecars."""
    from devbench.mcp.context import check_embargo
    from devbench.mcp.review_evidence import figure_producer_lanes

    workspace: Path = app.workspace
    receipt, receipt_sha = _load_sealed_receipt(workspace, db, sid, run_row)

    roots = set(plan.get("session_roots") or ())
    if any(embargoed(db, sha) for sha in roots):
        raise PermissionError("publication_source_withheld")
    check_embargo(db, roots)

    if plan.get("joint_family_id"):
        _check_foreign_embargo(app, roots)
        projected = {
            **receipt,
            "metrics": {},
            "summary_tables": [],
            "outputs": {},
            "figure_artifacts": [],
            "limitations": [
                "Member outputs are sealed for the atomic joint release."
            ],
            "execution_receipt_sha256": receipt_sha,
        }
        return projected, receipt_sha, []

    verified_paths, output_hashes, host_outputs = _verify_receipt_outputs(
        ledger, db, workspace, sid, run_row["run_id"], receipt, is_private=is_private
    )
    check_embargo(db, output_hashes)
    _check_foreign_embargo(app, roots | output_hashes)
    verified_figures = _extract_verified_figures(
        receipt, verified_paths, host_outputs, figure_producer_lanes(plan),
        workspace / "runs" / run_row["run_id"] / "control-plane",
    )
    return receipt, receipt_sha, verified_figures


def _figure_title(sidecar: dict[str, Any] | None, fallback: str) -> str:
    if isinstance(sidecar, dict):
        for key in ("title", "plot_kind", "capability_id"):
            value = sidecar.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:160]
    return fallback


def _match_sidecar_to_tables(
    tables: list[dict[str, Any]],
    verified_figures: list[dict[str, Any]],
) -> tuple[dict[int, int], dict[int, int]]:
    """Deduplicate only the actual bounded numeric preview of each sidecar."""
    fig_to_table: dict[int, int] = {}
    table_to_fig: dict[int, int] = {}
    for f_idx, item in enumerate(verified_figures):
        doc = item.get("sidecar_doc")
        title = _figure_title(doc, "")
        if not title or not isinstance(doc, dict):
            continue
        for t_idx, table in enumerate(tables):
            if t_idx in table_to_fig or not isinstance(table, dict):
                continue
            rows = table.get("rows")
            if (
                table.get("caption") in (title, title[:120])
                and table.get("columns") == doc.get("columns")
                and isinstance(rows, list) and bool(rows)
                and isinstance(doc.get("rows"), list)
                and canonical(rows) == canonical(doc["rows"][:len(rows)])
                and (
                    "chart_type" not in table
                    or table["chart_type"] == doc.get("chart_type")
                )
            ):
                fig_to_table[f_idx] = t_idx
                table_to_fig[t_idx] = f_idx
                break
    return fig_to_table, table_to_fig


_PlotSource = tuple[dict[str, Any] | None, str, bool]


def _run_plot_sources(receipt, verified_figures):
    """Index retained numeric sources without materializing all the chart traces."""
    tables = [t for t in receipt.get("summary_tables", ()) if isinstance(t, dict)]
    fig_to_table, _ = _match_sidecar_to_tables(tables, verified_figures)
    replay_sha = str(receipt.get("replay_bundle_sha256") or "")
    slots: list[_PlotSource] = [(table, replay_sha, False) for table in tables]
    fig_to_slot = dict(fig_to_table)
    for i, item in enumerate(verified_figures):
        source = (item.get("sidecar_doc"), item["sidecar"]["sha256"], True)
        if i in fig_to_table:
            slots[fig_to_table[i]] = source
        else:
            fig_to_slot[i] = len(slots)
            slots.append(source)
    return slots, fig_to_slot, fig_to_table


def _plot_for_source(source: _PlotSource) -> tuple[dict[str, Any] | None, str]:
    from .workbench_receipt_plots import receipt_figure, sidecar_plotly_figure

    doc, sha, is_sidecar = source
    if doc is None:
        return None, sha
    return (sidecar_plotly_figure(doc) if is_sidecar else receipt_figure(doc)), sha


def _run_plot_figures(receipt, verified_figures):
    sources, fig_to_slot, fig_to_table = _run_plot_sources(receipt, verified_figures)
    return [_plot_for_source(s) for s in sources], fig_to_slot, fig_to_table


def _build_figure_cards(
    app: Any,
    sid: str,
    rid: str,
    receipt: dict[str, Any],
    verified_figures: list[dict[str, Any]],
    *,
    is_private: bool = False,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    sources, fig_to_slot, fig_to_table = _run_plot_sources(receipt, verified_figures)
    allow_plotly = (not is_private) or (getattr(app, "offline_only", False) is True)
    plotly_paths: dict[str, str] = {}
    if allow_plotly:
        for s_idx, source in enumerate(sources):
            figure, _ = _plot_for_source(source)
            if figure is not None:
                plotly_paths[str(s_idx)] = (
                    f"/api/scientific/adaptive/{sid}/receipt-plot/{rid}/"
                    f"{s_idx}/{digest(figure)}/plotly"
                )
    cards: list[dict[str, Any]] = []
    for f_idx, item in enumerate(verified_figures):
        fig_ref = item["artifact"]
        side_ref = item["sidecar"]
        doc = item.get("sidecar_doc") or {}
        fig_sha = fig_ref.get("sha256") or ""
        if fig_ref.get("format") != "png" or _SHA.fullmatch(fig_sha) is None:
            continue
        title = _figure_title(doc, f"Figure {f_idx + 1}")
        mapped_slot = fig_to_slot.get(f_idx)
        table_idx = fig_to_table.get(f_idx)
        table_preview = None
        if isinstance(doc.get("columns"), list) and isinstance(doc.get("rows"), list):
            valid_rows = [row for row in doc["rows"] if isinstance(row, list)]
            table_preview = {
                "caption": title,
                "columns": [str(col) for col in doc["columns"][:64]],
                "rows": valid_rows[:200],
                "total_rows": len(valid_rows),
            }
        plotly_url = (
            plotly_paths.get(str(mapped_slot)) if mapped_slot is not None else None
        )
        raw_size = fig_ref.get("size_bytes")
        png_within_limit = isinstance(raw_size, int) and 0 < raw_size <= _PNG_LIMIT
        card: dict[str, Any] = {
            "figure_index": item["figure_index"],
            "figure_port": item["figure_port"],
            "host_rendered": item["host_rendered"],
            "title": title,
            "sha256": fig_ref["sha256"],
            "sidecar_sha256": side_ref["sha256"],
            "download_path": (
                f"/api/scientific/adaptive/{sid}/control-plane/figure/"
                f"{rid}/{fig_ref['sha256']}.png"
                if png_within_limit
                else None
            ),
            "png_oversized": not png_within_limit,
            "plotly_path": plotly_url,
            "table_index": table_idx,
            "epistemic_status": str(doc.get("epistemic_status") or "exploratory"),
            "evidence_level": str(doc.get("evidence_level") or "L1"),
        }
        subtitle_raw = doc.get("subtitle")
        if (
            isinstance(subtitle_raw, str)
            and subtitle_raw.strip()
            and subtitle_raw.strip()
            not in {
                "Governed Tier 2 exploratory summary (L1 execution evidence only)",
                "Bounded Tier 1 L1 execution summary",
            }
        ):
            card["subtitle"] = subtitle_raw.strip()[:240]
        if isinstance(doc.get("chart_type"), str) and doc["chart_type"].strip():
            card["chart_type"] = doc["chart_type"].strip()[:40]
        if table_preview and table_preview["columns"] and table_preview["rows"]:
            card["table"] = table_preview
        cards.append(card)
    return plotly_paths, cards


def _plan_operation_label(plan: dict[str, Any]) -> str:
    if plan.get("plan_kind") == "tier1_kernel":
        kernel_id = (plan.get("kernel") or {}).get("kernel_id")
        if isinstance(kernel_id, str) and kernel_id:
            return kernel_id
    if plan.get("plan_kind") == "tier2_exploratory_code":
        return "tier2_exploratory_code"
    return str(plan.get("operation") or "control_plane")


def _plan_inputs(
    plan: dict[str, Any], artifact_map: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = []
    for port, binding in (plan.get("input_bindings") or {}).items():
        if not isinstance(binding, dict):
            continue
        aid = binding.get("artifact_id")
        sha = binding.get("sha256")
        art = artifact_map.get(aid) if isinstance(aid, str) else None
        name = (
            _basename(art["path"])
            if art is not None
            else _basename(binding.get("path"))
            or (aid or port)
        )
        fmt = (
            art["ref"].get("format") if art is not None else None
        ) or binding.get("format")
        rows.append(
            {
                "port": str(port),
                "role": str(port),
                "name": name,
                "artifact_id": aid,
                "file_type": fmt,
                "format": fmt,
                "sha256": sha,
            }
        )
    return rows


def _plan_expected_outputs(code: dict[str, Any]) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    for entry in code.get("expected_outputs") or ():
        if isinstance(entry, str):
            outputs.append({"path": _basename(entry), "port": Path(entry).stem})
        elif isinstance(entry, dict):
            raw = entry.get("path") or entry.get("filename") or entry.get("name") or ""
            outputs.append(
                {
                    "path": _basename(raw),
                    "port": str(entry.get("port") or Path(str(raw)).stem),
                    "kind": entry.get("kind"),
                }
            )
    return outputs


def _plan_progress(run_row: sqlite3.Row) -> dict[str, Any] | None:
    try:
        stage = json.loads(run_row["stage_json"] or "{}")
    except ValueError:
        stage = {}
    status = run_row["status"]
    if status not in _ACTIVE_STATUS:
        return None
    total = stage.get("total")
    completed = stage.get("completed")
    if (
        type(total) is int
        and type(completed) is int
        and 0 <= completed <= total
        and total > 0
    ):
        return {
            "completed": completed,
            "total": total,
            "unit": "steps",
            "stage": status,
        }
    percent = stage.get("percent")
    if isinstance(percent, (int, float)) and 0 <= percent <= 100:
        return {"completed": percent, "total": 100, "unit": "percent", "stage": status}
    return {"completed": 0, "total": 0, "unit": "steps", "stage": status}


def _active_run_status(workspace: Path, run_row: sqlite3.Row) -> tuple[str, str | None]:
    status = str(run_row["status"])
    if status == "finishing":
        return "running", None
    if status in {"starting", "running", "cancelling"}:
        if _orphaned_worker(workspace, run_row["pid"], run_row["create_time"]):
            return "interrupted", "worker_not_running"
        return "running", None
    if status == "queued":
        return "queued", None
    error_text = run_row["error_text"] if "error_text" in run_row.keys() else None
    return status, (_error_code(error_text) if error_text else None)


def _latest_approval(
    db: sqlite3.Connection,
    sid: str,
    plan: dict[str, Any],
    plan_sha: str,
    *,
    is_private: bool,
) -> dict[str, Any] | None:
    if not _has_table(db, "scientific_plan_approvals"):
        return None
    rows = db.execute(
        "SELECT actor_id, surface, auth_method, granted_at_utc, offline_approval "
        "FROM scientific_plan_approvals "
        "WHERE session_id=? AND plan_id=? AND plan_sha256=? AND script_sha256 IS ? "
        "AND surface IN ('cli', 'studio', 'codex_native') "
        "ORDER BY rowid DESC",
        (sid, plan["plan_id"], plan_sha, plan.get("script_sha256")),
    ).fetchall()
    for row in rows:
        is_offline_grant = (
            row["surface"] in {"cli", "studio"} and row["offline_approval"]
        )
        if not is_private or is_offline_grant:
            return {
                "actor_id": row["actor_id"],
                "surface": row["surface"],
                "granted_at_utc": row["granted_at_utc"],
            }
    return None


def _standalone_gate1_blocker(
    db: sqlite3.Connection,
    plan: dict[str, Any],
    plan_sha: str,
    grants: set[str],
    *,
    approved: bool,
) -> str | None:
    from devbench.daemon.auth import local_actor
    from devbench.mcp import approval

    row = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id LIKE "
        "'gate1-%' AND json_extract(payload,'$.state.plan_sha256')=? "
        "ORDER BY revision DESC LIMIT 1",
        (plan["session_id"], plan_sha),
    ).fetchone()
    if row is None:
        return "outcome_blind_critic_required"
    record = _row(row)["record"]
    state = record["state"]
    reviewer = state.get("actor_id")
    valid = (
        record.get("event") == "control_plan_gate1"
        and state.get("status") == "passed"
        and state.get("outcome_blind") is True
        and state.get("plan_id") == plan["plan_id"]
        and state.get("subject_sha256") == digest(approval.gate1_subject(plan))
        and isinstance(reviewer, str)
        and reviewer.casefold() != plan.get("author_id", "mcp-scientist").casefold()
    )
    if not valid:
        return "outcome_blind_critic_required"
    assert isinstance(reviewer, str)
    actors = grants if approved else {local_actor()}
    if not any(actor.casefold() != reviewer.casefold() for actor in actors):
        return "outcome_blind_critic_required"
    return None


def _gate1_blocker(
    app: Any,
    ledger: WorkflowOperationLedger,
    db: sqlite3.Connection,
    plan: dict[str, Any],
    plan_sha: str,
    grants: set[str],
    *,
    approved: bool,
) -> str | None:
    from devbench.mcp import approval

    if any(
        status in {"pending", "flagged"}
        for _, status in approval._review_holds(db, plan)
    ):
        return "outcome_blind_critic_required"
    if not plan.get("aim_id"):
        return _standalone_gate1_blocker(db, plan, plan_sha, grants, approved=approved)
    from devbench.mcp.critic import DESIGN, current_review
    from devbench.mcp.epistemic_guards import require_current_design

    bound = current_review(db, plan, DESIGN)
    if not bound or bound["review"]["status"] != "passed":
        return "outcome_blind_critic_required"
    try:
        require_current_design(
            ledger.scientific,
            db,
            plan,
            getattr(app, "offline_only", False) is True,
        )
    except OperationBlocked as error:
        return _error_code(error.state, "outcome_blind_critic_required")
    except PermissionError:
        return "outcome_blind_critic_required"
    return None


def _evaluate_pending_plan(
    app: Any,
    ledger: WorkflowOperationLedger,
    db: sqlite3.Connection,
    sid: str,
    plan: dict[str, Any],
    plan_sha: str,
    *,
    is_private: bool,
) -> dict[str, Any]:
    from devbench.mcp import approval

    can_execute = (
        getattr(app, "offline_only", False) is True
        and getattr(app, "allow_data_execution", False) is True
    )
    can_approve_surface = getattr(app, "offline_only", False) is True or not is_private
    needs_approval = bool(
        is_private
        or approval.tier2(plan)
        or plan.get("epistemic_purpose") == "confirmatory"
    )
    grant = _latest_approval(db, sid, plan, plan_sha, is_private=is_private)
    approved = grant is not None

    if plan.get("governance_action") in {"record_waiver", "promote_kernel"}:
        return {
            "status": "blocked",
            "blocker": "input_scope_violation",
            "approved": approved,
            "approval": grant,
            "approval_required": needs_approval and not approved,
            "can_approve": False,
            "can_run": False,
        }

    try:
        approval.protected_scope(db, plan)
        approval._current_basis(db, plan)
    except OperationBlocked as error:
        return {
            "status": "blocked",
            "blocker": _error_code(error.state, "plan_blocked"),
            "approved": approved,
            "approval": grant,
            "approval_required": needs_approval and not approved,
            "can_approve": False,
            "can_run": False,
        }

    gate1_required = plan.get("epistemic_purpose") == "confirmatory"
    gate1_blocker: str | None = None
    if gate1_required:
        grants = approval._manual_grants(db, plan, plan_sha, private=is_private)
        gate1_blocker = _gate1_blocker(
            app, ledger, db, plan, plan_sha, grants, approved=approved
        )

    if approved:
        if gate1_blocker is not None:
            return {
                "status": "blocked",
                "blocker": gate1_blocker,
                "approved": True,
                "approval": grant,
                "approval_required": False,
                "can_approve": False,
                "can_run": False,
            }
        return {
            "status": "approved",
            "blocker": None,
            "approved": True,
            "approval": grant,
            "approval_required": False,
            "can_approve": False,
            "can_run": can_execute,
        }

    return {
        "status": "awaiting_review",
        "blocker": gate1_blocker,
        "approved": False,
        "approval": None,
        "approval_required": needs_approval,
        "can_approve": can_approve_surface,
        "can_run": can_execute and gate1_blocker is None,
    }


def _package_preview_member(
    resolved: Path, files: dict[str, Any], name: str
) -> str:
    from devbench.analysis.thesis_package_v2 import MAX_INVENTORY_BYTES

    expected = files.get(name)
    if not expected or not (resolved / name).is_file():
        return ""
    limit = MAX_INVENTORY_BYTES if name == "summary.md" else _PACKAGE_METADATA_LIMIT
    data = read_bounded_file(resolved / name, limit)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Package member changed")
    return data[:_DOCUMENT_LIMIT].decode("utf-8", errors="ignore")


def _package_inventory_doc(
    root: Path, manifest: dict[str, Any], files: dict[str, Any]
) -> dict[str, Any] | None:
    inv_rel = manifest.get("data_inventory_path")
    if (
        not isinstance(inv_rel, str)
        or Path(inv_rel).is_absolute()
        or inv_rel not in files
    ):
        return None
    inv_path = (root / inv_rel).resolve(strict=True)
    if not inv_path.is_relative_to(root):
        raise PermissionError("Research package paths must stay inside the workspace")
    raw_inv = read_bounded_file(inv_path, _PACKAGE_METADATA_LIMIT)
    if hashlib.sha256(raw_inv).hexdigest() != files[inv_rel]:
        raise ValueError("Research package data inventory changed")
    parsed_inv = json.loads(raw_inv)
    return parsed_inv if isinstance(parsed_inv, dict) else None


def _resolve_package_dir(workspace: Path, sid: str, root_sha: str) -> Path:
    packages_root = workspace / "research-packages"
    base_dir = packages_root / sid
    candidate = base_dir / root_sha
    if packages_root.is_symlink() or base_dir.is_symlink() or candidate.is_symlink():
        raise PermissionError("Research package paths must stay inside the workspace")
    ws_resolved = workspace.resolve(strict=True)
    base_resolved = base_dir.resolve(strict=True)
    root = candidate.resolve(strict=True)
    if not (
        base_resolved.is_relative_to(ws_resolved)
        and root.is_relative_to(base_resolved)
        and root.is_relative_to(ws_resolved)
    ):
        raise PermissionError("Research package paths must stay inside the workspace")
    return root


def _package_report(db, sid, root_sha, root, manifest, files):
    from devbench.analysis.thesis_package_v2 import package_readout
    from devbench.mcp.literature import _workspace_private

    def retained_snapshot(identity):
        if not _has_table(db, "mcp_literature_snapshots"):
            return None
        row = db.execute(
            "SELECT payload FROM mcp_literature_snapshots WHERE session_id=? AND "
            "sha256=? AND length(CAST(payload AS BLOB))<=?",
            (sid, identity, _MANIFEST_LIMIT),
        ).fetchone()
        return json.loads(row[0]) if row else None

    readout, literature = package_readout(
        root, manifest, files, snapshot_lookup=retained_snapshot
    )
    if literature.get("snapshots") and _workspace_private(db):
        raise PermissionError("Literature metadata is withheld for this workspace")
    if readout.get("report_sections") or readout.get("references"):
        seal = db.execute(
            "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id=?",
            (sid, "thesis-package-" + root_sha),
        ).fetchone()
        record = _row(seal)["record"] if seal is not None else {}
        state = record.get("state", {})
        if record.get("event") != "thesis_package_sealed" or (
            state.get("root_sha256"), state.get("ledger_revision")
        ) != (root_sha, manifest.get("ledger_revision")):
            raise OperationBlocked("thesis_package_integrity_unverified")
    return readout, literature


def _verify_v2_package_root(
    app: Any, db: sqlite3.Connection, sid: str, root_sha: str
) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    from devbench.analysis.thesis_synthesis import THESIS_RECEIPT, verify_thesis_package
    from devbench.mcp.context import check_embargo, roots_query
    from devbench.mcp.joint_multiplicity import seal_denied

    from .plugin_mcp import studio_evidence_digests

    root = _resolve_package_dir(app.workspace, sid, root_sha)
    verified = verify_thesis_package(root, root_sha)
    if not (verified.get("valid") and verified.get("evidence_verified")):
        raise OperationBlocked("thesis_package_integrity_unverified")
    raw_receipt = read_bounded_file(root / THESIS_RECEIPT, _PACKAGE_METADATA_LIMIT)
    if hashlib.sha256(raw_receipt).hexdigest() != root_sha:
        raise ValueError("Research package differs from its retained root")
    files = json.loads(raw_receipt).get("files", {})
    raw_manifest = read_bounded_file(
        root / "provenance_manifest.json", _PACKAGE_METADATA_LIMIT
    )
    if hashlib.sha256(raw_manifest).hexdigest() != files.get(
        "provenance_manifest.json"
    ):
        raise ValueError("Research package manifest changed")
    manifest = json.loads(raw_manifest)
    manifest_lineage = manifest.get("lineage_id") or (
        manifest.get("execution_dag") or {}
    ).get("lineage_id")
    if manifest_lineage != sid:
        raise KeyError("Research package belongs to another session")
    pkg_privacy = manifest.get("privacy_floor")
    if pkg_privacy is not None and pkg_privacy not in _PUBLIC:
        _require_studio_access(app, is_private=True)
    inventory_doc = _package_inventory_doc(root, manifest, files)
    readout, literature = _package_report(db, sid, root_sha, root, manifest, files)
    direct_digests = {
        root_sha,
        *studio_evidence_digests((manifest, files, inventory_doc, literature)),
    }
    ancestor_hashes = {
        item[0]
        for item in roots_query(
            db, None, tuple(sorted(direct_digests)), "SELECT sha256 FROM ancestry"
        )
        if isinstance(item[0], str) and _SHA.fullmatch(item[0])
    }
    identities = direct_digests | ancestor_hashes
    if any(embargoed(db, sha) or seal_denied(db, sha) for sha in identities):
        raise PermissionError("Research package references protected evidence")
    check_embargo(db, identities)
    _check_foreign_embargo(app, identities)
    return root, {**verified, "report": readout}, manifest, files, inventory_doc


def _package_original_inputs(
    manifest: dict[str, Any], inventory_doc: dict[str, Any] | None
) -> list[Any]:
    observed_names_by_sha: dict[str, str] = {}
    if isinstance(inventory_doc, dict):
        registered = inventory_doc.get("registered_inputs")
        if isinstance(registered, list) and registered:
            result: list[dict[str, Any]] = []
            for row in registered[:32]:
                if not isinstance(row, dict):
                    continue
                name = ""
                meta_raw = row.get("metadata_json")
                if isinstance(meta_raw, str):
                    try:
                        meta = json.loads(meta_raw)
                        name = _basename((meta.get("input") or {}).get("path"))
                    except ValueError:
                        name = ""
                result.append(
                    {
                        "input_id": row.get("input_id"),
                        "name": name or row.get("input_id"),
                        "sha256": row.get("sha256"),
                        "file_kind": row.get("file_kind"),
                        "classification": row.get("data_classification"),
                    }
                )
            return result
        observed = inventory_doc.get("observed")
        if isinstance(observed, list) and observed:
            obs_result: list[dict[str, Any]] = []
            for row in observed[:64]:
                if not isinstance(row, dict) or row.get("run_id") is not None:
                    continue
                art = row.get("artifact") if isinstance(row.get("artifact"), dict) else {}
                prov = row.get("provenance") if isinstance(row.get("provenance"), dict) else {}
                prov_in = prov.get("input") if isinstance(prov.get("input"), dict) else {}
                sha = art.get("sha256") or row.get("source_sha256")
                basename = _basename(prov_in.get("path"))
                if isinstance(sha, str) and basename:
                    observed_names_by_sha[sha] = basename
                aid = row.get("artifact_id") or art.get("artifact_id")
                obs_result.append(
                    {
                        "artifact_id": aid,
                        "name": basename or aid,
                        "sha256": sha,
                        "file_kind": prov_in.get("file_kind") or art.get("kind"),
                        "representation_class": art.get("representation_class"),
                        "classification": prov_in.get("data_classification") or "public",
                        "size_bytes": art.get("size_bytes"),
                    }
                )
                if len(obs_result) >= 32:
                    break
            if obs_result:
                return obs_result
    external = manifest.get("external_large_artifacts")
    if isinstance(external, list) and external:
        return [
            {
                "version_id": item.get("version_id"),
                "name": observed_names_by_sha.get(item.get("sha256"), "") or None,
                "sha256": item.get("sha256"),
                "representation_class": item.get("representation_class"),
            }
            for item in external[:32]
            if isinstance(item, dict)
        ]
    return (manifest.get("data_inventory") or {}).get("observed_inputs", [])[:32]


def _verify_single_v2_package(
    app: Any, db: sqlite3.Connection, sid: str, root_sha: str
) -> dict[str, Any] | None:
    resolved, verified, manifest, files, inventory_doc = _verify_v2_package_root(
        app, db, sid, root_sha
    )
    adaptive_root = manifest.get("adaptive_root_sha256") or (
        manifest.get("execution_dag") or {}
    ).get("adaptive_root_sha256")
    report = verified["report"]
    if report.get("references") or report.get("report_sections"):
        from devbench.engine.epistemic_graph import invalidation_record

        if invalidation_record(db, sid, "artifact", "thesis-package-" + root_sha):
            report.update(
                references=[], citation_note="",
                report_status_note=(
                    "A later evidence update invalidated a claim in this package. "
                    "The download preserves the report as it was sealed."
                ),
            )
    if report.get("report_sections"):
        from .workbench_receipt_plots import sidecar_plotly_figure

        local = manifest.get("privacy_floor") not in _PUBLIC
        allow_plotly = (not local) or (getattr(app, "offline_only", False) is True)

        def present(figure):
            updated = dict(figure)
            sidecar_rel = figure.get("numeric_sidecar")
            if isinstance(sidecar_rel, str) and sidecar_rel.endswith(".json"):
                side_path = resolved / sidecar_rel
                try:
                    raw_sidecar = read_bounded_file(side_path, _SIDECAR_LIMIT)
                    if hashlib.sha256(raw_sidecar).hexdigest() == figure.get(
                        "data_sha256"
                    ):
                        side_doc = json.loads(raw_sidecar)
                        title = _figure_title(side_doc, "")
                        if title:
                            updated["title"] = title
                        updated["epistemic_status"] = str(
                            side_doc.get("epistemic_status") or "exploratory"
                        )
                        updated["evidence_level"] = str(
                            side_doc.get("evidence_level") or "L1"
                        )
                        if allow_plotly and sidecar_plotly_figure(side_doc) is not None:
                            updated["plotly_path"] = (
                                f"/api/scientific/adaptive/{sid}/package/{root_sha}/figure/"
                                f"{figure['image_sha256']}/{figure['data_sha256']}/plotly"
                            )
                        cols = side_doc.get("columns")
                        rows = side_doc.get("rows")
                        if isinstance(cols, list) and isinstance(rows, list) and cols:
                            valid_rows = [r for r in rows if isinstance(r, list)]
                            if valid_rows:
                                updated["table"] = {
                                    "caption": updated.get("title") or "Figure data",
                                    "columns": [str(c) for c in cols[:64]],
                                    "rows": valid_rows[:200],
                                    "total_rows": len(valid_rows),
                                }
                except (OSError, ValueError):
                    pass
            path = resolved / figure["image"]
            if path.suffix != ".png" or path.stat().st_size > _PNG_LIMIT:
                return updated
            updated["download_path"] = (
                f"/api/scientific/adaptive/{sid}/package/{root_sha}/figure/"
                f"{figure['image_sha256']}/{figure['data_sha256']}.png"
            )
            return updated

        report["report_sections"] = [
            {**section, "figures": [present(f) for f in section["figures"]]}
            for section in report["report_sections"]
        ]
    aim_outcomes: list[dict[str, Any]] = []
    aims_rel = "aims/aim_lifecycle.json"
    if aims_rel in files:
        try:
            raw_aims = read_bounded_file(resolved / aims_rel, _MANIFEST_LIMIT)
            if hashlib.sha256(raw_aims).hexdigest() == files[aims_rel]:
                aims_doc = json.loads(raw_aims)
                for a in aims_doc.get("research_aims") or ():
                    if not isinstance(a, dict) or a.get("invalidated_by_basis"):
                        continue
                    raw_out = a.get("outcome")
                    out: dict[str, Any] = raw_out if isinstance(raw_out, dict) else {}
                    aim_outcomes.append(
                        {
                            "aim_id": a.get("aim_id"),
                            "question": a.get("question"),
                            "estimand": a.get("estimand") or a.get("target_estimand"),
                            "status": a.get("status"),
                            "epistemic_state": a.get("epistemic_state"),
                            "claim_tier": a.get("claim_tier"),
                            "rationale": out.get("rationale"),
                            "uncertainty": out.get("uncertainty"),
                            "competing_explanations": a.get("competing_explanations") or [],
                        }
                    )
        except (OSError, ValueError):
            pass
    return {
        "package_id": root_sha,
        "root_sha256": root_sha,
        "outcome": manifest.get("outcome", "partial"),
        "claim_tier": (manifest.get("claim_summary") or {}).get("highest_claim_tier"),
        "created_at": datetime.fromtimestamp(resolved.stat().st_mtime, UTC).isoformat(),
        "summary_md": _package_preview_member(resolved, files, "summary.md"),
        **report,
        "aim_outcomes": aim_outcomes,
        "methods_md": _package_preview_member(resolved, files, "methods.md"),
        "replay_script": _package_preview_member(
            resolved, files, "replay_bundle/replay.py"
        ),
        "provenance_summary": {
            "original_inputs": _package_original_inputs(manifest, inventory_doc),
            "runtime": (manifest.get("runtime") or {}).get(
                "container_image_digests", []
            )[:16],
            "derived_artifacts": [
                name for name in files if name.startswith("figures/")
            ][:32],
            "adaptive_root_sha256": adaptive_root,
            "answer_status": verified.get("answer_status"),
        },
        "download_path": f"/api/scientific/adaptive/{sid}/package/{root_sha}/zip",
    }


def _verified_v2_packages(
    app: Any, db: sqlite3.Connection, sid: str
) -> list[dict[str, Any]]:
    from devbench.analysis.thesis_synthesis import THESIS_RECEIPT

    packages_root = app.workspace / "research-packages"
    root_dir = packages_root / sid
    if (
        packages_root.is_symlink()
        or not root_dir.is_dir()
        or root_dir.is_symlink()
    ):
        return []
    candidates: list[tuple[int, str]] = []
    with os.scandir(root_dir) as entries:
        for entry in islice(entries, 64):
            if (
                _SHA.fullmatch(entry.name)
                and entry.is_dir(follow_symlinks=False)
                and (root_dir / entry.name / THESIS_RECEIPT).is_file()
            ):
                mtime = entry.stat(follow_symlinks=False).st_mtime_ns
                candidates.append((mtime, entry.name))
    packages: list[dict[str, Any]] = []
    for _, root_sha in sorted(candidates, reverse=True):
        try:
            item = _verify_single_v2_package(app, db, sid, root_sha)
        except (
            OperationBlocked,
            OSError,
            PermissionError,
            KeyError,
            TypeError,
            ValueError,
        ):
            continue
        if item is not None:
            packages.append(item)
        if len(packages) >= _PACKAGE_LIMIT:
            break
    return packages


def _plan_created_at_map(workspace: Path, sid: str) -> dict[str, float]:
    from .plugin_workflows import studio_job_readback

    result: dict[str, float] = {}
    try:
        with studio_job_readback(workspace) as plugin_db:
            if plugin_db is None:
                return result
            for row in plugin_db.execute(
                "SELECT plan_id, created_at FROM plugin_plans WHERE session_id=?",
                (sid,),
            ):
                if isinstance(row["created_at"], (int, float)):
                    result[row["plan_id"]] = float(row["created_at"])
    except (PermissionError, sqlite3.DatabaseError):
        pass
    return result


def _load_session_artifacts(
    db: sqlite3.Connection, session_id: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    artifact_map: dict[str, dict[str, Any]] = {}
    admitted_inputs: list[dict[str, Any]] = []
    if not _has_table(db, "mcp_artifacts"):
        return artifact_map, admitted_inputs
    for row in db.execute(
        "SELECT * FROM mcp_artifacts WHERE session_id=? ORDER BY rowid ASC",
        (session_id,),
    ):
        ref = json.loads(row["ref_json"])
        detail = json.loads(row["detail_json"])
        artifact_map[row["artifact_id"]] = {
            "ref": ref,
            "path": row["path"],
            "detail": detail,
            "status": row["status"],
            "producer_step_id": row["producer_step_id"],
        }
        if row["producer_step_id"] is None:
            axes = detail.get("axes") if isinstance(detail, dict) else {}
            admitted_inputs.append(
                {
                    "artifact_id": row["artifact_id"],
                    "name": _basename(row["path"]),
                    "kind": ref.get("kind"),
                    "format": ref.get("format"),
                    "representation_class": ref.get("representation_class"),
                    "sha256": ref.get("sha256"),
                    "size_bytes": ref.get("size_bytes"),
                    "status": row["status"],
                    "observations": (
                        axes.get("observations") if isinstance(axes, dict) else None
                    ),
                    "features": (
                        axes.get("features") if isinstance(axes, dict) else None
                    ),
                }
            )
    return artifact_map, admitted_inputs


def _load_session_aims(db: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    if not _has_table(db, "mcp_aims"):
        return []
    projected_aims: dict[str, Any] = {}
    try:
        from devbench.platform.thesis_aims import _load_aims

        aim_state, _ = _load_aims(db, session_id)
        projected_aims = dict(aim_state.aims)
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError):
        projected_aims = {}
    has_epistemic = _has_table(db, "aim_epistemic_state")
    aims: list[dict[str, Any]] = []
    for row in db.execute(
        "SELECT aim_id, version, status, body FROM mcp_aims "
        "WHERE session_id=? ORDER BY rowid DESC LIMIT 32",
        (session_id,),
    ):
        body = json.loads(row["body"])
        epistemic = (
            db.execute(
                "SELECT epistemic_state, claim_tier FROM aim_epistemic_state "
                "WHERE lineage_id=? AND aim_id=?",
                (session_id, row["aim_id"]),
            ).fetchone()
            if has_epistemic
            else None
        )
        proj = projected_aims.get(row["aim_id"])
        outcome_payload = None
        competing: list[dict[str, Any]] = []
        if proj is not None:
            if proj.outcome is not None and proj.invalidated_by is None:
                outcome_payload = {
                    "status": proj.outcome.status,
                    "rationale": proj.outcome.rationale,
                    "uncertainty": proj.outcome.uncertainty,
                }
            competing = [
                {
                    "explanation_id": c.explanation_id,
                    "explanation": c.explanation,
                    "discriminating_check": c.discriminating_check,
                }
                for c in (proj.definition.competing_explanations or ())
            ]
        aims.append(
            {
                "aim_id": row["aim_id"],
                "version": row["version"],
                "status": row["status"],
                "kind": body.get("kind"),
                "question": body.get("question"),
                "estimand": body.get("estimand"),
                "epistemic_state": (
                    epistemic["epistemic_state"] if epistemic else None
                ),
                "claim_tier": epistemic["claim_tier"] if epistemic else None,
                "outcome": outcome_payload,
                "competing_explanations": competing,
            }
        )
    return aims


def _load_open_holds(db: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    if not _has_table(db, "mcp_holds"):
        return []
    holds: list[dict[str, Any]] = []
    for row in db.execute(
        "SELECT hold_id, status, body FROM mcp_holds "
        "WHERE session_id=? AND status IN ('pending', 'flagged') "
        "ORDER BY rowid DESC LIMIT 32",
        (session_id,),
    ):
        try:
            body = json.loads(row["body"])
        except ValueError:
            body = {}
        scope = [
            str(value)
            for value in (body.get("kind"), body.get("aim_id"), body.get("plan_id"))
            if value
        ]
        holds.append(
            {
                "hold_id": row["hold_id"],
                "status": row["status"],
                "scope": scope or ["review_hold"],
            }
        )
    return holds


def _project_completed_receipt(
    app: Any,
    session_id: str,
    rid: str,
    operation: str,
    receipt: dict[str, Any],
    receipt_sha: str,
    verified_figs: list[dict[str, Any]],
    *,
    is_private: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    plotly_paths, figure_cards = _build_figure_cards(
        app, session_id, rid, receipt, verified_figs, is_private=is_private
    )
    summary_tables = [
        dict(table)
        for table in (receipt.get("summary_tables") or ())
        if isinstance(table, dict)
    ]
    for card in figure_cards:
        table_idx = card.get("table_index")
        card_table = card.get("table")
        if (
            isinstance(table_idx, int)
            and isinstance(card_table, dict)
            and 0 <= table_idx < len(summary_tables)
        ):
            existing_rows = summary_tables[table_idx].get("rows") or []
            if len(card_table.get("rows") or []) >= len(existing_rows):
                summary_tables[table_idx]["rows"] = card_table["rows"]
            if "total_rows" in card_table:
                summary_tables[table_idx]["total_rows"] = card_table["total_rows"]
    outputs_view = {
        port: {
            "artifact_id": ref["artifact_id"],
            "kind": ref["kind"],
            "format": ref["format"],
            "sha256": ref["sha256"],
            "size_bytes": ref["size_bytes"],
        }
        for port, ref in (receipt.get("outputs") or {}).items()
        if isinstance(ref, dict)
    }
    receipt_view: dict[str, Any] = {
        "run_id": rid,
        "status": "completed",
        "receipt_sha256": receipt_sha,
        "replay_bundle_sha256": receipt.get("replay_bundle_sha256"),
        "claim_tier": receipt.get("claim_tier", "L1_execution_verified"),
        "probability_bounds_status": receipt.get(
            "probability_bounds_status", "not_evaluated"
        ),
        "critic_audit": receipt.get("critic_audit"),
        "metrics": receipt.get("metrics") or {},
        "summary_tables": summary_tables,
        "limitations": receipt.get("limitations") or [],
        "outputs": outputs_view,
        "figures": figure_cards,
        "clinical_release_allowed": False,
    }
    if isinstance(receipt.get("worker_execution"), dict):
        receipt_view["worker_execution"] = receipt["worker_execution"]
    if plotly_paths:
        receipt_view["plotly_paths"] = plotly_paths
    run_extra: dict[str, Any] = {
        "receipt_sha256": receipt_sha,
        "replay_bundle_sha256": receipt_view["replay_bundle_sha256"],
        "claim_tier": receipt_view["claim_tier"],
        "probability_bounds_status": receipt_view["probability_bounds_status"],
        "metrics": receipt_view["metrics"],
        "summary_tables": receipt_view["summary_tables"],
        "limitations": receipt_view["limitations"],
        "outputs": outputs_view,
        "figures": figure_cards,
        "tool_receipts": [{"step": operation, "receipt_sha256": receipt_sha}],
    }
    if plotly_paths:
        run_extra["plotly_paths"] = plotly_paths
    return receipt_view, run_extra


def _project_plan_run(
    app: Any,
    ledger: WorkflowOperationLedger,
    db: sqlite3.Connection,
    session_id: str,
    plan: dict[str, Any],
    plan_card: dict[str, Any],
    run_row: sqlite3.Row,
    *,
    is_private: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    rid = run_row["run_id"]
    plan_id, plan_sha = plan_card["plan_id"], plan_card["plan_sha256"]
    operation = plan_card["operation"]
    grant = _latest_approval(db, session_id, plan, plan_sha, is_private=is_private)
    status, err_code = _active_run_status(app.workspace, run_row)
    from devbench.mcp.failure_diagnostics import extract_diagnostics_from_stage

    try:
        raw_stage = json.loads(run_row["stage_json"]) if run_row["stage_json"] else {}
    except ValueError:
        raw_stage = {}
    failure_diag = (
        extract_diagnostics_from_stage(raw_stage) if status == "failed" else None
    )
    plan_card.update(
        run_id=rid,
        status=status,
        error=err_code,
        failure_diagnostics=failure_diag,
        blocker=None,
        approved=grant is not None,
        approval=grant,
        approval_required=False,
        can_approve=False,
        can_run=False,
        progress=_plan_progress(run_row),
        receipt=None,
    )
    if status == "awaiting_approval":
        pending = _evaluate_pending_plan(
            app, ledger, db, session_id, plan, plan_sha, is_private=is_private
        )
        plan_card.update(
            blocker=pending["blocker"] or err_code,
            error=None,
            approved=pending["approved"],
            approval=pending["approval"],
            approval_required=pending["approval_required"],
            can_approve=pending["can_approve"],
            can_run=pending["can_run"],
        )
    elif status == "awaiting_offline":
        plan_card.update(
            blocker=err_code or "private_data_local_studio_only",
            error=None,
        )
    run_projection: dict[str, Any] = {
        "run_id": rid,
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "status": status,
        "operation": operation,
        "execution_lane": plan_card["execution_lane"],
    }
    if err_code:
        run_projection["warnings"] = [err_code]
        run_projection["reason"] = err_code
    if failure_diag is not None:
        run_projection["failure_diagnostics"] = failure_diag
    if status == "completed":
        try:
            receipt, receipt_sha, verified_figs = _verify_completed_receipt(
                app, ledger, db, session_id, plan, run_row, is_private=is_private
            )
        except (
            OperationBlocked,
            PermissionError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ):
            plan_card["status"] = "unavailable"
            plan_card["error"] = "verified_receipt_unavailable"
            run_projection["status"] = "unavailable"
            run_projection["warnings"] = ["verified_receipt_unavailable"]
        else:
            receipt_view, run_extra = _project_completed_receipt(
                app,
                session_id,
                rid,
                operation,
                receipt,
                receipt_sha,
                verified_figs,
                is_private=is_private,
            )
            plan_card["receipt"] = receipt_view
            run_projection.update(run_extra)
    graph_entry: dict[str, Any] = {
        "entry_kind": "step",
        "step_id": operation,
        "status": (
            "succeeded" if plan_card["status"] == "completed" else plan_card["status"]
        ),
        "reason": plan_card["error"],
        "run_id": rid,
    }
    if failure_diag is not None:
        graph_entry["failure_diagnostics"] = failure_diag
    return run_projection, graph_entry


def _project_plan_row(
    app: Any,
    ledger: WorkflowOperationLedger,
    db: sqlite3.Connection,
    session_id: str,
    p_row: sqlite3.Row,
    artifact_map: dict[str, dict[str, Any]],
    created_map: dict[str, float],
    *,
    is_private: bool,
    has_runs: bool,
) -> (
    tuple[
        dict[str, Any],
        dict[str, Any],
        dict[str, Any] | None,
        dict[str, Any],
        str | None,
    ]
    | None
):
    from .workbench_adaptive import _plan_parameters

    plan_id, plan_sha = p_row["plan_id"], p_row["plan_sha256"]
    try:
        plan = json.loads(p_row["plan_json"])
        verify_frozen_plan(plan, session_id, plan_id, plan_sha)
    except (OperationBlocked, ValueError, KeyError, TypeError):
        return None

    operation = _plan_operation_label(plan)
    plan_inputs = _plan_inputs(plan, artifact_map)
    oci_digest = (plan.get("runtime_pin") or {}).get("oci_image_digest")
    created_ts = created_map.get(plan_id)
    created_iso = (
        datetime.fromtimestamp(created_ts, UTC).isoformat()
        if created_ts is not None
        else None
    )
    kernel_view = None
    if isinstance(plan.get("kernel"), dict):
        k = plan["kernel"]
        kernel_view = {
            "kernel_id": k.get("kernel_id"),
            "version": k.get("version"),
            "parameters": _plan_parameters(k.get("parameters") or {}),
        }
    code_view = None
    if isinstance(plan.get("exploratory_code"), dict):
        code = plan["exploratory_code"]
        raw_source = code.get("source_code")
        code_view = {
            "language": code.get("language", "python"),
            "base_image_id": code.get("base_image_id"),
            "script_sha256": plan.get("script_sha256"),
            "expected_outputs": _plan_expected_outputs(code),
            "parameters": _plan_parameters(code.get("parameters") or {}),
            "source_code": (
                raw_source[:_SCRIPT_LIMIT] if isinstance(raw_source, str) else ""
            ),
        }
    plan_card: dict[str, Any] = {
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "plan_kind": plan.get("plan_kind"),
        "execution_lane": plan.get("execution_lane", p_row["execution_lane"]),
        "operation": operation,
        "objective": str(plan.get("objective") or "")[:600],
        "epistemic_purpose": plan.get("epistemic_purpose"),
        "branch_id": plan.get("branch_id"),
        "aim_id": plan.get("aim_id"),
        "created_at": created_iso,
        "inputs": plan_inputs,
        "kernel": kernel_view,
        "exploratory_code": code_view,
        "runtime_pin": {"oci_image_digest": oci_digest} if oci_digest else {},
        "depends_on": [
            {"plan_id": d["plan_id"], "plan_sha256": d["plan_sha256"]}
            for d in (plan.get("depends_on") or ())
            if isinstance(d, dict)
            and isinstance(d.get("plan_id"), str)
            and isinstance(d.get("plan_sha256"), str)
        ],
    }
    run_row = (
        db.execute(
            "SELECT * FROM scientific_daemon_runs "
            "WHERE session_id=? AND plan_id=? AND plan_sha256=? "
            "ORDER BY started_at DESC, rowid DESC LIMIT 1",
            (session_id, plan_id, plan_sha),
        ).fetchone()
        if has_runs
        else None
    )
    run_projection: dict[str, Any] | None = None
    if run_row is None:
        pending = _evaluate_pending_plan(
            app, ledger, db, session_id, plan, plan_sha, is_private=is_private
        )
        plan_card.update(pending)
        plan_card.update(run_id=None, error=None, progress=None, receipt=None)
        graph_entry = {
            "entry_kind": "step",
            "step_id": operation,
            "status": pending["status"],
            "reason": pending["blocker"],
        }
    else:
        run_projection, graph_entry = _project_plan_run(
            app, ledger, db, session_id, plan, plan_card, run_row, is_private=is_private
        )
    design_summary: dict[str, Any] = {
        "execution_lane": plan_card["execution_lane"],
        "epistemic_purpose": plan_card["epistemic_purpose"],
        "branch_id": plan_card["branch_id"],
    }
    if kernel_view is not None:
        design_summary.update(
            kernel=kernel_view["kernel_id"],
            version=kernel_view["version"],
            parameters=kernel_view["parameters"],
        )
    elif code_view is not None:
        design_summary.update(
            language=code_view["language"],
            script_sha256=code_view["script_sha256"],
            parameters=code_view["parameters"],
        )
    plugin_plan = {
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "operation": operation,
        "plan_kind": plan_card["plan_kind"],
        "execution_lane": plan_card["execution_lane"],
        "created_at": created_iso,
        "design_summary": (
            design_summary if len(canonical(design_summary)) <= 8192 else {}
        ),
        "runtime": {"oci_image_digest": oci_digest} if oci_digest else {},
        "inputs": plan_inputs,
        "mounted_image_id": oci_digest,
    }
    return plan_card, plugin_plan, run_projection, graph_entry, oci_digest


def control_plane_adaptive_view(app: Any, session_id: str) -> dict[str, Any]:
    """Build a read-only Companion Studio adaptive view for a 13-tool MCP session."""
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        raise KeyError("Unknown control-plane session")

    def read_snapshot(db: sqlite3.Connection) -> dict[str, Any]:
        if not _has_table(db, "mcp_sessions"):
            raise KeyError("Unknown control-plane session")
        session = db.execute(
            "SELECT * FROM mcp_sessions WHERE session_id=?", (session_id,)
        ).fetchone()
        if session is None:
            raise KeyError("Unknown control-plane session")
        classification, is_private = _session_privacy(db, app.workspace, session_id)
        _require_studio_access(app, is_private=is_private)

        revision_row = db.execute(
            "SELECT coalesce(max(revision), 0) FROM scientific_records "
            "WHERE lineage_id=?",
            (session_id,),
        ).fetchone()
        revision = int(revision_row[0]) if revision_row else int(session["revision"])

        artifact_map, admitted_inputs = _load_session_artifacts(db, session_id)
        aims = _load_session_aims(db, session_id)
        open_holds = _load_open_holds(db, session_id)
        created_map = _plan_created_at_map(app.workspace, session_id)
        has_runs = _has_table(db, "scientific_daemon_runs")
        plan_rows = (
            db.execute(
                "SELECT plan_id, plan_sha256, plan_json, execution_lane "
                "FROM mcp_frozen_plans WHERE session_id=? ORDER BY rowid DESC LIMIT ?",
                (session_id, _PLAN_LIMIT),
            ).fetchall()
            if _has_table(db, "mcp_frozen_plans")
            else []
        )
        control_plans: list[dict[str, Any]] = []
        plugin_plans: list[dict[str, Any]] = []
        plugin_runs: list[dict[str, Any]] = []
        graph_entries: list[dict[str, Any]] = []
        latest_image_id: str | None = None
        for p_row in plan_rows:
            projected = _project_plan_row(
                app,
                ledger,
                db,
                session_id,
                p_row,
                artifact_map,
                created_map,
                is_private=is_private,
                has_runs=has_runs,
            )
            if projected is None:
                continue
            plan_card, plugin_plan, run_proj, graph_entry, oci_digest = projected
            if oci_digest and latest_image_id is None:
                latest_image_id = oci_digest
            control_plans.append(plan_card)
            plugin_plans.append(plugin_plan)
            if run_proj is not None:
                plugin_runs.append(run_proj)
            graph_entries.append(graph_entry)

        objective = (
            next((a["question"] for a in aims if a.get("question")), None)
            or next((p["objective"] for p in control_plans if p["objective"]), None)
            or "Governed RNA investigation"
        )
        dataset_names = [item["name"] for item in admitted_inputs if item.get("name")]
        dataset_label = " · ".join(dataset_names[:3])
        if len(dataset_names) > 3:
            dataset_label += f" (+{len(dataset_names) - 3})"

        offline = getattr(app, "offline_only", False) is True
        can_execute = offline and getattr(app, "allow_data_execution", False) is True
        from .public_exploration_batch import batch_projection, policy_status

        approval_mode = policy_status(app.workspace)
        return {
            "session_id": session_id,
            "mode": "adaptive/1",
            "status": "available",
            "graph_status": "available",
            "plugin_linked": True,
            "control_plane_session": True,
            "revision": revision,
            "classification": classification,
            "epistemic_state": session["epistemic_state"],
            "qualification": "not_established",
            "raw_matrix_rows": 0,
            "replay_available": False,
            "open_review_holds": open_holds,
            "graph": {
                "entries": graph_entries,
                "total_entries": len(graph_entries),
                "offset": 0,
                "next_cursor": None,
                "execution_block": None,
                "controller_outcome": None,
            },
            "actions": {
                "advance": False,
                "resume": False,
                "cancel": False,
                "model_required": False,
                "model_available": False,
                "run_checked_step": None,
                "run_operator_steps": [],
            },
            "plugin_session": {
                "objective": objective[:500],
                "dataset_label": dataset_label[:240],
                "mounted_image_id": latest_image_id,
                "plans": plugin_plans,
                "runs": plugin_runs,
            },
            "control_plane": {
                "session_id": session_id,
                "classification": classification,
                "epistemic_state": session["epistemic_state"],
                "private": is_private,
                "can_execute": can_execute,
                "can_approve": offline or not is_private,
                "auto_approve_tier2_public": approval_mode == "automatic",
                "approval_policy_status": approval_mode,
                "public_exploration_batch": (
                    batch_projection(app, db, session_id, control_plans)
                    if can_execute and not is_private and approval_mode == "manual"
                    else []
                ),
                "inputs": admitted_inputs,
                "aims": aims,
                "plans": control_plans,
            },
            "packages": _verified_v2_packages(app, db, session_id),
        }

    return ledger._read(read_snapshot)


def _catalog_status_label(run_counts: Counter[str], pending_plans: int) -> str:
    if run_counts["queued"] or run_counts["running"]:
        return "running"
    if pending_plans > 0:
        return "awaiting_review"
    if run_counts["completed"]:
        return "completed"
    if run_counts["failed"] or run_counts["interrupted"] or run_counts["cancelled"]:
        return "failed"
    return "planned"


def _catalog_session_labels(
    db: sqlite3.Connection,
    sid: str,
    plan_rows: list[sqlite3.Row],
    *,
    display: bool,
    has_aims: bool,
    has_artifacts: bool,
) -> tuple[str, str, int]:
    latest_objective = ""
    aim_count = (
        int(
            db.execute(
                "SELECT count(*) FROM mcp_aims WHERE session_id=?", (sid,)
            ).fetchone()[0]
        )
        if has_aims
        else 0
    )
    if display and has_aims and aim_count:
        aim_row = db.execute(
            "SELECT body FROM mcp_aims WHERE session_id=? ORDER BY rowid DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if aim_row:
            try:
                q = json.loads(aim_row["body"]).get("question")
                if isinstance(q, str) and q.strip():
                    latest_objective = q.strip()[:500]
            except ValueError:
                pass
    if not latest_objective:
        for p_row in plan_rows:
            try:
                obj = json.loads(p_row["plan_json"]).get("objective")
            except ValueError:
                obj = None
            if isinstance(obj, str) and obj.strip():
                latest_objective = obj.strip()[:500]
                break
    dataset_label = ""
    if display and has_artifacts:
        names = [
            _basename(row[0])
            for row in db.execute(
                "SELECT path FROM mcp_artifacts "
                "WHERE session_id=? AND producer_step_id IS NULL "
                "ORDER BY rowid ASC LIMIT 4",
                (sid,),
            )
            if row[0]
        ]
        dataset_label = " · ".join(names[:3])
        if len(names) > 3:
            dataset_label += " (+more)"
    return latest_objective, dataset_label, aim_count


def _build_catalog_entry(
    app: Any,
    db: sqlite3.Connection,
    sid: str,
    *,
    offline: bool,
    tables: dict[str, bool],
) -> dict[str, Any] | None:
    try:
        classification, is_private = _session_privacy(db, app.workspace, sid)
    except (KeyError, OperationBlocked, PermissionError, ValueError):
        return None
    display = (not is_private) or (
        offline and getattr(app, "evidence_delivery", None) is None
    )
    plan_rows = (
        db.execute(
            "SELECT plan_id, plan_sha256, plan_json FROM mcp_frozen_plans "
            "WHERE session_id=? ORDER BY rowid DESC LIMIT ?",
            (sid, _PLAN_LIMIT),
        ).fetchall()
        if tables["plans"]
        else []
    )
    run_rows = (
        db.execute(
            "SELECT run_id, plan_id, status, pid, create_time, updated_at, error_text "
            "FROM scientific_daemon_runs WHERE session_id=? "
            "ORDER BY started_at DESC, rowid DESC",
            (sid,),
        ).fetchall()
        if tables["runs"]
        else []
    )
    latest_run_by_plan: dict[str, sqlite3.Row] = {}
    run_counts: Counter[str] = Counter()
    latest_ts = 0.0
    for r_row in run_rows:
        if isinstance(r_row["updated_at"], (int, float)):
            latest_ts = max(latest_ts, float(r_row["updated_at"]))
        latest_run_by_plan.setdefault(r_row["plan_id"], r_row)
        status, _ = _active_run_status(app.workspace, r_row)
        run_counts[status] += 1

    pending_plans = sum(
        1 for p_row in plan_rows if p_row["plan_id"] not in latest_run_by_plan
    )
    created_map = _plan_created_at_map(app.workspace, sid)
    if created_map:
        latest_ts = max(latest_ts, max(created_map.values()))
    if latest_ts == 0.0:
        ledger_path = _ledger_path(app)
        latest_ts = ledger_path.stat().st_mtime if ledger_path else 0.0

    latest_objective, dataset_label, aim_count = _catalog_session_labels(
        db,
        sid,
        plan_rows,
        display=display,
        has_aims=tables["aims"],
        has_artifacts=tables["artifacts"],
    )
    packages_root = app.workspace / "research-packages"
    pkg_dir = packages_root / sid
    pkg_count = (
        sum(
            1
            for item in islice(pkg_dir.iterdir(), 16)
            if _SHA.fullmatch(item.name)
            and not item.is_symlink()
            and item.is_dir()
        )
        if display
        and not packages_root.is_symlink()
        and pkg_dir.is_dir()
        and not pkg_dir.is_symlink()
        else 0
    )
    return {
        "session_id": sid,
        "origin": "plugin",
        "control_plane_session": True,
        "objective": (
            (latest_objective or "Governed RNA investigation")
            if display
            else "Local-only investigation"
        ),
        "dataset_label": dataset_label if display else "",
        "status": _catalog_status_label(run_counts, pending_plans),
        "step_count": max(len(plan_rows), sum(run_counts.values())),
        "failed_step_count": run_counts["failed"] + run_counts["interrupted"],
        "aim_count": aim_count,
        "package_count": pkg_count,
        "data_classification": classification,
        "updated_at": datetime.fromtimestamp(latest_ts, UTC).isoformat(),
    }


def control_plane_session_catalog(app: Any) -> list[dict[str, Any]]:
    """List bounded 13-tool MCP sessions for the Studio sidebar rail."""
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        return []

    def read_catalog(db: sqlite3.Connection) -> list[dict[str, Any]]:
        if not _has_table(db, "mcp_sessions"):
            return []
        session_rows = db.execute(
            "SELECT session_id FROM mcp_sessions ORDER BY rowid DESC LIMIT ?",
            (_SESSION_LIMIT,),
        ).fetchall()
        offline = getattr(app, "offline_only", False) is True
        tables = {
            "plans": _has_table(db, "mcp_frozen_plans"),
            "runs": _has_table(db, "scientific_daemon_runs"),
            "aims": _has_table(db, "mcp_aims"),
            "artifacts": _has_table(db, "mcp_artifacts"),
        }
        entries: list[dict[str, Any]] = []
        for s_row in session_rows:
            sid = s_row["session_id"]
            if not isinstance(sid, str) or _SESSION_ID.fullmatch(sid) is None:
                continue
            entry = _build_catalog_entry(
                app, db, sid, offline=offline, tables=tables
            )
            if entry is not None:
                entries.append(entry)
        return entries

    try:
        return ledger._read(read_catalog)
    except sqlite3.DatabaseError:
        return []


def control_plane_figure_png(
    app: Any, session_id: str, run_id: str, sha256: str
) -> tuple[bytes, bool]:
    """Read and hash-verify a host-rendered PNG figure for a control-plane run."""
    if (
        _SESSION_ID.fullmatch(session_id or "") is None
        or _SESSION_ID.fullmatch(run_id or "") is None
        or _SHA.fullmatch(sha256 or "") is None
    ):
        raise KeyError("Unknown verified control-plane figure")
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        raise KeyError("Unknown verified control-plane figure")

    def load(db: sqlite3.Connection) -> tuple[bytes, bool]:
        if not (
            _has_table(db, "mcp_sessions")
            and _has_table(db, "scientific_daemon_runs")
        ):
            raise KeyError("Unknown verified control-plane figure")
        _, is_private = _session_privacy(db, app.workspace, session_id)
        _require_studio_access(app, is_private=is_private)
        run_row = db.execute(
            "SELECT * FROM scientific_daemon_runs "
            "WHERE session_id=? AND run_id=? AND status='completed'",
            (session_id, run_id),
        ).fetchone()
        if run_row is None:
            raise KeyError("Unknown verified control-plane figure")
        plan_row = db.execute(
            "SELECT plan_json, plan_sha256 FROM mcp_frozen_plans "
            "WHERE session_id=? AND plan_id=?",
            (session_id, run_row["plan_id"]),
        ).fetchone()
        if plan_row is None or plan_row["plan_sha256"] != run_row["plan_sha256"]:
            raise OperationBlocked("plan_identity_mismatch")
        plan = json.loads(plan_row["plan_json"])
        verify_frozen_plan(plan, session_id, run_row["plan_id"], run_row["plan_sha256"])
        _, _, verified_figs = _verify_completed_receipt(
            app, ledger, db, session_id, plan, run_row, is_private=is_private
        )
        match = next(
            (
                item
                for item in verified_figs
                if item["artifact"].get("format") == "png"
                and item["artifact"].get("sha256") == sha256
            ),
            None,
        )
        if match is None:
            raise KeyError("Unknown verified control-plane figure")
        raw = read_bounded_file(match["figure_path"], _PNG_LIMIT)
        if hashlib.sha256(raw).hexdigest() != sha256 or not raw.startswith(_PNG_MAGIC):
            raise OperationBlocked("verified_receipt_unavailable")
        return raw, is_private

    return ledger._read(load)


def control_plane_receipt_plotly(
    app: Any, session_id: str, run_id: str, index: int, identity: str
) -> tuple[dict[str, Any], str, bool] | None:
    """Resolve a verified Plotly figure for a 13-tool MCP run, or None if not MCP."""
    if not is_control_plane_session(app, session_id):
        return None
    if (
        _SESSION_ID.fullmatch(run_id or "") is None
        or _SHA.fullmatch(identity or "") is None
        or index < 0
    ):
        raise KeyError("Unknown verified receipt plot")
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        raise KeyError("Unknown verified receipt plot")

    def load(db: sqlite3.Connection) -> tuple[dict[str, Any], str, bool]:
        _, is_private = _session_privacy(db, app.workspace, session_id)
        _require_studio_access(app, is_private=is_private)
        if is_private and getattr(app, "offline_only", False) is not True:
            raise PermissionError("Interactive figures require offline Studio")
        run_row = db.execute(
            "SELECT * FROM scientific_daemon_runs "
            "WHERE session_id=? AND run_id=? AND status='completed'",
            (session_id, run_id),
        ).fetchone()
        if run_row is None:
            raise KeyError("Unknown verified receipt plot")
        plan_row = db.execute(
            "SELECT plan_json, plan_sha256 FROM mcp_frozen_plans "
            "WHERE session_id=? AND plan_id=?",
            (session_id, run_row["plan_id"]),
        ).fetchone()
        if plan_row is None or plan_row["plan_sha256"] != run_row["plan_sha256"]:
            raise OperationBlocked("plan_identity_mismatch")
        plan = json.loads(plan_row["plan_json"])
        verify_frozen_plan(plan, session_id, run_row["plan_id"], run_row["plan_sha256"])
        receipt, _, verified_figs = _verify_completed_receipt(
            app, ledger, db, session_id, plan, run_row, is_private=is_private
        )
        sources, _, _ = _run_plot_sources(receipt, verified_figs)
        if index >= len(sources):
            raise KeyError("Unknown verified receipt plot")
        figure, source_sha = _plot_for_source(sources[index])
        if figure is None or digest(figure) != identity:
            raise KeyError("Unknown verified receipt plot")
        return figure, source_sha, is_private

    return ledger._read(load)


def control_plane_package_archive(
    app: Any, session_id: str, root_sha256: str
) -> bytes:
    """Verify and zip a v2 research package built for a 13-tool MCP session."""
    from .workbench_thesis_export import _archive

    if (
        _SESSION_ID.fullmatch(session_id or "") is None
        or _SHA.fullmatch(root_sha256 or "") is None
    ):
        raise KeyError("Unknown research package")
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        raise KeyError("Unknown research package")

    def verify(db: sqlite3.Connection) -> Path:
        _, is_private = _session_privacy(db, app.workspace, session_id)
        _require_studio_access(app, is_private=is_private)
        try:
            root, _, _, _, _ = _verify_v2_package_root(
                app, db, session_id, root_sha256
            )
        except FileNotFoundError as error:
            raise KeyError("Unknown research package") from error
        return root

    pkg_root = ledger._read(verify)
    return _archive(pkg_root, root_sha256)


def control_plane_package_figure(
    app: Any, sid: str, root_sha: str, image_sha: str, data_sha: str
) -> tuple[bytes, bool]:
    """Serve a section's exact PNG without depending on the current run-list page."""
    if not _SESSION_ID.fullmatch(sid) or not all(
        _SHA.fullmatch(value) for value in (root_sha, image_sha, data_sha)
    ):
        raise KeyError("Unknown package figure")
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        raise KeyError("Unknown package figure")

    def load(db):
        _, is_private = _session_privacy(db, app.workspace, sid, (image_sha, data_sha))
        _require_studio_access(app, is_private=is_private)
        try:
            root, _, manifest, _, _ = _verify_v2_package_root(app, db, sid, root_sha)
        except FileNotFoundError as error:
            raise KeyError("Unknown package figure") from error
        local = is_private or manifest.get("privacy_floor") not in _PUBLIC
        for section in manifest.get("report_sections", []):
            for figure in section["figures"]:
                if (
                    figure["image_sha256"] == image_sha
                    and figure["data_sha256"] == data_sha
                    and figure["image"].endswith(".png")
                ):
                    if not local:
                        _check_broker_source(ledger, db, sid, image_sha)
                        _check_broker_source(ledger, db, sid, data_sha)
                    raw = read_bounded_file(root / figure["image"], _PNG_LIMIT)
                    if (
                        hashlib.sha256(raw).hexdigest() != image_sha
                        or not raw.startswith(_PNG_MAGIC)
                    ):
                        raise OperationBlocked("verified_receipt_unavailable")
                    return raw, local
        raise KeyError("Unknown package figure")

    return ledger._read(load)


def control_plane_package_figure_plotly(
    app: Any, sid: str, root_sha: str, image_sha: str, data_sha: str
) -> tuple[dict[str, Any], str, bool]:
    """Serve an interactive Plotly projection for a sealed package figure."""
    from .workbench_receipt_plots import sidecar_plotly_figure

    if not _SESSION_ID.fullmatch(sid) or not all(
        _SHA.fullmatch(value) for value in (root_sha, image_sha, data_sha)
    ):
        raise KeyError("Unknown package figure")
    ledger = _open_readonly_ledger(app)
    if ledger is None:
        raise KeyError("Unknown package figure")

    def load(db: sqlite3.Connection) -> tuple[dict[str, Any], str, bool]:
        _, is_private = _session_privacy(db, app.workspace, sid, (image_sha, data_sha))
        _require_studio_access(app, is_private=is_private)
        try:
            root, _, manifest, _, _ = _verify_v2_package_root(app, db, sid, root_sha)
        except FileNotFoundError as error:
            raise KeyError("Unknown package figure") from error
        local = is_private or manifest.get("privacy_floor") not in _PUBLIC
        if local and getattr(app, "offline_only", False) is not True:
            raise PermissionError("Interactive figures require offline Studio")
        for section in manifest.get("report_sections", []):
            for figure in section["figures"]:
                sidecar_rel = figure.get("numeric_sidecar")
                if (
                    figure["image_sha256"] == image_sha
                    and figure["data_sha256"] == data_sha
                    and isinstance(sidecar_rel, str)
                    and sidecar_rel.endswith(".json")
                ):
                    if not local:
                        _check_broker_source(ledger, db, sid, image_sha)
                        _check_broker_source(ledger, db, sid, data_sha)
                    raw_sidecar = read_bounded_file(root / sidecar_rel, _SIDECAR_LIMIT)
                    if hashlib.sha256(raw_sidecar).hexdigest() != data_sha:
                        raise OperationBlocked("verified_receipt_unavailable")
                    try:
                        side_doc = json.loads(raw_sidecar)
                    except ValueError as error:
                        raise KeyError("Unknown package figure") from error
                    plotly_fig = sidecar_plotly_figure(side_doc)
                    if plotly_fig is None:
                        raise KeyError("Unknown package figure")
                    return plotly_fig, data_sha, local
        raise KeyError("Unknown package figure")

    return ledger._read(load)
