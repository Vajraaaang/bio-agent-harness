"""Single typed STDIO MCP control plane (18 focused tools, <= 25 KiB tools/list)."""

from __future__ import annotations

import asyncio
import base64
import math
import re
import secrets
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, get_args

import jsonschema  # type: ignore[import-untyped]
import mcp.types as mcp_types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from devharness.bio.critic import ClaimType
from devharness.bio.design import check_answerability, donor_forensics
from devharness.bio.kernels.registry import get_kernel, list_kernels
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.storage import ChunkedExpressionStore
from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import (
    KdeViolinProfile,
    PlotSpecV2,
    compute_kde_violin_profiles,
)
from devharness.custody.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    parse_strict_json,
    sha256_file,
    sha256_json,
)
from devharness.custody.epistemic import (
    add_dependency_edge,
    evaluate_stopping,
    fork_branch,
    retire_branch_with_invalidation,
)
from devharness.custody.fs import canonical_workspace_path
from devharness.custody.policy import load_workspace_policy
from devharness.interfaces.mcp_diagnostics import (
    build_diagnostic,
    scrub_sensitive_text,
    strip_invisible_and_nfkc,
    to_opaque_workspace_path,
)
from devharness.interfaces.mcp_literature import search_public_literature
from devharness.interfaces.mcp_query import query_result_table
from devharness.interfaces.retirement import (
    acknowledged,
    compute_withdrawals,
    display_record,
    mark_withdrawn,
    mark_withdrawn_seals,
    require_current,
    retired_run,
    retired_session,
)
from devharness.interfaces.workspace_ops import (
    SENSITIVE_PII_KEYS,
    WorkspaceKernelService,
    is_de_result_columns,
    read_tabular_file,
)
from devharness.runtime.daemon import DaemonStartupConfig, WorkspaceDaemon
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor
from devharness.runtime.images import probe_engines
from devharness.runtime.supervisor import JobSupervisor

MAX_TOOLS_LIST_BYTES = 25_600
_SUPPORTED_OCI_ENGINES: frozenset[str] = frozenset({"docker", "podman"})
_KEY_NORM_RE = re.compile(r"[-_\s]+")
_SENSITIVE_PII_KEYS: frozenset[str] = SENSITIVE_PII_KEYS
_CLAIM_TYPES: list[str] = list(get_args(ClaimType))
_BASE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "clinical_release_allowed": {"type": "boolean", "const": False},
        "execution_receipt_sha256": {"type": "string"},
    },
    "required": ["ok", "clinical_release_allowed", "execution_receipt_sha256"],
    "additionalProperties": True,
}


def _is_sensitive_pii_key(raw_key: Any) -> bool:
    norm = _KEY_NORM_RE.sub("", strip_invisible_and_nfkc(str(raw_key)).strip().casefold())
    return norm in _SENSITIVE_PII_KEYS


def _build_private_numeric_set(priv: list[str]) -> frozenset[str]:
    out: set[str] = set()
    for item in priv:
        cleaned = strip_invisible_and_nfkc(str(item)).strip()
        if len(cleaned) >= 3:
            out.add(cleaned)
            try:
                fval = float(cleaned)
            except ValueError:
                continue
            if math.isfinite(fval):
                out.add(str(fval))
                if fval.is_integer():
                    ival_s = str(int(fval))
                    if len(ival_s) >= 3:
                        out.add(ival_s)
    return frozenset(out)


def _matches_private_numeric(value: int | float, priv_numeric: frozenset[str]) -> bool:
    if not priv_numeric:
        return False
    if isinstance(value, int):
        s = str(value)
        return len(s) >= 3 and s in priv_numeric
    if not math.isfinite(value):
        return False
    s = str(value)
    if len(s) >= 3 and s in priv_numeric:
        return True
    if value.is_integer():
        ival_s = str(int(value))
        if len(ival_s) >= 3 and ival_s in priv_numeric:
            return True
    return False


def _tool(
    name: str,
    description: str,
    props: dict[str, Any],
    req: list[str],
    *,
    read_only: bool = False,
    open_world: bool = False,
) -> mcp_types.Tool:
    return mcp_types.Tool(
        name=name,
        description=description,
        inputSchema={
            "type": "object",
            "properties": props,
            "required": req,
            "additionalProperties": False,
        },
        outputSchema=_BASE_OUTPUT_SCHEMA,
        annotations=mcp_types.ToolAnnotations(
            readOnlyHint=read_only,
            destructiveHint=False,
            idempotentHint=read_only,
            openWorldHint=open_world,
        ),
    )


TOOLS: tuple[mcp_types.Tool, ...] = (
    _tool(
        "workspace_status",
        "Inspect workspace policy, ledger integrity, DAG root, and ready OCI engines.",
        {},
        [],
        read_only=True,
    ),
    _tool(
        "session_open",
        "Create or inspect an investigation session in the SQLite custody ledger.",
        {
            "session_id": {"type": "string"},
            "title": {"type": "string"},
        },
        ["session_id"],
    ),
    _tool(
        "session_state",
        (
            "Read branches, artifacts, lineage, aims, plans, runs, reviews, "
            "audits, dead ends, and stopping."
        ),
        {"session_id": {"type": "string"}},
        ["session_id"],
        read_only=True,
    ),
    _tool(
        "branch_manage",
        "Create, backtrack, retire, list, compare, or recommend checkpoints on branches.",
        {
            "session_id": {"type": "string"},
            "action": {
                "type": "string",
                "enum": [
                    "create",
                    "backtrack",
                    "retire",
                    "list",
                    "compare",
                    "recommend_checkpoint",
                ],
            },
            "branch_id": {"type": "string"},
            "parent_branch_id": {"type": "string"},
            "title": {"type": "string"},
            "reason": {"type": "string"},
            "from_run_id": {"type": "string"},
            "from_artifact_ids": {"type": "array", "items": {"type": "string"}},
            "retire_source": {"type": "boolean"},
            "invalidate_aim_ids": {"type": "array", "items": {"type": "string"}},
            "run_ids": {"type": "array", "items": {"type": "string"}},
            "compare_branch_ids": {"type": "array", "items": {"type": "string"}},
            "top_k": {"type": "integer", "minimum": 1},
            "backtrack_trigger": {
                "type": "string",
                "enum": [
                    "probe_failure",
                    "design_confounded",
                    "count1_tainted",
                    "sensitivity_instability",
                    "runtime_error",
                    "hypothesis_pivot",
                ],
            },
            "failed_run_id": {"type": "string"},
            "defect_code": {"type": "string"},
            "tainted_artifact_id": {"type": "string"},
        },
        ["session_id", "action"],
    ),
    _tool(
        "intake_inspect",
        "Audit dataset COUNT-1 ancestry and register workspace-relative artifact.",
        {
            "session_id": {"type": "string"},
            "artifact_id": {"type": "string"},
            "path": {"type": "string"},
            "layer": {"type": "string"},
            "declared_class": {"type": "string"},
            "effective_lengths_path": {"type": "string"},
        },
        ["session_id", "path"],
    ),
    _tool(
        "design_audit",
        "Check design rank, condition number <= 1000, alias proof, and biological units.",
        {
            "metadata_path": {"type": "string"},
            "formula": {"type": "string"},
            "target_column": {"type": "string"},
            "batch_columns": {"type": "array", "items": {"type": "string"}},
            "unit_column": {"type": "string"},
            "session_id": {"type": "string"},
        },
        ["metadata_path", "formula", "target_column"],
        read_only=True,
    ),
    _tool(
        "kernel_catalog",
        "List Tier 1 kernels with typed input/output ports and calibration status.",
        {"kernel_id": {"type": "string"}},
        [],
        read_only=True,
    ),
    _tool(
        "plan_freeze",
        "Freeze an immutable Tier 1 plan (plan_id + plan_sha256) prior to approval and execution.",
        {
            "session_id": {"type": "string"},
            "branch_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "parent_run_id": {"type": "string"},
            "step_name": {"type": "string"},
            "kernel_id": {"type": "string"},
            "purpose": {"type": "string", "enum": ["exploratory", "confirmatory", "benchmark"]},
            "design_regime": {"type": "string"},
            "operator_acknowledged_l1": {"type": "boolean"},
            "parameters": {"type": "object"},
        },
        ["session_id", "kernel_id", "parameters"],
    ),
    _tool(
        "kernel_run",
        "Run a Tier 1 curated biological kernel via the single job supervisor.",
        {
            "session_id": {"type": "string"},
            "branch_id": {"type": "string"},
            "kernel_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "plan_id": {"type": "string"},
            "parent_run_id": {"type": "string"},
            "step_name": {"type": "string"},
            "purpose": {"type": "string", "enum": ["exploratory", "confirmatory", "benchmark"]},
            "design_regime": {"type": "string"},
            "operator_acknowledged_l1": {"type": "boolean"},
            "parameters": {"type": "object"},
            "wait_sec": {"type": "number"},
            "use_cache": {"type": "boolean"},
            "force_retry_reason": {"type": "string"},
        },
        ["session_id", "kernel_id", "parameters"],
    ),
    _tool(
        "exploratory_run",
        "Execute inline Python exploratory code strictly inside pinned OCI runtime.",
        {
            "session_id": {"type": "string"},
            "branch_id": {"type": "string"},
            "language": {"type": "string", "enum": ["python"]},
            "inline_code": {"type": "string"},
            "aim_id": {"type": "string"},
            "parent_run_id": {"type": "string"},
            "step_name": {"type": "string"},
            "input_artifact_ids": {"type": "array", "items": {"type": "string"}},
            "wait_sec": {"type": "number"},
        },
        ["session_id", "language", "inline_code"],
    ),
    _tool(
        "job_status",
        "Inspect status or cancel an active supervised job.",
        {"job_id": {"type": "string"}, "cancel": {"type": "boolean"}},
        ["job_id"],
    ),
    _tool(
        "run_receipt",
        "Verify and return the custody receipt and tasks for a recorded run.",
        {"session_id": {"type": "string"}, "run_id": {"type": "string"}},
        ["session_id", "run_id"],
        read_only=True,
    ),
    _tool(
        "aim_propose",
        "Register an investigation aim in state E0 with explicit claim_type and edges.",
        {
            "session_id": {"type": "string"},
            "branch_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "kind": {"type": "string"},
            "question": {"type": "string"},
            "estimand": {"type": "string"},
            "claim_type": {"type": "string", "enum": _CLAIM_TYPES},
            "definition": {"type": "object"},
            "parent_artifact_ids": {"type": "array", "items": {"type": "string"}},
        },
        ["session_id", "aim_id", "kind", "question", "estimand", "claim_type"],
    ),
    _tool(
        "aim_transition",
        "Advance or abstain an aim through E0..E6/E_ABSTAIN with DB-verified evidence.",
        {
            "session_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "target_state": {"type": "string"},
            "plan_id": {"type": "string"},
            "run_id": {"type": "string"},
            "review_id": {"type": "string"},
            "requested_tier": {"type": "string", "enum": ["none", "L1", "L2", "L3"]},
            "reason": {"type": "string"},
            "approval": {"type": "object"},
            "approvals": {"type": "array", "items": {"type": "object"}},
        },
        ["session_id", "aim_id", "target_state"],
    ),
    _tool(
        "query_table",
        "Run a bounded SQLite query over a registered Parquet/CSV/TSV result table.",
        {
            "session_id": {"type": "string"},
            "table_id": {"type": "string"},
            "columns": {"type": "array", "items": {"type": "string"}},
            "order_by": {"type": "string"},
            "descending": {"type": "boolean"},
            "max_q": {"type": "number"},
            "search": {"type": "string"},
            "limit": {"type": "integer"},
            "offset": {"type": "integer"},
        },
        ["table_id"],
        read_only=True,
    ),
    _tool(
        "plot_render",
        "Render a receipt-bound PlotSpecV2 figure (PNG ImageContent + interactive Plotly JSON).",
        {
            "session_id": {"type": "string"},
            "chart_type": {"type": "string"},
            "title": {"type": "string"},
            "table_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "run_id": {"type": "string"},
            "x_field": {"type": "string"},
            "y_field": {"type": "string"},
            "group_field": {"type": "string"},
            "color_field": {"type": "string"},
            "feature_field": {"type": "string"},
            "x_label": {"type": "string"},
            "y_label": {"type": "string"},
            "caption": {"type": "string"},
            "palette": {"type": "string"},
            "hover_fields": {"type": "array", "items": {"type": "string"}},
            "error_low_field": {"type": "string"},
            "error_high_field": {"type": "string"},
            "sort_x": {"type": "string", "enum": ["natural", "preserve", "alpha", "value"]},
        },
        ["session_id", "chart_type", "title", "table_id"],
    ),
    _tool(
        "critic_review",
        "Run falsification probes, forking-paths audit, scope checks, and L3 corroboration.",
        {
            "session_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "run_id": {"type": "string"},
            "table_id": {"type": "string"},
            "external_table_id": {"type": "string"},
            "null_table_id": {"type": "string"},
            "lodo_table_id": {"type": "string"},
            "claim_type": {"type": "string", "enum": _CLAIM_TYPES},
            "design_kind": {"type": "string"},
            "requested_tier": {"type": "string", "enum": ["L1", "L2", "L3"]},
            "lodo_fits": {"type": "object"},
            "empty_droplet_counts": {"type": "object"},
            "library_depths": {"type": "array", "items": {"type": "number"}},
            "group_labels": {"type": "array", "items": {"type": "string"}},
            "donor_proportions": {"type": "object"},
        },
        ["session_id", "aim_id", "run_id", "claim_type", "requested_tier"],
    ),
    _tool(
        "literature_search",
        "Search allowlisted HTTPS literature APIs (claim support only; disabled offline).",
        {
            "query": {"type": "string"},
            "provider": {"type": "string", "enum": ["europepmc", "openalex"]},
            "max_results": {"type": "integer"},
            "session_id": {"type": "string"},
            "aim_id": {"type": "string"},
        },
        ["query"],
        read_only=True,
        open_world=True,
    ),
)


class DevHarnessMcpController:
    """In-process typed MCP control plane shared by STDIO server, CLI, and examples."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = canonical_workspace_path(workspace)
        self.policy = load_workspace_policy(self.workspace)
        if self.policy.workspace_mode != "public_only":
            raise PermissionError(
                "MCP control plane refuses 'private_offline' workspaces; use offline Studio"
            )
        self._daemon = WorkspaceDaemon(
            workspace=self.workspace,
            mode="mcp_public",
            startup_config=DaemonStartupConfig(
                mode="mcp_public",
                session_secret=secrets.token_hex(32),
            ),
        )
        state_root = self.workspace / ".devharness-daemon"
        self.outputs_dir = state_root / "outputs"
        self.outputs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ledger = self._daemon.ledger
        self.dag = self._daemon.dag
        self._private_identifiers: list[str] = self.ledger.list_private_identifiers()
        self.ops = WorkspaceKernelService(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            outputs_dir=self.outputs_dir,
            privacy_class="public",
            private_identifiers_cache=self._private_identifiers,
        )

        self.executor = RuntimeExecutor(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            policy=self.policy,
            tier1_handlers=self.ops.build_handlers(),
        )
        self.supervisor = JobSupervisor(self.executor, max_workers=2)
        orig_shutdown = self.supervisor.shutdown

        def _shutdown_and_unlock(*, wait: bool = True) -> None:
            try:
                orig_shutdown(wait=wait)
            finally:
                self._daemon.close()

        self.supervisor.shutdown = _shutdown_and_unlock  # type: ignore[method-assign]

    def close(self) -> None:
        """Shut down supervised jobs and release the live workspace daemon mode lock."""
        self.supervisor.shutdown(wait=True)

    def _all_private_identifiers(self) -> list[str]:
        stored = self.ledger.list_private_identifiers()
        seen = set(self._private_identifiers)
        for item in stored:
            if item not in seen:
                self._private_identifiers.append(item)
                seen.add(item)
        return list(self._private_identifiers)

    def _scrub_key(self, key: Any, *, priv: list[str]) -> str:
        skey = str(key)
        if skey == "":
            return ""
        return scrub_sensitive_text(skey, workspace=self.workspace, private_identifiers=priv)

    def _redact_sensitive_pii_value(self, value: Any, *, priv: list[str]) -> Any:
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            return [self._redact_sensitive_pii_value(v, priv=priv) for v in value]
        if isinstance(value, dict):
            return {
                self._scrub_key(k, priv=priv): self._redact_sensitive_pii_value(v, priv=priv)
                for k, v in value.items()
            }
        return "[REDACTED_PII]"

    def _scrub_value(self, value: Any) -> Any:
        priv = self._all_private_identifiers()
        return self._scrub_value_with_priv(
            value, priv=priv, priv_numeric=_build_private_numeric_set(priv)
        )

    def _scrub_value_with_priv(
        self,
        value: Any,
        *,
        priv: list[str],
        priv_numeric: frozenset[str] | None = None,
    ) -> Any:
        if priv_numeric is None:
            priv_numeric = _build_private_numeric_set(priv)
        if isinstance(value, str):
            if value == "":
                return ""
            return scrub_sensitive_text(value, workspace=self.workspace, private_identifiers=priv)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if _matches_private_numeric(value, priv_numeric):
                return "[REDACTED_UNIT]"
            return value
        if isinstance(value, (list, tuple)):
            return [
                self._scrub_value_with_priv(v, priv=priv, priv_numeric=priv_numeric) for v in value
            ]
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                scrubbed_k = self._scrub_key(k, priv=priv)
                if _is_sensitive_pii_key(k):
                    out[scrubbed_k] = self._redact_sensitive_pii_value(v, priv=priv)
                else:
                    out[scrubbed_k] = self._scrub_value_with_priv(
                        v, priv=priv, priv_numeric=priv_numeric
                    )
            return out
        return value

    def _emit_receipt(self, session_id: str, kind: str, payload: dict[str, Any]) -> str:
        scrubbed_payload = self._scrub_value(payload)
        receipt_sha = sha256_json(
            {"kind": kind, "payload": scrubbed_payload, "clinical_release_allowed": False}
        )
        with self.ledger.transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            target_sid = session_id if exists is not None else "_workspace"
            ws_exists = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (target_sid,)
            ).fetchone()
            if ws_exists is not None:
                self.ledger.append_event(
                    conn,
                    session_id=target_sid,
                    kind=kind,
                    payload={"receipt_sha256": receipt_sha, **scrubbed_payload},
                )
        self.dag.record(kind=kind, payload={"receipt_sha256": receipt_sha, **scrubbed_payload})
        return receipt_sha

    def list_tools(self) -> list[mcp_types.Tool]:
        """Return all 18 MCP Tool descriptors (total JSON size <= 25 KiB)."""
        return list(TOOLS)

    def _error_response(
        self,
        *,
        session_id: str,
        tool_name: str,
        code: str,
        exc: Exception,
        field: str | None = None,
        port: str | None = None,
    ) -> list[mcp_types.TextContent]:
        diag = build_diagnostic(
            error_code=code,
            message=str(exc),
            field=field,
            port=port,
            workspace=self.workspace,
            private_identifiers=self._all_private_identifiers(),
        )
        receipt = self._emit_receipt(
            session_id,
            f"mcp_error_{tool_name}",
            {"error_code": code, "field": field, "port": port},
        )
        body = {
            "ok": False,
            "tool": tool_name,
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
            "diagnostics": [diag.model_dump(mode="json")],
        }
        return [mcp_types.TextContent(type="text", text=canonical_json_str(body))]

    def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        """Invoke an MCP tool safely and return receipt-bound structured output."""
        session_id = str(arguments.get("session_id") or "_workspace")
        try:
            tool_spec = next((t for t in TOOLS if t.name == name), None)
            dispatch: dict[
                str,
                Callable[[dict[str, Any]], list[mcp_types.TextContent | mcp_types.ImageContent]],
            ] = {
                "workspace_status": self._tool_workspace_status,
                "session_open": self._tool_session_open,
                "session_state": self._tool_session_state,
                "branch_manage": self._tool_branch_manage,
                "intake_inspect": self._tool_intake_inspect,
                "design_audit": self._tool_design_audit,
                "kernel_catalog": self._tool_kernel_catalog,
                "plan_freeze": self._tool_plan_freeze,
                "kernel_run": self._tool_kernel_run,
                "exploratory_run": self._tool_exploratory_run,
                "job_status": self._tool_job_status,
                "run_receipt": self._tool_run_receipt,
                "aim_propose": self._tool_aim_propose,
                "aim_transition": self._tool_aim_transition,
                "query_table": self._tool_query_table,
                "plot_render": self._tool_plot_render,
                "critic_review": self._tool_critic_review,
                "literature_search": self._tool_literature_search,
            }
            handler = dispatch.get(name)
            if handler is None or tool_spec is None:
                return list(
                    self._error_response(
                        session_id=session_id,
                        tool_name=name,
                        code="UNKNOWN_TOOL",
                        exc=KeyError(f"Unknown MCP tool: {name}"),
                        field="name",
                    )
                )
            jsonschema.validate(instance=arguments, schema=tool_spec.inputSchema)
            if name in ("plan_freeze", "kernel_run", "plot_render", "exploratory_run"):
                require_current(arguments)
            return handler(arguments)
        except jsonschema.ValidationError as exc:
            return list(
                self._error_response(
                    session_id=session_id,
                    tool_name=name,
                    code="INVALID_ARGUMENTS",
                    exc=exc,
                    field=".".join(str(p) for p in exc.path) or None,
                )
            )
        except Exception as exc:
            return list(
                self._error_response(
                    session_id=session_id,
                    tool_name=name,
                    code=type(exc).__name__,
                    exc=exc,
                )
            )

    def _ok(self, session_id: str, kind: str, data: dict[str, Any]) -> list[mcp_types.TextContent]:
        scrubbed = self._scrub_value(data)
        # A read of historical evidence is itself a current event. Bind the
        # unmodified scrubbed view without publishing its nested grants again.
        audit = scrubbed
        if scrubbed.get("historical_only") is True and scrubbed.get("current_authority") is False:
            audit = {"historical_read_sha256": sha256_json(scrubbed), "current_authority": False}
        receipt = self._emit_receipt(session_id, kind, audit)
        payload = {
            "ok": True,
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
            **scrubbed,
        }
        return [mcp_types.TextContent(type="text", text=canonical_json_str(payload))]

    def _tool_workspace_status(
        self, _args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        ok_chain, n_events, head_sha = self.ledger.verify_chain()
        ok_dag, n_nodes = self.dag.verify_root()
        engines: list[dict[str, Any]] = []
        for probe in probe_engines():
            if probe.engine not in _SUPPORTED_OCI_ENGINES:
                continue
            dumped = probe.model_dump(mode="json")
            dumped.pop("binary_path", None)
            engines.append(self._scrub_value(dumped))
        return list(
            self._ok(
                "_workspace",
                "workspace_status",
                {
                    "workspace_mode": self.policy.workspace_mode,
                    "ledger_verified": ok_chain,
                    "ledger_events": n_events,
                    "ledger_head_sha256": head_sha,
                    "dag_verified": ok_dag,
                    "dag_nodes": n_nodes,
                    "oci_engines": engines,
                },
            )
        )

    def _validate_user_session_id(self, raw_session_id: Any) -> str:
        sid = self.ops.validate_identifier(str(raw_session_id), label="session_id")
        if sid.casefold() == "_workspace":
            raise PermissionError("Reserved session_id '_workspace' cannot be accessed directly")
        return sid

    def _tool_session_state(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        with self.ledger.transaction() as conn:
            srow = conn.execute(
                "SELECT session_id, title, workspace_mode, revision, created_at FROM sessions "
                "WHERE session_id = ?",
                (sid,),
            ).fetchone()
            if srow is None:
                raise KeyError(f"Unknown session_id: {sid}")
            aims = [
                dict(r)
                for r in conn.execute(
                    "SELECT aim_id, branch_id, kind, claim_type, epistemic_state, claim_tier, "
                    "disposition, updated_revision FROM aims WHERE session_id = ? ORDER BY aim_id",
                    (sid,),
                ).fetchall()
            ]
            plans = [
                dict(r)
                for r in conn.execute(
                    "SELECT plan_id, branch_id, aim_id, kernel_id, purpose, calibration_status, "
                    "plan_sha256 FROM plans WHERE session_id = ? ORDER BY created_at",
                    (sid,),
                ).fetchall()
            ]
            runs = [
                dict(r)
                for r in conn.execute(
                    "SELECT run_id, plan_id, status, backend, evidence_tier, receipt_sha256 "
                    "FROM runs WHERE session_id = ? ORDER BY created_at",
                    (sid,),
                ).fetchall()
            ]
            reviews = [
                dict(r)
                for r in conn.execute(
                    "SELECT review_id, aim_id, run_id, verdict, claim_tier, stale, report_sha256 "
                    "FROM critic_reviews WHERE session_id = ? ORDER BY created_at",
                    (sid,),
                ).fetchall()
            ]
            artifacts = [
                {
                    "artifact_id": str(r["artifact_id"]),
                    "format": str(r["format"]),
                    "measurement_class": str(r["measurement_class"]),
                    "count_1_verified": bool(r["count_1_verified"]),
                    "tainted_noncount": bool(r["tainted_noncount"]),
                    "source_lane": str(r["source_lane"]),
                    "sha256": str(r["sha256"]),
                    "created_at": str(r["created_at"]),
                }
                for r in conn.execute(
                    "SELECT artifact_id, format, measurement_class, count_1_verified, "
                    "tainted_noncount, source_lane, sha256, created_at FROM artifacts "
                    "WHERE session_id = ? ORDER BY created_at",
                    (sid,),
                ).fetchall()
            ]
            archived = retired_session(conn, sid)
            withdrawn = compute_withdrawals(conn, sid)
            mark_withdrawn(runs, withdrawn)
            mark_withdrawn(reviews, withdrawn)
            mark_withdrawn(artifacts, withdrawn, "artifact")
        branches = self.ledger.list_branches(sid)
        lineage = self.ledger.list_artifact_lineage(sid)
        edges = self.ledger.list_dependency_edges(sid)
        stop = evaluate_stopping(self.ledger, session_id=sid)
        mark_withdrawn_seals(aims, stop, withdrawn)
        fp_audit = self.ops.audit_forking_paths(sid)
        dead_ends = self.ops.project_dead_ends(sid)
        return list(
            self._ok(
                sid,
                "session_state",
                display_record(
                    {
                        "session": dict(srow),
                        "branches": branches,
                        "artifacts": artifacts,
                        "artifact_lineage": lineage,
                        "dependency_edges": edges,
                        "aims": aims,
                        "plans": plans,
                        "runs": runs,
                        "reviews": reviews,
                        "forking_paths_audit": fp_audit,
                        "dead_ends": dead_ends,
                        "stopping": stop,
                    },
                    archived=archived,
                ),
            )
        )

    def _branch_create(
        self, sid: str, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        bid = str(args.get("branch_id") or "").strip()
        if not bid:
            raise ValueError("branch_manage(action='create') requires 'branch_id'")
        parent_bid = str(args.get("parent_branch_id") or f"{sid}:main")
        res = fork_branch(
            self.ledger,
            self.dag,
            session_id=sid,
            branch_id=bid,
            title=str(args.get("title") or bid),
            parent_branch_id=parent_bid,
            from_run_id=(str(args["from_run_id"]) if args.get("from_run_id") else None),
            from_artifact_ids=tuple(str(x) for x in (args.get("from_artifact_ids") or ())),
            reason=str(args.get("reason") or ""),
        )
        return list(self._ok(sid, "branch_manage_create", res))

    def _branch_retire(
        self, sid: str, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        bid = str(args.get("branch_id") or "").strip()
        if not bid:
            raise ValueError("branch_manage(action='retire') requires 'branch_id'")
        res = retire_branch_with_invalidation(
            self.ledger,
            self.dag,
            session_id=sid,
            branch_id=bid,
            reason=str(args.get("reason") or "Branch retired"),
            invalidate_aim_ids=tuple(str(x) for x in (args.get("invalidate_aim_ids") or ())),
        )
        return list(self._ok(sid, "branch_manage_retire", res))

    def _branch_backtrack(
        self, sid: str, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        bid = str(args.get("branch_id") or "").strip()
        if not bid:
            raise ValueError("branch_manage(action='backtrack') requires new 'branch_id'")
        reason = str(args.get("reason") or "").strip()
        if not reason:
            raise ValueError("branch_manage(action='backtrack') requires non-empty 'reason'")
        src_bid = str(args.get("parent_branch_id") or f"{sid}:main")
        res = self.ops.backtrack_branch(
            session_id=sid,
            source_branch_id=src_bid,
            new_branch_id=bid,
            title=str(args.get("title") or bid),
            reason=reason,
            from_run_id=str(args["from_run_id"]) if args.get("from_run_id") else None,
            from_artifact_ids=tuple(str(x) for x in (args.get("from_artifact_ids") or ())),
            retire_source=bool(args.get("retire_source", True)),
            invalidate_aim_ids=tuple(str(x) for x in (args.get("invalidate_aim_ids") or ())),
            backtrack_trigger=args.get("backtrack_trigger"),
            failed_run_id=str(args["failed_run_id"]) if args.get("failed_run_id") else None,
            defect_code=str(args["defect_code"]) if args.get("defect_code") else None,
        )
        return list(self._ok(sid, "branch_manage_backtrack", res))

    def _branch_compare(
        self, sid: str, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        run_ids = [str(x) for x in args["run_ids"]] if args.get("run_ids") is not None else None
        cmp_bids = (
            [str(x) for x in args["compare_branch_ids"]]
            if args.get("compare_branch_ids") is not None
            else None
        )
        top_k = int(args["top_k"]) if args.get("top_k") is not None else None
        res = self.ops.compare_branches(
            session_id=sid,
            run_ids=run_ids,
            compare_branch_ids=cmp_bids,
            top_k=top_k,
        )
        return list(self._ok(sid, "branch_manage_compare", res))

    def _branch_recommend_checkpoint(
        self, sid: str, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        res = self.ops.recommend_backtrack_checkpoint(
            session_id=sid,
            branch_id=str(args["branch_id"]) if args.get("branch_id") else None,
            failed_run_id=str(args["failed_run_id"]) if args.get("failed_run_id") else None,
            tainted_artifact_id=(
                str(args["tainted_artifact_id"]) if args.get("tainted_artifact_id") else None
            ),
            backtrack_trigger=args.get("backtrack_trigger"),
        )
        return list(self._ok(sid, "branch_manage_recommend_checkpoint", res))

    def _tool_branch_manage(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        action = str(args["action"])
        if action == "list":
            return list(self._ok(sid, "branch_list", {"branches": self.ledger.list_branches(sid)}))
        dispatch = {
            "create": self._branch_create,
            "retire": self._branch_retire,
            "backtrack": self._branch_backtrack,
            "compare": self._branch_compare,
            "recommend_checkpoint": self._branch_recommend_checkpoint,
        }
        fn = dispatch.get(action)
        if fn is None:
            raise ValueError(f"Unsupported branch_manage action: {action!r}")
        return fn(sid, args)

    def _tool_run_receipt(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        run_id = str(args["run_id"])
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT run_id, plan_id, plan_sha256, status, backend, tasks_json, "
                "receipt_json, receipt_sha256, evidence_tier, created_at, updated_at "
                "FROM runs WHERE session_id = ? AND run_id = ?",
                (sid, run_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown run_id {run_id!r} in session {sid!r}")
        if bool(row["receipt_json"]) != bool(row["receipt_sha256"]):
            raise PermissionError("Incomplete stored run receipt or digest")
        receipt_obj = parse_strict_json(str(row["receipt_json"])) if row["receipt_json"] else {}
        if not isinstance(receipt_obj, dict):
            raise ValueError("Corrupt stored run receipt JSON")
        if row["receipt_sha256"] and sha256_json(receipt_obj) != str(row["receipt_sha256"]):
            raise PermissionError("Stored run receipt SHA-256 verification failed")
        with self.ledger.transaction() as conn:
            archived = retired_run(conn, sid, run_id)
            withdrawn = ("run", run_id) in compute_withdrawals(conn, sid)
        tasks_obj = parse_strict_json(str(row["tasks_json"])) if row["tasks_json"] else []
        return list(
            self._ok(
                sid,
                "run_receipt",
                display_record(
                    {
                        "run_id": str(row["run_id"]),
                        "plan_id": str(row["plan_id"]),
                        "plan_sha256": str(row["plan_sha256"]),
                        "status": str(row["status"]),
                        "backend": str(row["backend"]),
                        "evidence_tier": str(row["evidence_tier"]),
                        "tasks": tasks_obj,
                        "receipt": receipt_obj,
                        "receipt_sha256": str(row["receipt_sha256"] or ""),
                        "created_at": str(row["created_at"]),
                        "updated_at": str(row["updated_at"]),
                    },
                    archived=archived,
                    withdrawn=withdrawn,
                ),
            )
        )

    def _tool_session_open(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        title = str(args.get("title") or sid)
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT session_id, title, workspace_mode, revision FROM sessions "
                "WHERE session_id = ?",
                (sid,),
            ).fetchone()
        if row is None:
            info = self.ledger.create_session(
                session_id=sid, title=title, workspace_mode=self.policy.workspace_mode
            )
        else:
            info = dict(row)
        stop = evaluate_stopping(self.ledger, session_id=sid)
        with self.ledger.transaction() as conn:
            mark_withdrawn_seals([], stop, compute_withdrawals(conn, sid))
        return list(self._ok(sid, "session_open", {"session": info, "stopping": stop}))

    def _tool_intake_inspect(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        aid = (
            self.ops.validate_identifier(str(args["artifact_id"]), label="artifact_id")
            if args.get("artifact_id") is not None
            else f"art_{uuid.uuid4().hex[:12]}"
        )
        resolved = self.ops.resolve_ws_path(str(args["path"]))
        rel = to_opaque_workspace_path(resolved, self.workspace)
        eff = (
            self.ops.resolve_ws_path(str(args["effective_lengths_path"]))
            if args.get("effective_lengths_path")
            else None
        )
        is_tab = resolved.name.lower().endswith(
            (".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc")
        )
        if is_tab:
            is_de_tab = False
            try:
                tab_df = read_tabular_file(resolved)
                is_de_tab = is_de_result_columns(tab_df.columns)
            except (OSError, ValueError, UnicodeDecodeError):
                is_de_tab = False
            if is_de_tab:
                return self._register_noncount_tabular(sid=sid, aid=aid, rel=rel, resolved=resolved)
        try:
            insp = inspect_expression_artifact(
                resolved,
                layer=args.get("layer"),
                declared_class=args.get("declared_class"),
                effective_lengths_path=eff,
            )
            return self._register_inspected_expression(
                sid=sid, aid=aid, rel=rel, resolved=resolved, insp=insp, layer=args.get("layer")
            )
        except ValueError:
            if is_tab:
                return self._register_noncount_tabular(sid=sid, aid=aid, rel=rel, resolved=resolved)
            raise

    def _register_inspected_expression(
        self,
        *,
        sid: str,
        aid: str,
        rel: str,
        resolved: Path,
        insp: Any,
        layer: str | None,
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        if resolved.name.lower().endswith((".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc")):
            self.ops.record_sensitive_ids_from_df(read_tabular_file(resolved))
        elif insp.format in ("h5ad", "zarr"):
            store = ChunkedExpressionStore(resolved, layer=layer)
            if not store.obs_frame.empty:
                self.ops.record_sensitive_ids_from_df(store.obs_frame)
        self.ledger.register_artifact(
            artifact_id=aid,
            session_id=sid,
            relative_path=rel,
            sha256=insp.sha256,
            fmt=insp.format,
            measurement_class=insp.measurement_class,
            count_1_verified=insp.count_1_verified,
            tainted_noncount=not insp.count_1_verified,
            privacy_class="public",
            source_lane="intake",
            metadata={
                "selected_layer": insp.selected_layer,
                "available_layers": list(insp.available_layers),
                "n_obs": insp.n_obs,
                "n_vars": insp.n_vars,
                "reasons": list(insp.reasons),
            },
        )
        return list(
            self._ok(
                sid,
                "intake_inspect",
                {
                    "artifact_id": aid,
                    "path": rel,
                    "sha256": insp.sha256,
                    "format": insp.format,
                    "selected_layer": insp.selected_layer,
                    "available_layers": list(insp.available_layers),
                    "n_obs": insp.n_obs,
                    "n_vars": insp.n_vars,
                    "measurement_class": insp.measurement_class,
                    "count_1_verified": insp.count_1_verified,
                    "reasons": list(insp.reasons),
                },
            )
        )

    def _register_noncount_tabular(
        self, *, sid: str, aid: str, rel: str, resolved: Path
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        df = read_tabular_file(resolved)
        self.ops.record_sensitive_ids_from_df(df)
        low = resolved.name.lower()
        fmt = (
            "parquet"
            if low.endswith((".parquet", ".pq"))
            else (
                "arrow"
                if low.endswith((".arrow", ".ipc"))
                else ("tsv" if low.endswith(".tsv") else "csv")
            )
        )
        is_de_like = is_de_result_columns(df.columns)
        mclass: Literal["metadata_only", "derived_result"] = (
            "derived_result"
            if (is_de_like or not low.endswith((".csv", ".tsv")))
            else "metadata_only"
        )
        digest = sha256_file(resolved)
        reasons = [f"Registered {mclass} tabular artifact (not an integer count matrix)"]
        self.ledger.register_artifact(
            artifact_id=aid,
            session_id=sid,
            relative_path=rel,
            sha256=digest,
            fmt=fmt,
            measurement_class=mclass,
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="intake",
            metadata={"n_obs": int(len(df)), "n_vars": int(len(df.columns)), "reasons": reasons},
        )
        return list(
            self._ok(
                sid,
                "intake_inspect",
                {
                    "artifact_id": aid,
                    "path": rel,
                    "sha256": digest,
                    "format": fmt,
                    "selected_layer": None,
                    "available_layers": [],
                    "n_obs": int(len(df)),
                    "n_vars": int(len(df.columns)),
                    "measurement_class": mclass,
                    "count_1_verified": False,
                    "reasons": reasons,
                },
            )
        )

    def _tool_design_audit(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = (
            self._validate_user_session_id(args["session_id"])
            if args.get("session_id") is not None
            else None
        )
        meta_path, _, _ = self.ops.resolve_input_artifact(
            str(args["metadata_path"]), session_id=sid
        )
        meta_df = read_tabular_file(meta_path)
        unit_col = args.get("unit_column")
        self.ops.record_sensitive_ids_from_df(meta_df, unit_column=unit_col)
        res = check_answerability(
            meta_df,
            formula=str(args["formula"]),
            target_column=str(args["target_column"]),
            batch_columns=list(args.get("batch_columns") or ()),
            unit_column=unit_col,
        )
        forensics = donor_forensics(meta_df, unit_column=unit_col)
        return list(
            self._ok(
                sid or "_workspace",
                "design_audit",
                {"answerability": res, "donor_forensics": forensics},
            )
        )

    def _tool_kernel_catalog(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        oci_ready = any(p.ready for p in probe_engines() if p.engine in _SUPPORTED_OCI_ENGINES)
        kid = args.get("kernel_id")
        if kid:
            spec = get_kernel(str(kid))
            items = [spec.to_catalog_entry(oci_available=oci_ready)]
        else:
            items = list_kernels(oci_available=oci_ready)
        return list(self._ok("_workspace", "kernel_catalog", {"kernels": items}))

    def _tool_plan_freeze(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        purpose: Literal["exploratory", "confirmatory", "benchmark"] = args.get(
            "purpose", "confirmatory"
        )
        req = ExecutionRequest(
            session_id=sid,
            branch_id=str(args.get("branch_id") or f"{sid}:main"),
            aim_id=args.get("aim_id"),
            parent_run_id=args.get("parent_run_id"),
            step_name=str(args["step_name"]) if args.get("step_name") else None,
            execution_lane="tier1_curated",
            kernel_id=str(args["kernel_id"]),
            purpose=purpose,
            design_regime=str(args.get("design_regime", "two_arm_independent_counts")),
            operator_acknowledged_l1=acknowledged(args),
            parameters=dict(args["parameters"]),
        )
        frozen = self.executor.freeze_plan(req)
        require_current(frozen)
        with self.ledger.transaction() as conn:
            srow = conn.execute(
                "SELECT revision FROM sessions WHERE session_id = ?", (sid,)
            ).fetchone()
            frozen["session_revision"] = int(srow["revision"]) if srow is not None else 1
        return list(self._ok(sid, "plan_freeze", frozen))

    def _tool_kernel_run(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        wait_sec = float(args.get("wait_sec", 30.0))
        purpose: Literal["exploratory", "confirmatory", "benchmark"] = args.get(
            "purpose", "confirmatory"
        )
        use_cache = bool(args.get("use_cache", False))
        if use_cache and purpose == "confirmatory":
            raise PermissionError("use_cache=True is forbidden for confirmatory execution")
        raw_retry = args.get("force_retry_reason")
        force_retry_reason = str(raw_retry) if raw_retry is not None else None
        req = ExecutionRequest(
            session_id=sid,
            branch_id=str(args.get("branch_id") or f"{sid}:main"),
            aim_id=args.get("aim_id"),
            plan_id=args.get("plan_id"),
            parent_run_id=args.get("parent_run_id"),
            step_name=str(args["step_name"]) if args.get("step_name") else None,
            execution_lane="tier1_curated",
            kernel_id=str(args["kernel_id"]),
            purpose=purpose,
            design_regime=str(args.get("design_regime", "two_arm_independent_counts")),
            operator_acknowledged_l1=acknowledged(args),
            parameters=dict(args["parameters"]),
            use_cache=use_cache,
            force_retry_reason=force_retry_reason,
        )
        job = self.supervisor.submit(req, wait_sec=wait_sec)
        res = job.result
        if res is not None:
            require_current(res.model_dump(mode="json"))
        receipt = (
            res.execution_receipt_sha256
            if res is not None
            else self._emit_receipt(sid, "kernel_queued", {"job_id": job.job_id})
        )
        body: dict[str, Any] = {
            "ok": job.status == "completed",
            "job_id": job.job_id,
            "status": job.status,
            "tasks": self._scrub_value(job.tasks),
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
        }
        if res is not None:
            body.update(
                {
                    "run_id": res.run_id,
                    "plan_id": res.plan_id,
                    "calibration_status": res.calibration_status,
                    "evidence_tier": res.evidence_tier,
                    "cache_hit": res.cache_hit,
                    "cache_source_run_id": res.cache_source_run_id,
                    "payload": self._scrub_value(res.payload),
                    "error": self._scrub_value(res.error),
                }
            )
        elif job.error:
            body["diagnostics"] = [
                build_diagnostic(
                    error_code="JOB_FAILED",
                    message=job.error,
                    workspace=self.workspace,
                    private_identifiers=self._all_private_identifiers(),
                ).model_dump(mode="json")
            ]
        return [mcp_types.TextContent(type="text", text=canonical_json_str(body))]

    def _tool_exploratory_run(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        if "script_path" in args:
            raise ValueError("Arbitrary script_path execution is disallowed; supply inline_code")
        sid = self._validate_user_session_id(args["session_id"])
        req = ExecutionRequest(
            session_id=sid,
            branch_id=str(args.get("branch_id") or f"{sid}:main"),
            aim_id=args.get("aim_id"),
            parent_run_id=args.get("parent_run_id"),
            step_name=str(args["step_name"]) if args.get("step_name") else None,
            execution_lane="tier2_exploratory",
            kernel_id=f"exploratory_{args['language']}",
            purpose="exploratory",
            inline_code=str(args["inline_code"]),
            language=args["language"],
            input_artifact_ids=tuple(str(x) for x in (args.get("input_artifact_ids") or ())),
        )
        job = self.supervisor.submit(req, wait_sec=float(args.get("wait_sec", 30.0)))
        res = job.result
        if res is not None:
            require_current(res.model_dump(mode="json"))
        receipt = (
            res.execution_receipt_sha256
            if res is not None
            else self._emit_receipt(sid, "exploratory_queued", {"job_id": job.job_id})
        )
        body: dict[str, Any] = {
            "ok": job.status == "completed",
            "job_id": job.job_id,
            "status": job.status,
            "tasks": self._scrub_value(job.tasks),
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
            "run_id": res.run_id if res else None,
            "payload": self._scrub_value(res.payload if res else {}),
            "error": self._scrub_value(job.error),
        }
        return [mcp_types.TextContent(type="text", text=canonical_json_str(body))]

    def _tool_job_status(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        jid = str(args["job_id"])
        job = self.supervisor.cancel(jid) if args.get("cancel") else self.supervisor.status(jid)
        if job.result:
            require_current(job.result.model_dump(mode="json"))
        return list(
            self._ok(
                job.session_id,
                "job_status",
                {
                    "job_id": job.job_id,
                    "status": job.status,
                    "tasks": job.tasks,
                    "error": job.error,
                    "run_id": job.result.run_id if job.result else None,
                    "payload": job.result.payload if job.result else {},
                },
            )
        )

    def _tool_aim_propose(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        res = self.ops.propose_aim_with_parents(
            session_id=sid,
            aim_id=str(args["aim_id"]),
            kind=str(args["kind"]),
            question=str(args["question"]),
            estimand=str(args["estimand"]),
            claim_type=str(args["claim_type"]),
            definition=dict(args.get("definition") or {}),
            branch_id=str(args["branch_id"]) if args.get("branch_id") else None,
            parent_artifact_ids=tuple(str(aid) for aid in (args.get("parent_artifact_ids") or ())),
        )
        return list(self._ok(sid, "aim_propose", res))

    def _tool_aim_transition(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        res = self.ops.transition_aim_with_approvals(
            session_id=sid,
            aim_id=str(args["aim_id"]),
            target_state=args["target_state"],
            plan_id=str(args["plan_id"]) if args.get("plan_id") else None,
            run_id=str(args["run_id"]) if args.get("run_id") else None,
            review_id=str(args["review_id"]) if args.get("review_id") else None,
            requested_tier=args.get("requested_tier", "none"),
            approvals=list(args["approvals"]) if args.get("approvals") is not None else None,
            approval=args.get("approval"),
            reason=str(args.get("reason") or ""),
        )
        return list(self._ok(sid, "aim_transition", res))

    def _tool_query_table(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        raw_sid = args.get("session_id")
        if raw_sid is not None:
            sid = self._validate_user_session_id(raw_sid)
        else:
            with self.ledger.transaction() as conn:
                user_sids = conn.execute(
                    "SELECT session_id FROM sessions WHERE session_id != '_workspace'"
                ).fetchall()
            if len(user_sids) > 1:
                raise PermissionError(
                    "query_table requires explicit session_id when multiple sessions exist"
                )
            sid = str(user_sids[0]["session_id"]) if len(user_sids) == 1 else "_workspace"
        path = self.ops.resolve_table(str(args["table_id"]), session_id=sid)
        page = query_result_table(
            path,
            columns=args.get("columns"),
            order_by=args.get("order_by"),
            descending=bool(args.get("descending", False)),
            max_q=args.get("max_q"),
            search=args.get("search"),
            limit=int(args.get("limit", 25)),
            offset=int(args.get("offset", 0)),
        )
        return list(self._ok(sid, "query_table", page))

    def _tool_plot_render(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        table_id = str(args["table_id"])
        table_path, expected_sha = self.ops.resolve_artifact(table_id, session_id=sid)
        df = read_tabular_file(table_path)
        table_meta: dict[str, Any] = {}
        with self.ledger.transaction() as conn:
            arow = conn.execute(
                "SELECT metadata_json FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                (sid, table_id),
            ).fetchone()
            if arow is not None and arow["metadata_json"]:
                parsed_meta = parse_strict_json(str(arow["metadata_json"]))
                if isinstance(parsed_meta, dict):
                    table_meta = parsed_meta
        chart_type: Any = args["chart_type"]
        x_field = str(args["x_field"]) if args.get("x_field") else None
        y_field = str(args["y_field"]) if args.get("y_field") else None
        group_field = str(args["group_field"]) if args.get("group_field") else None
        color_field = str(args["color_field"]) if args.get("color_field") else None
        feature_field = (
            str(args["feature_field"])
            if args.get("feature_field")
            else ("feature_id" if "feature_id" in df.columns else None)
        )
        kde_profiles: tuple[KdeViolinProfile, ...] = ()
        if chart_type == "violin_kde" and group_field:
            if y_field:
                val_col = y_field
            elif x_field and x_field != group_field:
                val_col = x_field
            else:
                num_cols = [
                    str(c) for c in df.select_dtypes(include=["number"]).columns if c != group_field
                ]
                preferred = ("effect", "value", "expression", "log2fc")
                val_col = next(
                    (p for p in preferred if p in num_cols),
                    num_cols[0] if num_cols else "effect",
                )
            kde_profiles = compute_kde_violin_profiles(df, group_col=group_field, value_col=val_col)
        plot_id = f"plt_{uuid.uuid4().hex[:10]}"
        header = self.ops.derive_plot_epistemic_header(
            session_id=sid,
            aim_id=str(args["aim_id"]) if args.get("aim_id") else None,
            run_id=str(args["run_id"]) if args.get("run_id") else None,
            df=df,
            artifact_metadata=table_meta,
            artifact_id=table_id,
            artifact_sha256=expected_sha,
        )
        spec_kwargs: dict[str, Any] = {
            "plot_id": plot_id,
            "chart_type": chart_type,
            "title": str(args["title"]),
            "data_artifact_sha256": expected_sha,
            "source_artifact_id": table_id,
            "x_field": x_field,
            "y_field": y_field,
            "group_field": group_field,
            "color_field": color_field,
            "feature_field": feature_field,
            "epistemic_header": header,
            "kde_profiles": kde_profiles,
        }
        if args.get("x_label"):
            spec_kwargs["x_label"] = str(args["x_label"])
        if args.get("y_label"):
            spec_kwargs["y_label"] = str(args["y_label"])
        if args.get("caption"):
            spec_kwargs["caption"] = str(args["caption"])
        if args.get("palette"):
            spec_kwargs["palette"] = str(args["palette"])
        if args.get("hover_fields"):
            spec_kwargs["hover_fields"] = tuple(str(f) for f in args["hover_fields"])
        if args.get("error_low_field"):
            spec_kwargs["error_low_field"] = str(args["error_low_field"])
        if args.get("error_high_field"):
            spec_kwargs["error_high_field"] = str(args["error_high_field"])
        if args.get("sort_x"):
            spec_kwargs["sort_x"] = str(args["sort_x"])
        spec = PlotSpecV2(**spec_kwargs)
        png_path = self.outputs_dir / f"{plot_id}.png"
        exp = export_publication_figure(
            spec,
            output_path=png_path,
            fmt="png",
            data=table_path,
            verify_data_sha256=True,
            dpi=150,
        )
        b64_png = base64.b64encode(png_path.read_bytes()).decode("ascii")
        plotly_rel = (
            to_opaque_workspace_path(Path(exp["plotly_path"]), self.workspace)
            if exp.get("plotly_path")
            else None
        )
        self.ops.register_derived_artifact(
            artifact_id=plot_id,
            session_id=sid,
            path=png_path,
            fmt="png",
            source_lane="export",
            measurement_class="plot_spec",
            parents=((table_id, "plot_source"),),
            metadata={
                "title": str(args["title"]),
                "caption": str(args.get("caption") or ""),
                "chart_type": str(chart_type),
                "source_artifact_id": table_id,
                "run_id": str(args["run_id"]) if args.get("run_id") else None,
                "aim_id": str(args["aim_id"]) if args.get("aim_id") else None,
                "evidence_level": header.evidence_level,
                "epistemic_status": header.epistemic_status,
                "figure_sha256": exp["figure_sha256"],
                "plotly_path": plotly_rel,
                "plotly_sha256": exp.get("plotly_sha256"),
            },
        )

        receipt = self._emit_receipt(
            sid,
            "plot_render",
            {
                "plot_id": plot_id,
                "chart_type": str(chart_type),
                "figure_sha256": exp["figure_sha256"],
                "plotly_sha256": exp.get("plotly_sha256", ""),
                "provenance_sha256": exp.get("provenance_sha256", ""),
            },
        )
        meta: dict[str, Any] = {
            "ok": True,
            "plot_id": plot_id,
            "chart_type": chart_type,
            "figure_sha256": exp["figure_sha256"],
            "figure_path": to_opaque_workspace_path(png_path, self.workspace),
            "epistemic_header": header.model_dump(mode="json"),
            "plotly_path": plotly_rel,
            "plotly_sha256": exp.get("plotly_sha256"),
            "interactive_plotly": bool(plotly_rel),
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
        }
        return [
            mcp_types.TextContent(type="text", text=canonical_json_str(meta)),
            mcp_types.ImageContent(type="image", data=b64_png, mimeType="image/png"),
        ]

    def _tool_critic_review(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = self._validate_user_session_id(args["session_id"])
        report = self.ops.run_critic_review(
            session_id=sid,
            aim_id=str(args["aim_id"]),
            run_id=str(args["run_id"]),
            claim_type=args["claim_type"],
            requested_tier=args["requested_tier"],
            design_kind=str(args.get("design_kind", "observational")),
            table_id=str(args["table_id"]) if args.get("table_id") else None,
            external_table_id=(
                str(args["external_table_id"]) if args.get("external_table_id") else None
            ),
            lodo_table_id=str(args["lodo_table_id"]) if args.get("lodo_table_id") else None,
            lodo_fits=dict(args["lodo_fits"]) if args.get("lodo_fits") else None,
            empty_droplet_counts=(
                dict(args["empty_droplet_counts"]) if args.get("empty_droplet_counts") else None
            ),
            library_depths=(
                [float(x) for x in args["library_depths"]] if args.get("library_depths") else None
            ),
            group_labels=(
                [str(x) for x in args["group_labels"]] if args.get("group_labels") else None
            ),
            donor_proportions=(
                dict(args["donor_proportions"]) if args.get("donor_proportions") else None
            ),
            null_table_id=str(args["null_table_id"]) if args.get("null_table_id") else None,
        )
        return list(self._ok(sid, "critic_review", report))

    def _tool_literature_search(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        raw_query = str(args["query"])
        if not raw_query.strip():
            raise ValueError("Literature query must be non-empty")
        res = search_public_literature(
            query=raw_query,
            workspace_mode=self.policy.workspace_mode,
            provider=str(args.get("provider", "europepmc")),
            max_results=int(args.get("max_results", 5)),
            workspace=self.workspace,
            private_identifiers=self._all_private_identifiers(),
        )
        sid = (
            self._validate_user_session_id(args["session_id"])
            if args.get("session_id") is not None
            else "_workspace"
        )
        if args.get("session_id") is not None and args.get("aim_id"):
            aim_id = self.ops.validate_identifier(str(args["aim_id"]), label="aim_id")
            with self.ledger.transaction() as conn:
                lit_prov = res.get("provider", "literature")
                lit_sig = sha256_json({"q": str(res.get("query") or "")})[:12]
                add_dependency_edge(
                    conn,
                    session_id=sid,
                    source_kind="literature",
                    source_id=f"{lit_prov}:{lit_sig}",
                    target_kind="aim",
                    target_id=aim_id,
                    edge_use="claim",
                )
        return list(self._ok(sid, "literature_search", res))


def build_mcp_server(workspace: Path) -> tuple[Server, DevHarnessMcpController]:
    """Construct the STDIO MCP Server bound to a single DevHarnessMcpController."""
    controller = DevHarnessMcpController(workspace)
    server = Server("devharness")

    @server.list_tools()  # type: ignore[untyped-decorator,no-untyped-call]
    async def handle_list_tools() -> list[mcp_types.Tool]:
        return controller.list_tools()

    @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
    async def handle_call_tool(
        name: str, arguments: dict[str, Any] | None
    ) -> mcp_types.CallToolResult:
        items: list[mcp_types.ContentBlock] = list(
            controller.call_tool(name, dict(arguments or {}))
        )
        structured: dict[str, Any] = {}
        for item in items:
            if isinstance(item, mcp_types.TextContent):
                parsed = parse_strict_json(item.text)
                if isinstance(parsed, dict):
                    structured = parsed
                break
        return mcp_types.CallToolResult(
            content=items,
            structuredContent=structured,
            isError=not bool(structured.get("ok", False)),
        )

    return server, controller


async def _run_stdio_async(workspace: Path) -> None:
    server, controller = build_mcp_server(workspace)
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        controller.close()


def serve_stdio(workspace: Path) -> None:
    """Run the DevHarness STDIO MCP server synchronously."""
    _ = canonical_json_bytes([t.model_dump(mode="json") for t in TOOLS], max_bytes=25_600)
    asyncio.run(_run_stdio_async(workspace))
