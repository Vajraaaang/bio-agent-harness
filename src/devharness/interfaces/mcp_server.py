"""Single typed STDIO MCP control plane (17 focused tools, <= 25 KiB tools/list)."""

from __future__ import annotations

import asyncio
import base64
import re
import secrets
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import anndata as ad
import jsonschema  # type: ignore[import-untyped]
import mcp.types as mcp_types
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq
import scipy.sparse as sp
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from devharness.bio.critic import (
    corroborate_external_cohort,
    validate_claim_scope,
)
from devharness.bio.design import check_answerability, donor_forensics
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.countsplit import run_nb_countsplit
from devharness.bio.kernels.meta_analysis import meta_analyze_genes
from devharness.bio.kernels.pathways_network import pathway_ulm_activity
from devharness.bio.kernels.perturbation_multimodal import run_scrna_propeller
from devharness.bio.kernels.registry import get_kernel, list_kernels
from devharness.bio.kernels.scrna_ccc import run_scrna_ccc
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.kernels.spatial import build_tissue_graph, run_sparse_spatial_svg
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.probes import (
    run_ambient_probe,
    run_composition_probe,
    run_depth_probe,
    run_lodo_probe,
    run_null_probe,
)
from devharness.bio.storage import ChunkedExpressionStore
from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import (
    EpistemicPlotHeader,
    PlotSpecV2,
    compute_kde_violin_profiles,
)
from devharness.custody.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    parse_strict_json,
    sha256_file,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.epistemic import (
    add_dependency_edge,
    calibrated_abstention,
    evaluate_stopping,
    propose_aim,
    transition_aim,
)
from devharness.custody.fs import canonical_workspace_path
from devharness.custody.policy import load_workspace_policy
from devharness.custody.trust import load_trust_store, verify_approval, verify_dual_approvals
from devharness.interfaces.mcp_diagnostics import (
    build_diagnostic,
    scrub_sensitive_text,
    to_opaque_workspace_path,
)
from devharness.interfaces.mcp_literature import search_public_literature
from devharness.interfaces.mcp_query import query_result_table
from devharness.runtime.daemon import DaemonStartupConfig, WorkspaceDaemon
from devharness.runtime.executor import (
    ExecutionRequest,
    RuntimeExecutor,
    current_execution_session_id,
)
from devharness.runtime.images import probe_engines
from devharness.runtime.supervisor import JobSupervisor

MAX_TOOLS_LIST_BYTES = 25_600
_SAFE_TABLE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SENSITIVE_ID_COLUMNS = (
    "biological_unit_id",
    "donor_id",
    "donor",
    "subject_id",
    "patient_id",
    "sample_id",
    "patient",
    "mrn",
)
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
        "Read aims, plans, runs, reviews, and stopping state for a session.",
        {"session_id": {"type": "string"}},
        ["session_id"],
        read_only=True,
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
            "aim_id": {"type": "string"},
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
            "kernel_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "plan_id": {"type": "string"},
            "purpose": {"type": "string", "enum": ["exploratory", "confirmatory", "benchmark"]},
            "design_regime": {"type": "string"},
            "operator_acknowledged_l1": {"type": "boolean"},
            "parameters": {"type": "object"},
            "wait_sec": {"type": "number"},
        },
        ["session_id", "kernel_id", "parameters"],
    ),
    _tool(
        "exploratory_run",
        "Execute inline Python or R exploratory code strictly inside pinned OCI runtime.",
        {
            "session_id": {"type": "string"},
            "language": {"type": "string", "enum": ["python", "r"]},
            "inline_code": {"type": "string"},
            "aim_id": {"type": "string"},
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
            "aim_id": {"type": "string"},
            "kind": {"type": "string"},
            "question": {"type": "string"},
            "estimand": {"type": "string"},
            "claim_type": {"type": "string"},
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
        "Render a receipt-bound PlotSpecV2 figure (>=640px PNG ImageContent + metadata).",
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
        },
        ["session_id", "chart_type", "title", "table_id"],
    ),
    _tool(
        "critic_review",
        "Run falsification probes, claim scope checks, and optional L3 external corroboration.",
        {
            "session_id": {"type": "string"},
            "aim_id": {"type": "string"},
            "run_id": {"type": "string"},
            "table_id": {"type": "string"},
            "external_table_id": {"type": "string"},
            "null_table_id": {"type": "string"},
            "lodo_table_id": {"type": "string"},
            "claim_type": {"type": "string"},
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

        self.executor = RuntimeExecutor(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            policy=self.policy,
            tier1_handlers={
                "matrix_audit": self._handle_matrix_audit,
                "bulk_de": self._handle_bulk_de,
                "scrna_pseudobulk_dreamlet": self._handle_scrna_pseudobulk,
                "scrna_nb_countsplit": self._handle_scrna_nb_countsplit,
                "spatial_svg": self._handle_spatial_svg,
                "scrna_ccc": self._handle_scrna_ccc,
                "scrna_propeller": self._handle_scrna_propeller,
                "meta_analysis": self._handle_meta_analysis,
                "pathways_ulm": self._handle_pathways_ulm,
            },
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

    def _active_session_id(self) -> str:
        return current_execution_session_id()

    def _all_private_identifiers(self) -> list[str]:
        stored = self.ledger.list_private_identifiers()
        seen = set(self._private_identifiers)
        for item in stored:
            if item not in seen:
                self._private_identifiers.append(item)
                seen.add(item)
        return list(self._private_identifiers)

    def _scrub_value(self, value: Any) -> Any:
        priv = self._all_private_identifiers()
        if isinstance(value, str):
            return scrub_sensitive_text(value, workspace=self.workspace, private_identifiers=priv)
        if isinstance(value, list):
            return [self._scrub_value(v) for v in value]
        if isinstance(value, tuple):
            return [self._scrub_value(v) for v in value]
        if isinstance(value, dict):
            return {str(k): self._scrub_value(v) for k, v in value.items()}
        return value

    def _record_sensitive_ids_from_df(
        self, df: pd.DataFrame, *, unit_column: str | None = None
    ) -> None:
        cols = ([str(unit_column)] if unit_column else []) + list(_SENSITIVE_ID_COLUMNS)
        found: list[str] = []
        seen = set(self._private_identifiers)
        for col in cols:
            if col in df.columns:
                for val in df[col].astype(str).tolist()[:500]:
                    sval = val.strip()
                    if sval and sval not in seen:
                        found.append(sval)
                        seen.add(sval)
        if found:
            self.ledger.add_private_identifiers(found)
            self._private_identifiers.extend(found)

    def _resolve_ws_path(self, raw_path: str) -> Path:
        p = Path(raw_path)
        candidate = p if p.is_absolute() else (self.workspace / p)
        if candidate.is_symlink():
            raise PermissionError("Symbolic links are disallowed in workspace paths")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.workspace):
            raise PermissionError("Path escapes authorized workspace boundary")
        cur = resolved
        while cur != self.workspace:
            if cur.is_symlink():
                raise PermissionError("Symbolic links are disallowed in workspace paths")
            cur = cur.parent
        return resolved

    def _read_metadata(self, rel_path: str) -> pd.DataFrame:
        p = self._resolve_ws_path(rel_path)
        low = p.name.lower()
        if low.endswith((".parquet", ".pq")):
            return pd.read_parquet(p)
        if low.endswith((".arrow", ".ipc")):
            with pa_ipc.open_file(p) as reader:
                return reader.read_all().to_pandas()
        if low.endswith(".tsv"):
            return pd.read_csv(p, sep="\t")
        return pd.read_csv(p)

    def _read_table_file(self, path: Path) -> pd.DataFrame:
        low = path.name.lower()
        if low.endswith((".parquet", ".pq")):
            return pd.read_parquet(path)
        if low.endswith((".arrow", ".ipc")):
            with pa_ipc.open_file(path) as reader:
                return reader.read_all().to_pandas()
        if low.endswith(".tsv"):
            return pd.read_csv(path, sep="\t")
        return pd.read_csv(path)

    def _register_derived_artifact(
        self,
        *,
        artifact_id: str,
        session_id: str,
        path: Path,
        fmt: str,
        source_lane: Literal["intake", "tier1_curated", "tier2_exploratory", "export"],
        measurement_class: Literal["derived_result", "plot_spec"] = "derived_result",
        metadata: dict[str, Any],
    ) -> str:
        digest = sha256_file(path)
        rel = to_opaque_workspace_path(path, self.workspace)
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            target_sid = session_id if row is not None else "_workspace"
        self.ledger.register_artifact(
            artifact_id=artifact_id,
            session_id=target_sid,
            relative_path=rel,
            sha256=digest,
            fmt=fmt,
            measurement_class=measurement_class,
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane=source_lane,
            metadata=metadata,
        )
        return digest

    def _save_result_table(
        self, prefix: str, rows: list[dict[str, Any]], *, session_id: str | None = None
    ) -> tuple[str, Path, str]:
        tid = f"tbl_{prefix}_{uuid.uuid4().hex[:10]}"
        out_path = self.outputs_dir / f"{tid}.parquet"
        df = pd.DataFrame(rows)
        pq.write_table(pa.Table.from_pandas(df), out_path)
        sid = session_id or self._active_session_id()
        digest = self._register_derived_artifact(
            artifact_id=tid,
            session_id=sid,
            path=out_path,
            fmt="parquet",
            source_lane="tier1_curated",
            metadata={"prefix": prefix, "n_rows": len(rows)},
        )
        return tid, out_path, digest

    def _handle_matrix_audit(self, **kwargs: Any) -> dict[str, Any]:
        expr_path = self._resolve_ws_path(str(kwargs["expression"]))
        insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        out: dict[str, Any] = {
            "count_1_verified": insp.count_1_verified,
            "measurement_class": insp.measurement_class,
            "selected_layer": insp.selected_layer,
            "n_obs": insp.n_obs,
            "n_vars": insp.n_vars,
            "reasons": list(insp.reasons),
        }
        if kwargs.get("metadata"):
            meta_df = self._read_metadata(str(kwargs["metadata"]))
            out["answerability"] = check_answerability(
                meta_df,
                formula=str(kwargs.get("formula", "~ condition")),
                target_column=str(kwargs.get("target_column", "condition")),
                batch_columns=list(kwargs.get("batch_columns") or ()),
                unit_column=kwargs.get("unit_column"),
            )
        return out

    def _handle_bulk_de(self, **kwargs: Any) -> dict[str, Any]:
        expr_path = self._resolve_ws_path(str(kwargs["expression"]))
        meta_df = self._read_metadata(str(kwargs["metadata"]))
        self._record_sensitive_ids_from_df(meta_df, unit_column=kwargs.get("unit_column"))
        eff_path = (
            self._resolve_ws_path(str(kwargs["effective_lengths"]))
            if kwargs.get("effective_lengths")
            else None
        )
        eff_lengths: np.ndarray | None = None
        if eff_path is not None:
            eff_df = self._read_metadata(str(eff_path))
            eff_lengths = np.asarray(eff_df.select_dtypes(include=["number"]), dtype=float)
        insp = inspect_expression_artifact(
            expr_path,
            layer=kwargs.get("layer"),
            declared_class=kwargs.get("measurement_class"),
            effective_lengths_path=eff_path,
        )
        meas_class = str(kwargs.get("measurement_class") or insp.measurement_class)
        if meas_class in ("raw_integer_counts", "length_scaled_expected_counts") and (
            not insp.count_1_verified
        ):
            raise PermissionError(f"COUNT-1 verification failed: {insp.reasons}")
        if expr_path.name.lower().endswith((".csv", ".tsv", ".parquet", ".arrow", ".ipc")):
            df = self._read_table_file(expr_path)
            id_col = df.columns[0]
            gene_ids = df[id_col].astype(str).tolist()
            mat = np.asarray(df.iloc[:, 1:], dtype=float)
        else:
            store = ChunkedExpressionStore(expr_path, layer=kwargs.get("layer"))
            gene_ids = store.var_names
            blocks = [b.toarray() for b in store.iter_csr_blocks()]
            mat = np.vstack(blocks).T if blocks else np.zeros((len(gene_ids), len(meta_df)))
        ans = check_answerability(
            meta_df,
            formula=str(kwargs["formula"]),
            target_column=str(kwargs["target_term"]),
            batch_columns=list(kwargs.get("batch_columns") or ()),
            unit_column=kwargs.get("unit_column"),
        )
        if not ans["answerable"]:
            raise ValueError(f"Design rejected by answerability gate: {ans['refusal_codes']}")
        res = run_bulk_de(
            mat,
            gene_ids,
            meta_df,
            formula=str(kwargs["formula"]),
            target_term=str(kwargs["target_term"]),
            measurement_class=meas_class,  # type: ignore[arg-type]
            effective_lengths=eff_lengths,
            control_genes=(
                [str(g) for g in kwargs["control_genes"]] if kwargs.get("control_genes") else None
            ),
            fdr=float(kwargs.get("fdr", 0.05)),
        )
        tid, out_path, digest = self._save_result_table("bulk_de", res["rows"])
        return {
            "kernel_id": "bulk_de",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "model": res["model"],
            "normalization": res["normalization"],
            "n_rows": len(res["rows"]),
            "biological_unit_count": ans["biological_unit_count"],
        }

    def _handle_scrna_pseudobulk(self, **kwargs: Any) -> dict[str, Any]:
        expr_path = self._resolve_ws_path(str(kwargs["expression"]))
        insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        if not insp.count_1_verified:
            raise PermissionError(
                f"COUNT-1 verification failed for scRNA pseudobulk: {insp.reasons}"
            )
        res = run_scrna_pseudobulk_dreamlet(
            expr_path,
            condition_column=str(kwargs["condition_column"]),
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            unit_column=kwargs.get("unit_column"),
            cell_type_column=kwargs.get("cell_type_column"),
            target_cell_type=kwargs.get("target_cell_type"),
            covariates=tuple(str(c) for c in (kwargs.get("covariates") or ())),
            layer=kwargs.get("layer"),
            min_cells_per_donor=int(kwargs.get("min_cells_per_donor", 5)),
            fdr=float(kwargs.get("fdr", 0.05)),
        )
        tid, out_path, digest = self._save_result_table("pb_de", res["rows"])
        lodo_rows: list[dict[str, Any]] = []
        raw_lodo = dict(res.get("lodo_fits") or {})
        for donor_id, drows in raw_lodo.items():
            for idx, r in enumerate(drows):
                lodo_rows.append({"lodo_fold": str(donor_id), "row_index": idx, **dict(r)})
        lodo_tid, _, lodo_sha = self._save_result_table("pb_lodo", lodo_rows)
        if raw_lodo:
            self.ledger.add_private_identifiers([str(k) for k in raw_lodo])
        return {
            "kernel_id": "scrna_pseudobulk_dreamlet",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "lodo_table_id": lodo_tid,
            "lodo_table_sha256": lodo_sha,
            "donor_count": res["donor_count"],
            "biological_unit_count": res["donor_count"],
            "n_cells_observed": res["n_cells_observed"],
            "n_genes": res["n_genes"],
            "lodo_leaveout_count": len(raw_lodo),
        }

    def _handle_spatial_svg(self, **kwargs: Any) -> dict[str, Any]:
        expr_path = self._resolve_ws_path(str(kwargs["expression"]))
        import anndata as ad

        adata = ad.read_h5ad(expr_path)
        coords = np.asarray(adata.obsm["spatial"], dtype=float)
        sec_col = str(kwargs.get("section_column", "section"))
        sections = (
            adata.obs[sec_col].astype(str).tolist()
            if sec_col in adata.obs.columns
            else ["S1"] * adata.n_obs
        )
        graph = build_tissue_graph(coords, sections, mode="knn", k_neighbors=6)
        mat = adata.X if sp.isspmatrix_csr(adata.X) else sp.csr_matrix(adata.X)
        res = run_sparse_spatial_svg(
            mat,
            graph,
            [str(g) for g in adata.var_names],
            min_nonzero_spots=int(kwargs.get("min_nonzero_spots", 5)),
        )
        tid, out_path, digest = self._save_result_table("svg", res["rows"])
        return {
            "kernel_id": "spatial_svg",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_spots": res["n_spots"],
        }

    def _handle_meta_analysis(self, **kwargs: Any) -> dict[str, Any]:
        study_tables_in = list(kwargs.get("study_table_ids") or ())
        studies: list[dict[str, tuple[float, float]]] = []
        universe: set[str] = set()
        for tid in study_tables_in:
            df = pd.read_parquet(self._resolve_table(str(tid)))
            tbl: dict[str, tuple[float, float]] = {}
            for _, row in df.iterrows():
                if pd.notna(row.get("effect")) and pd.notna(row.get("se")):
                    fid = str(row["feature_id"])
                    tbl[fid] = (float(row["effect"]), float(row["se"]))
                    universe.add(fid)
            studies.append(tbl)
        rows = meta_analyze_genes(studies, gene_universe=sorted(universe))
        tid, out_path, digest = self._save_result_table("meta", rows)
        return {
            "kernel_id": "meta_analysis",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_rows": len(rows),
        }

    def _handle_scrna_ccc(self, **kwargs: Any) -> dict[str, Any]:
        expr_path = self._resolve_ws_path(str(kwargs["expression"]))
        pairs = [tuple(p) for p in kwargs["lr_pairs"]]
        res = run_scrna_ccc(
            expr_path,
            [(str(a), str(b)) for a, b in pairs],
            cell_type_column=str(kwargs["cell_type_column"]),
            condition_column=str(kwargs["condition_column"]),
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            unit_column=kwargs.get("unit_column"),
        )
        tid, out_path, digest = self._save_result_table("ccc", res["rows"])
        return {
            "kernel_id": "scrna_ccc",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_rows": len(res["rows"]),
        }

    def _handle_pathways_ulm(self, **kwargs: Any) -> dict[str, Any]:
        df = pd.read_parquet(self._resolve_table(str(kwargs["table_id"])))
        df_valid = df.dropna(subset=["effect"])
        rows = pathway_ulm_activity(
            np.asarray(df_valid["effect"], dtype=float),
            df_valid["feature_id"].astype(str).tolist(),
            dict(kwargs["regulon_weights"]),
        )
        tid, out_path, digest = self._save_result_table("ulm", rows)
        return {
            "kernel_id": "pathways_ulm",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "n_rows": len(rows),
        }

    def _handle_scrna_nb_countsplit(self, **kwargs: Any) -> dict[str, Any]:
        expr_path = self._resolve_ws_path(str(kwargs["expression"]))
        insp = inspect_expression_artifact(expr_path, layer=kwargs.get("layer"))
        if not insp.count_1_verified:
            raise PermissionError(f"COUNT-1 check failed for countsplit: {insp.reasons}")
        store = ChunkedExpressionStore(expr_path, layer=kwargs.get("layer"))
        theta = np.full(store.n_vars, float(kwargs.get("theta", 10.0)), dtype=float)
        f1, f2, summary = run_nb_countsplit(
            store.iter_csr_blocks(),
            theta,
            fraction=float(kwargs.get("fraction", 0.5)),
            seed=int(kwargs.get("seed", 42)),
        )
        sid = self._active_session_id()
        fold_ids: list[str] = []
        for idx, mat in ((1, f1), (2, f2)):
            fid = f"tbl_cs_fold{idx}_{uuid.uuid4().hex[:10]}"
            out_h5ad = self.outputs_dir / f"{fid}.h5ad"
            ad.AnnData(
                X=mat,
                obs=pd.DataFrame(index=store.obs_names),
                var=pd.DataFrame(index=store.var_names),
            ).write_h5ad(out_h5ad)
            self._register_derived_artifact(
                artifact_id=fid,
                session_id=sid,
                path=out_h5ad,
                fmt="h5ad",
                source_lane="tier1_curated",
                metadata={"fold": idx, "n_obs": int(store.n_obs), "n_vars": int(store.n_vars)},
            )
            fold_ids.append(fid)
        sum_tid, sum_path, sum_sha = self._save_result_table("cs_diag", [dict(summary)])
        return {
            "kernel_id": "scrna_nb_countsplit",
            "fold_1_table_id": fold_ids[0],
            "fold_2_table_id": fold_ids[1],
            "summary_table_id": sum_tid,
            "table_path": to_opaque_workspace_path(sum_path, self.workspace),
            "table_sha256": sum_sha,
            "summary": dict(summary),
        }

    def _handle_scrna_propeller(self, **kwargs: Any) -> dict[str, Any]:
        raw_tbl = kwargs.get("counts_table") or kwargs.get("table_id")
        if raw_tbl is None:
            raise ValueError("scrna_propeller requires 'counts_table' path or table_id")
        tbl_str = str(raw_tbl)
        is_tbl_id = bool(
            _SAFE_TABLE_ID_RE.fullmatch(tbl_str)
            and not tbl_str.endswith((".csv", ".tsv", ".parquet"))
        )
        df = (
            self._read_table_file(self._resolve_table(tbl_str))
            if is_tbl_id
            else self._read_metadata(tbl_str)
        )
        arm_col = str(kwargs.get("arm_column", "condition"))
        if arm_col not in df.columns:
            arm_col = "arm" if "arm" in df.columns else df.columns[1]
        self._record_sensitive_ids_from_df(df)
        donor_arms = df[arm_col].astype(str).tolist()
        numeric_cols = [c for c in df.select_dtypes(include=["number"]).columns if c != arm_col]
        transform: Literal["logit", "asin"] = (
            "asin" if kwargs.get("transform") == "asin" else "logit"
        )
        res = run_scrna_propeller(
            np.asarray(df[numeric_cols], dtype=float),
            [str(c) for c in numeric_cols],
            donor_arms,
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            transform=transform,
        )
        tid, out_path, digest = self._save_result_table("propeller", res["rows"])
        return {
            "kernel_id": "scrna_propeller",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "transform": res["transform"],
            "n_rows": len(res["rows"]),
            "biological_unit_count": len(donor_arms),
        }

    def _resolve_table(self, table_id: str) -> Path:
        if not _SAFE_TABLE_ID_RE.fullmatch(table_id):
            raise PermissionError(f"Invalid table_id format: {table_id!r}")
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT relative_path, sha256 FROM artifacts WHERE artifact_id = ?",
                (table_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown table_id or artifact_id: {table_id}")
        resolved = self._resolve_ws_path(str(row["relative_path"]))
        if not resolved.exists() or not resolved.is_file():
            raise FileNotFoundError(f"Artifact file missing on disk: {table_id}")
        actual_sha = sha256_file(resolved)
        if actual_sha != str(row["sha256"]):
            raise PermissionError(
                f"Artifact integrity check failed for {table_id!r}: SHA-256 mismatch"
            )
        return resolved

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
        """Return all 17 MCP Tool descriptors (total JSON size <= 25 KiB)."""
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
        receipt = self._emit_receipt(session_id, kind, scrubbed)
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

    def _tool_session_state(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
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
                    "SELECT aim_id, kind, claim_type, epistemic_state, claim_tier, disposition, "
                    "updated_revision FROM aims WHERE session_id = ? ORDER BY aim_id",
                    (sid,),
                ).fetchall()
            ]
            plans = [
                dict(r)
                for r in conn.execute(
                    "SELECT plan_id, aim_id, kernel_id, purpose, calibration_status, plan_sha256 "
                    "FROM plans WHERE session_id = ? ORDER BY created_at",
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
        stop = evaluate_stopping(self.ledger, session_id=sid)
        return list(
            self._ok(
                sid,
                "session_state",
                {
                    "session": dict(srow),
                    "aims": aims,
                    "plans": plans,
                    "runs": runs,
                    "reviews": reviews,
                    "stopping": stop,
                },
            )
        )

    def _tool_run_receipt(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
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
        receipt_obj = parse_strict_json(str(row["receipt_json"])) if row["receipt_json"] else {}
        if not isinstance(receipt_obj, dict):
            raise ValueError("Corrupt stored run receipt JSON")
        if row["receipt_sha256"] and sha256_json(receipt_obj) != str(row["receipt_sha256"]):
            raise PermissionError("Stored run receipt SHA-256 verification failed")
        tasks_obj = parse_strict_json(str(row["tasks_json"])) if row["tasks_json"] else []
        return list(
            self._ok(
                sid,
                "run_receipt",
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
            )
        )

    def _tool_session_open(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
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
        return list(self._ok(sid, "session_open", {"session": info, "stopping": stop}))

    def _tool_intake_inspect(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        resolved = self._resolve_ws_path(str(args["path"]))
        rel = to_opaque_workspace_path(resolved, self.workspace)
        eff = (
            self._resolve_ws_path(str(args["effective_lengths_path"]))
            if args.get("effective_lengths_path")
            else None
        )
        declared: Any = args.get("declared_class")
        insp = inspect_expression_artifact(
            resolved,
            layer=args.get("layer"),
            declared_class=declared,
            effective_lengths_path=eff,
        )
        if aid_path_is_tabular := resolved.name.lower().endswith(
            (".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc")
        ):
            self._record_sensitive_ids_from_df(self._read_table_file(resolved))
        elif insp.format in ("h5ad", "zarr"):
            try:
                store = ChunkedExpressionStore(resolved, layer=args.get("layer"))
                if not store.obs_frame.empty:
                    self._record_sensitive_ids_from_df(store.obs_frame)
            except Exception:
                pass
        aid = str(args.get("artifact_id") or f"art_{uuid.uuid4().hex[:12]}")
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
        _ = aid_path_is_tabular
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

    def _tool_design_audit(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        meta_df = self._read_metadata(str(args["metadata_path"]))
        unit_col = args.get("unit_column")
        self._record_sensitive_ids_from_df(meta_df, unit_column=unit_col)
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
                "_workspace",
                "design_audit",
                {"answerability": res, "donor_forensics": forensics},
            )
        )

    def _tool_kernel_catalog(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        oci_ready = any(p.ready for p in probe_engines())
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
        sid = str(args["session_id"])
        purpose: Literal["exploratory", "confirmatory", "benchmark"] = args.get(
            "purpose", "confirmatory"
        )
        req = ExecutionRequest(
            session_id=sid,
            branch_id=f"{sid}:main",
            aim_id=args.get("aim_id"),
            execution_lane="tier1_curated",
            kernel_id=str(args["kernel_id"]),
            purpose=purpose,
            design_regime=str(args.get("design_regime", "two_arm_independent_counts")),
            operator_acknowledged_l1=bool(args.get("operator_acknowledged_l1", False)),
            parameters=dict(args["parameters"]),
        )
        frozen = self.executor.freeze_plan(req)
        with self.ledger.transaction() as conn:
            srow = conn.execute(
                "SELECT revision FROM sessions WHERE session_id = ?", (sid,)
            ).fetchone()
            frozen["session_revision"] = int(srow["revision"]) if srow is not None else 1
        return list(self._ok(sid, "plan_freeze", frozen))

    def _tool_kernel_run(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        wait_sec = float(args.get("wait_sec", 30.0))
        purpose: Literal["exploratory", "confirmatory", "benchmark"] = args.get(
            "purpose", "confirmatory"
        )
        req = ExecutionRequest(
            session_id=sid,
            branch_id=f"{sid}:main",
            aim_id=args.get("aim_id"),
            plan_id=args.get("plan_id"),
            execution_lane="tier1_curated",
            kernel_id=str(args["kernel_id"]),
            purpose=purpose,
            design_regime=str(args.get("design_regime", "two_arm_independent_counts")),
            operator_acknowledged_l1=bool(args.get("operator_acknowledged_l1", False)),
            parameters=dict(args["parameters"]),
        )
        job = self.supervisor.submit(req, wait_sec=wait_sec)
        res = job.result
        receipt = (
            res.execution_receipt_sha256
            if res is not None
            else self._emit_receipt(sid, "kernel_queued", {"job_id": job.job_id})
        )
        body: dict[str, Any] = {
            "ok": job.status == "completed",
            "job_id": job.job_id,
            "status": job.status,
            "tasks": job.tasks,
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
        sid = str(args["session_id"])
        req = ExecutionRequest(
            session_id=sid,
            branch_id=f"{sid}:main",
            aim_id=args.get("aim_id"),
            execution_lane="tier2_exploratory",
            kernel_id=f"exploratory_{args['language']}",
            purpose="exploratory",
            inline_code=str(args["inline_code"]),
            language=args["language"],
            input_artifact_ids=tuple(str(x) for x in (args.get("input_artifact_ids") or ())),
        )
        job = self.supervisor.submit(req, wait_sec=float(args.get("wait_sec", 30.0)))
        res = job.result
        receipt = (
            res.execution_receipt_sha256
            if res is not None
            else self._emit_receipt(sid, "exploratory_queued", {"job_id": job.job_id})
        )
        body: dict[str, Any] = {
            "ok": job.status == "completed",
            "job_id": job.job_id,
            "status": job.status,
            "tasks": job.tasks,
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
        sid = str(args["session_id"])
        res = propose_aim(
            self.ledger,
            session_id=sid,
            aim_id=str(args["aim_id"]),
            kind=str(args["kind"]),
            question=str(args["question"]),
            estimand=str(args["estimand"]),
            claim_type=str(args["claim_type"]),
            definition={},
        )
        parent_ids = list(args.get("parent_artifact_ids") or ())
        if parent_ids:
            with self.ledger.transaction() as conn:
                for aid in parent_ids:
                    add_dependency_edge(
                        conn,
                        session_id=sid,
                        source_kind="artifact",
                        source_id=str(aid),
                        target_kind="aim",
                        target_id=str(args["aim_id"]),
                        edge_use="compute",
                    )
        return list(self._ok(sid, "aim_propose", res))

    def _insert_verified_approval(
        self,
        conn: Any,
        *,
        session_id: str,
        plan_id: str,
        plan_sha256: str,
        rec: dict[str, Any],
    ) -> None:
        seq, _ = self.ledger.append_event(
            conn,
            session_id=session_id,
            kind="approval_verified",
            payload={"plan_id": plan_id, "role": rec["role"], "signer_id": rec["signer_id"]},
        )
        conn.execute(
            "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
            "signer_id, public_key_sha256, nonce, approval_sha256, signature, payload_json, "
            "verified_at, event_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"app-{uuid.uuid4().hex[:12]}",
                plan_id,
                plan_sha256,
                rec["role"],
                rec["key_id"],
                rec["signer_id"],
                rec["public_key_sha256"],
                rec["nonce"],
                rec["approval_sha256"],
                rec["signature"],
                rec["payload_json"],
                utc_now_iso(),
                seq,
            ),
        )

    def _tool_aim_transition(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        aim_id = str(args["aim_id"])
        target = args["target_state"]
        plan_id = args.get("plan_id")

        if plan_id and (args.get("approvals") or args.get("approval")):
            trust_store = load_trust_store(self.workspace, required=True)
            with self.ledger.transaction() as conn:
                prow = conn.execute(
                    "SELECT plan_sha256 FROM plans WHERE plan_id = ? AND session_id = ?",
                    (str(plan_id), sid),
                ).fetchone()
                if prow is None:
                    raise ValueError(f"Unknown plan_id: {plan_id}")
                srow = conn.execute(
                    "SELECT revision FROM sessions WHERE session_id = ?", (sid,)
                ).fetchone()
                expected_rev = int(srow["revision"]) if srow is not None else 1
                plan_sha = str(prow["plan_sha256"])
                raw_list = args.get("approvals")
                if raw_list is not None:
                    recs = verify_dual_approvals(
                        plan_sha256=plan_sha,
                        plan_id=str(plan_id),
                        session_id=sid,
                        approvals=list(raw_list),
                        signers=trust_store,
                        acceptable_role_pairs=(
                            ("author", "reviewer"),
                            ("author", "operator"),
                            ("operator", "reviewer"),
                        ),
                        expected_revision=expected_rev,
                    )
                else:
                    recs = [
                        verify_approval(
                            plan_sha256=plan_sha,
                            plan_id=str(plan_id),
                            session_id=sid,
                            approval=args["approval"],
                            signers=trust_store,
                            expected_revision=expected_rev,
                        )
                    ]
                for rec in recs:
                    self._insert_verified_approval(
                        conn,
                        session_id=sid,
                        plan_id=str(plan_id),
                        plan_sha256=plan_sha,
                        rec=rec,
                    )

        if target == "E5":
            if not plan_id:
                raise PermissionError("Transition to E5 requires a frozen plan_id")
            with self.ledger.transaction() as conn:
                arows = conn.execute(
                    "SELECT role, signer_id, public_key_sha256 FROM approvals WHERE plan_id = ?",
                    (str(plan_id),),
                ).fetchall()
            subjects = {str(r["signer_id"]) for r in arows}
            keys = {str(r["public_key_sha256"]) for r in arows}
            roles = {str(r["role"]) for r in arows}
            pairs = (("author", "reviewer"), ("author", "operator"), ("operator", "reviewer"))
            valid_pair = any(roles >= set(pair) for pair in pairs)
            if len(subjects) < 2 or len(keys) < 2 or not valid_pair:
                raise PermissionError(
                    "Transition to E5 requires dual distinct-signer Ed25519 approvals "
                    "from trusted signers"
                )

        outcome: dict[str, Any] | None = None
        if target == "E_ABSTAIN":
            outcome = calibrated_abstention(
                reason_code="OPERATOR_OR_GATE_ABSTENTION",
                explanation=str(args.get("reason") or "Abstained due to unmet validity gate"),
                blocking_gates=[str(args.get("reason") or "validity_gate")],
            )
        res = transition_aim(
            self.ledger,
            session_id=sid,
            aim_id=aim_id,
            target_state=target,
            plan_id=str(plan_id) if plan_id else None,
            run_id=str(args["run_id"]) if args.get("run_id") else None,
            review_id=str(args["review_id"]) if args.get("review_id") else None,
            requested_tier=args.get("requested_tier", "none"),
            outcome=outcome,
            reason=str(args.get("reason") or ""),
        )
        return list(self._ok(sid, "aim_transition", res))

    def _tool_query_table(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        path = self._resolve_table(str(args["table_id"]))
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
        return list(self._ok("_workspace", "query_table", page))

    def _derive_plot_epistemic_header(
        self,
        *,
        session_id: str,
        aim_id: str | None,
        run_id: str | None,
        df: pd.DataFrame,
    ) -> EpistemicPlotHeader:
        ev_level: Literal["L1", "L2", "L3"] = "L1"
        ep_status: Literal["exploratory", "confirmatory", "descriptive"] = "exploratory"
        bio_units = 1
        with self.ledger.transaction() as conn:
            if run_id:
                rrow = conn.execute(
                    "SELECT r.evidence_tier, r.receipt_json, p.purpose "
                    "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                    "WHERE r.run_id = ? AND r.session_id = ?",
                    (run_id, session_id),
                ).fetchone()
                if rrow is not None:
                    etier = str(rrow["evidence_tier"])
                    if etier in ("L1", "L2", "L3"):
                        ev_level = etier  # type: ignore[assignment]
                    purp = str(rrow["purpose"])
                    ep_status = (
                        "confirmatory"
                        if purp == "confirmatory"
                        else ("descriptive" if purp == "benchmark" else "exploratory")
                    )
                    if rrow["receipt_json"]:
                        rec_obj = parse_strict_json(str(rrow["receipt_json"]))
                        if isinstance(rec_obj, dict) and rec_obj.get("biological_unit_count"):
                            bio_units = max(1, int(rec_obj["biological_unit_count"]))
            if aim_id:
                arow = conn.execute(
                    "SELECT epistemic_state, claim_tier FROM aims "
                    "WHERE session_id = ? AND aim_id = ?",
                    (session_id, aim_id),
                ).fetchone()
                if arow is not None:
                    ctier = str(arow["claim_tier"])
                    if ctier in ("L1", "L2", "L3"):
                        ev_level = ctier  # type: ignore[assignment]
                    if str(arow["epistemic_state"]) in ("E5", "E6"):
                        ep_status = "confirmatory"
        return EpistemicPlotHeader(
            evidence_level=ev_level,
            epistemic_status=ep_status,
            biological_unit_count=bio_units,
            observation_count=int(len(df)),
            tested_universe_size=int(len(df)),
        )

    def _tool_plot_render(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        table_path = self._resolve_table(str(args["table_id"]))
        df = self._read_table_file(table_path)
        chart_type: Any = args["chart_type"]
        x_field = str(args.get("x_field") or "effect")
        y_field = str(args.get("y_field") or "q_value")
        group_field = args.get("group_field")
        kde_profiles = (
            compute_kde_violin_profiles(df, group_col=str(group_field), value_col=x_field)
            if chart_type == "violin_kde" and group_field
            else ()
        )
        plot_id = f"plt_{uuid.uuid4().hex[:10]}"
        header = self._derive_plot_epistemic_header(
            session_id=sid,
            aim_id=str(args["aim_id"]) if args.get("aim_id") else None,
            run_id=str(args["run_id"]) if args.get("run_id") else None,
            df=df,
        )
        spec = PlotSpecV2(
            plot_id=plot_id,
            chart_type=chart_type,
            title=str(args["title"]),
            data_artifact_sha256=sha256_file(table_path),
            x_field=x_field,
            y_field=y_field,
            group_field=str(group_field) if group_field else None,
            feature_field="feature_id" if "feature_id" in df.columns else None,
            epistemic_header=header,
            kde_profiles=kde_profiles,
        )
        png_path = self.outputs_dir / f"{plot_id}.png"
        exp = export_publication_figure(spec, output_path=png_path, fmt="png", data=df, dpi=150)
        b64_png = base64.b64encode(png_path.read_bytes()).decode("ascii")
        self._register_derived_artifact(
            artifact_id=plot_id,
            session_id=sid,
            path=png_path,
            fmt="png",
            source_lane="export",
            measurement_class="plot_spec",
            metadata={"chart_type": str(chart_type), "figure_sha256": exp["figure_sha256"]},
        )

        receipt = self._emit_receipt(
            sid,
            "plot_render",
            {
                "plot_id": plot_id,
                "chart_type": str(chart_type),
                "figure_sha256": exp["figure_sha256"],
                "provenance_sha256": exp.get("provenance_sha256", ""),
            },
        )
        meta = {
            "ok": True,
            "plot_id": plot_id,
            "chart_type": chart_type,
            "figure_sha256": exp["figure_sha256"],
            "figure_path": to_opaque_workspace_path(png_path, self.workspace),
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
        }
        return [
            mcp_types.TextContent(type="text", text=canonical_json_str(meta)),
            mcp_types.ImageContent(type="image", data=b64_png, mimeType="image/png"),
        ]

    def _load_run_for_critic(
        self,
        *,
        session_id: str,
        aim_id: str,
        run_id: str,
        req_table_id: str | None,
    ) -> tuple[str, Path | None, str | None]:
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT r.status, r.receipt_json, p.calibration_status, p.aim_id AS plan_aim_id "
                "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "WHERE r.run_id = ? AND r.session_id = ?",
                (run_id, session_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown run_id {run_id!r} in session {session_id!r}")
        if str(row["status"]) != "completed":
            raise ValueError(f"critic_review requires a completed run; got {row['status']!r}")
        receipt = parse_strict_json(str(row["receipt_json"])) if row["receipt_json"] else {}
        if not isinstance(receipt, dict):
            receipt = {}
        run_aim = receipt.get("aim_id") or row["plan_aim_id"]
        if run_aim is not None and str(run_aim) != aim_id:
            raise PermissionError("run_id belongs to a different aim_id")
        rec_tid = receipt.get("table_id")
        rec_sha = receipt.get("table_sha256")
        if req_table_id and rec_tid and str(req_table_id) != str(rec_tid):
            raise PermissionError("Requested table_id does not match run receipt table_id")
        eff_tid = str(req_table_id or rec_tid) if (req_table_id or rec_tid) else None
        resolved = self._resolve_table(eff_tid) if eff_tid else None
        if resolved is not None and rec_sha and sha256_file(resolved) != str(rec_sha):
            raise PermissionError("Table digest disagrees with run receipt table_sha256")
        return str(row["calibration_status"]), resolved, eff_tid

    def _collect_critic_probes(
        self,
        *,
        args: dict[str, Any],
        primary_rows: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[str]]:
        probes: dict[str, Any] = {}
        holds: list[str] = []
        lodo_fits: dict[str, list[dict[str, Any]]] | None = None
        if args.get("lodo_table_id"):
            ldf = self._read_table_file(self._resolve_table(str(args["lodo_table_id"])))
            grouped: dict[str, list[dict[str, Any]]] = {}
            for _, row in ldf.iterrows():
                rdict = dict(row)
                fold_key = str(rdict.pop("lodo_fold", "fold"))
                grouped.setdefault(fold_key, []).append(rdict)
            lodo_fits = grouped
        elif args.get("lodo_fits"):
            lodo_fits = dict(args["lodo_fits"])

        if lodo_fits and primary_rows:
            lodo = run_lodo_probe(primary_rows, lodo_fits)
            probes["FP-LODO"] = lodo
            holds.extend(lodo.get("holds", []))
        if args.get("empty_droplet_counts") and primary_rows:
            amb = run_ambient_probe(primary_rows, dict(args["empty_droplet_counts"]))
            probes["FP-AMBIENT"] = amb
            holds.extend(amb.get("holds", []))
        if args.get("library_depths") and args.get("group_labels") and primary_rows:
            depth = run_depth_probe(
                primary_rows,
                [float(x) for x in args["library_depths"]],
                [str(x) for x in args["group_labels"]],
            )
            probes["FP-DEPTH"] = depth
            holds.extend(depth.get("holds", []))
        if args.get("donor_proportions"):
            comp = run_composition_probe(dict(args["donor_proportions"]))
            probes["FP-COMP"] = comp
            holds.extend(comp.get("holds", []))
        if args.get("null_table_id"):
            ndf = self._read_table_file(self._resolve_table(str(args["null_table_id"])))
            if "p_value" in ndf.columns:
                p_null = [float(x) for x in ndf["p_value"].dropna().tolist()]
                null_probe = run_null_probe(p_null)
                probes["FP-NULL"] = null_probe
                holds.extend(null_probe.get("holds", []))
        return probes, holds

    def _tool_critic_review(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        aim_id = str(args["aim_id"])
        run_id = str(args["run_id"])
        claim_type: Any = args["claim_type"]
        req_tier: Any = args["requested_tier"]

        cal_status, prim_path, prim_tid = self._load_run_for_critic(
            session_id=sid,
            aim_id=aim_id,
            run_id=run_id,
            req_table_id=str(args["table_id"]) if args.get("table_id") else None,
        )
        holds = validate_claim_scope(
            claim_type=claim_type,
            design_kind=str(args.get("design_kind", "observational")),
            calibration_status=cal_status,
            requested_tier=req_tier,
        )
        primary_rows: list[dict[str, Any]] = []
        if prim_path is not None:
            df = self._read_table_file(prim_path)
            est_df = df.dropna(subset=["effect", "q_value"]) if "effect" in df.columns else df
            primary_rows = est_df.to_dict(orient="records")
        probes, probe_holds = self._collect_critic_probes(args=args, primary_rows=primary_rows)
        holds.extend(probe_holds)

        corrob: dict[str, Any] | None = None
        if req_tier == "L3":
            if not args.get("external_table_id") or not primary_rows or prim_path is None:
                holds.append("L3_requires_external_cohort_table")
            else:
                ext_tid = str(args["external_table_id"])
                ext_path = self._resolve_table(ext_tid)
                if (prim_tid and ext_tid == prim_tid) or sha256_file(ext_path) == sha256_file(
                    prim_path
                ):
                    holds.append("L3_external_cohort_must_be_distinct_from_primary")
                else:
                    ext_df = self._read_table_file(ext_path)
                    ext_rows = ext_df.dropna(subset=["effect", "q_value"]).to_dict(orient="records")
                    corrob = corroborate_external_cohort(
                        primary_rows=primary_rows,
                        external_rows=ext_rows,
                        claim_type=claim_type,
                    )
                    if not corrob["corroborated"]:
                        holds.append(
                            f"L3_corroboration_failed:{corrob.get('reason', 'discordant')}"
                        )

        verdict = "VETO" if holds else "PASS"
        tier_granted = "none" if holds else req_tier
        review_id = f"rev-{uuid.uuid4().hex[:14]}"
        report = {
            "review_id": review_id,
            "verdict": verdict,
            "claim_tier": tier_granted,
            "holds": sorted(set(holds)),
            "probes": probes,
            "corroboration": corrob,
            "clinical_release_allowed": False,
        }
        report_sha = sha256_json(report)
        with self.ledger.transaction() as conn:
            conn.execute(
                "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                "claim_tier, stale, report_json, report_sha256, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (
                    review_id,
                    sid,
                    aim_id,
                    run_id,
                    verdict,
                    tier_granted,
                    canonical_json_str(report),
                    report_sha,
                    utc_now_iso(),
                ),
            )
        return list(self._ok(sid, "critic_review", report))

    def _tool_literature_search(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        safe_query = scrub_sensitive_text(
            str(args["query"]),
            workspace=self.workspace,
            private_identifiers=self._all_private_identifiers(),
        )
        res = search_public_literature(
            query=safe_query,
            workspace_mode=self.policy.workspace_mode,
            provider=str(args.get("provider", "europepmc")),
            max_results=int(args.get("max_results", 5)),
        )
        sid = str(args.get("session_id") or "_workspace")
        if args.get("session_id") and args.get("aim_id"):
            with self.ledger.transaction() as conn:
                lit_prov = res.get("provider", "literature")
                lit_sig = sha256_json({"q": safe_query})[:12]
                add_dependency_edge(
                    conn,
                    session_id=sid,
                    source_kind="literature",
                    source_id=f"{lit_prov}:{lit_sig}",
                    target_kind="aim",
                    target_id=str(args["aim_id"]),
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
