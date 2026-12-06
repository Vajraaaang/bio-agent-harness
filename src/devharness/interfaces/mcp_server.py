"""Single typed STDIO MCP control plane (14 focused tools, <= 25 KiB tools/list)."""

from __future__ import annotations

import asyncio
import base64
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import mcp.types as mcp_types
import numpy as np
import pandas as pd
import pyarrow as pa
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
from devharness.bio.kernels.registry import get_kernel, list_kernels
from devharness.bio.kernels.scrna_ccc import run_scrna_ccc
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.kernels.spatial import build_tissue_graph, run_sparse_spatial_svg
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.probes import run_ambient_probe, run_depth_probe, run_lodo_probe, run_null_probe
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
    sha256_file,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import (
    add_dependency_edge,
    calibrated_abstention,
    evaluate_stopping,
    propose_aim,
    transition_aim,
)
from devharness.custody.fs import canonical_workspace_path
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import load_workspace_policy
from devharness.custody.trust import TrustedSigner, verify_approval
from devharness.interfaces.mcp_diagnostics import (
    build_diagnostic,
    to_opaque_workspace_path,
)
from devharness.interfaces.mcp_literature import search_public_literature
from devharness.interfaces.mcp_query import query_result_table
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor
from devharness.runtime.images import probe_engines
from devharness.runtime.supervisor import JobSupervisor

MAX_TOOLS_LIST_BYTES = 25_600


def _tool(name: str, description: str, props: dict[str, Any], req: list[str]) -> mcp_types.Tool:
    return mcp_types.Tool(
        name=name,
        description=description,
        inputSchema={
            "type": "object",
            "properties": props,
            "required": req,
            "additionalProperties": False,
        },
    )


TOOLS: tuple[mcp_types.Tool, ...] = (
    _tool(
        "workspace_status",
        "Inspect workspace policy, ledger integrity, DAG root, and ready OCI engines.",
        {},
        [],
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
    ),
    _tool(
        "kernel_catalog",
        "List Tier 1 kernels with typed input/output ports and calibration status.",
        {"kernel_id": {"type": "string"}},
        [],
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
            "signer": {"type": "object"},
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
    ),
    _tool(
        "plot_render",
        "Render a receipt-bound PlotSpecV2 figure (>=640px PNG ImageContent + metadata).",
        {
            "session_id": {"type": "string"},
            "chart_type": {"type": "string"},
            "title": {"type": "string"},
            "table_id": {"type": "string"},
            "x_field": {"type": "string"},
            "y_field": {"type": "string"},
            "group_field": {"type": "string"},
            "evidence_level": {"type": "string", "enum": ["L1", "L2", "L3"]},
            "epistemic_status": {
                "type": "string",
                "enum": ["exploratory", "confirmatory", "descriptive"],
            },
            "biological_unit_count": {"type": "integer"},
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
            "claim_type": {"type": "string"},
            "design_kind": {"type": "string"},
            "requested_tier": {"type": "string", "enum": ["L1", "L2", "L3"]},
            "calibration_status": {"type": "string"},
            "lodo_fits": {"type": "object"},
            "empty_droplet_counts": {"type": "object"},
        },
        ["session_id", "aim_id", "claim_type", "requested_tier"],
    ),
    _tool(
        "literature_search",
        "Search allowlisted HTTPS literature APIs (claim support only; disabled offline).",
        {
            "query": {"type": "string"},
            "provider": {"type": "string", "enum": ["europepmc", "openalex"]},
            "max_results": {"type": "integer"},
        },
        ["query"],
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
        state_root = self.workspace / ".devharness-daemon"
        self.outputs_dir = state_root / "outputs"
        self.outputs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ledger = CustodyLedger(state_root / "devharness.sqlite3")
        self.dag = ExecutionDAG(state_root / "dag")
        self._table_paths: dict[str, Path] = {}
        self._private_identifiers: list[str] = []

        self.executor = RuntimeExecutor(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            policy=self.policy,
            tier1_handlers={
                "matrix_audit": self._handle_matrix_audit,
                "bulk_de": self._handle_bulk_de,
                "scrna_pseudobulk_dreamlet": self._handle_scrna_pseudobulk,
                "spatial_svg": self._handle_spatial_svg,
                "meta_analysis": self._handle_meta_analysis,
                "scrna_ccc": self._handle_scrna_ccc,
                "pathways_ulm": self._handle_pathways_ulm,
                "nb_countsplit": self._handle_nb_countsplit,
            },
        )
        self.supervisor = JobSupervisor(self.executor, max_workers=2)

    def _resolve_ws_path(self, raw_path: str) -> Path:
        p = Path(raw_path)
        candidate = p if p.is_absolute() else (self.workspace / p)
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.workspace)
        except ValueError as exc:
            raise PermissionError("Path escapes authorized workspace boundary") from exc
        return resolved

    def _read_metadata(self, rel_path: str) -> pd.DataFrame:
        p = self._resolve_ws_path(rel_path)
        low = p.name.lower()
        if low.endswith(".parquet") or low.endswith(".pq"):
            return pd.read_parquet(p)
        if low.endswith(".tsv"):
            return pd.read_csv(p, sep="\t")
        return pd.read_csv(p)

    def _save_result_table(self, prefix: str, rows: list[dict[str, Any]]) -> tuple[str, Path, str]:
        tid = f"tbl_{prefix}_{uuid.uuid4().hex[:10]}"
        out_path = self.outputs_dir / f"{tid}.parquet"
        df = pd.DataFrame(rows)
        pq.write_table(pa.Table.from_pandas(df), out_path)
        digest = sha256_file(out_path)
        self._table_paths[tid] = out_path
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
        meta_path = self._resolve_ws_path(str(kwargs["metadata"]))
        meta_df = self._read_metadata(str(meta_path))
        eff_lengths: np.ndarray | None = None
        if kwargs.get("effective_lengths"):
            eff_df = self._read_metadata(str(kwargs["effective_lengths"]))
            eff_lengths = np.asarray(eff_df.select_dtypes(include=["number"]), dtype=float)
        meas_class = str(kwargs.get("measurement_class", "raw_integer_counts"))
        if expr_path.name.lower().endswith((".csv", ".tsv", ".parquet")):
            df = self._read_metadata(str(expr_path))
            id_col = df.columns[0]
            gene_ids = df[id_col].astype(str).tolist()
            mat = np.asarray(df.iloc[:, 1:], dtype=float)
        else:
            store = ChunkedExpressionStore(expr_path, layer=kwargs.get("layer"))
            # AnnData/Zarr is obs x vars; transpose for gene x sample bulk DE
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
        res = run_scrna_pseudobulk_dreamlet(
            expr_path,
            condition_column=str(kwargs["condition_column"]),
            numerator=str(kwargs["numerator"]),
            denominator=str(kwargs["denominator"]),
            unit_column=kwargs.get("unit_column"),
            cell_type_column=kwargs.get("cell_type_column"),
            target_cell_type=kwargs.get("target_cell_type"),
            layer=kwargs.get("layer"),
            min_cells_per_donor=int(kwargs.get("min_cells_per_donor", 5)),
            fdr=float(kwargs.get("fdr", 0.05)),
        )
        tid, out_path, digest = self._save_result_table("pb_de", res["rows"])
        return {
            "kernel_id": "scrna_pseudobulk_dreamlet",
            "table_id": tid,
            "table_path": to_opaque_workspace_path(out_path, self.workspace),
            "table_sha256": digest,
            "donor_count": res["donor_count"],
            "n_cells_observed": res["n_cells_observed"],
            "n_genes": res["n_genes"],
            "lodo_fits": res["lodo_fits"],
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

    def _handle_nb_countsplit(self, **kwargs: Any) -> dict[str, Any]:
        store = ChunkedExpressionStore(self._resolve_ws_path(str(kwargs["expression"])))
        theta = np.full(store.n_vars, float(kwargs.get("theta", 10.0)), dtype=float)
        _, _, summary = run_nb_countsplit(
            store.iter_csr_blocks(),
            theta,
            fraction=float(kwargs.get("fraction", 0.5)),
            seed=int(kwargs.get("seed", 42)),
        )
        return dict(summary)

    def _resolve_table(self, table_id: str) -> Path:
        if table_id in self._table_paths:
            return self._table_paths[table_id]
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT relative_path FROM artifacts WHERE artifact_id = ?",
                (table_id,),
            ).fetchone()
        if row is not None:
            return self._resolve_ws_path(str(row["relative_path"]))
        candidate = self.outputs_dir / f"{table_id}.parquet"
        if candidate.exists():
            return candidate
        raise KeyError(f"Unknown table_id or artifact_id: {table_id}")

    def _emit_receipt(self, session_id: str, kind: str, payload: dict[str, Any]) -> str:
        receipt_sha = sha256_json(
            {"kind": kind, "payload": payload, "clinical_release_allowed": False}
        )
        with self.ledger.transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if exists is not None:
                self.ledger.append_event(
                    conn,
                    session_id=session_id,
                    kind=kind,
                    payload={"receipt_sha256": receipt_sha, **payload},
                )
        self.dag.record(kind=kind, payload={"receipt_sha256": receipt_sha, **payload})
        return receipt_sha

    def list_tools(self) -> list[mcp_types.Tool]:
        """Return all 14 MCP Tool descriptors (total JSON size <= 25 KiB)."""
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
            private_identifiers=self._private_identifiers,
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
        dispatch: dict[
            str,
            Callable[[dict[str, Any]], list[mcp_types.TextContent | mcp_types.ImageContent]],
        ] = {
            "workspace_status": self._tool_workspace_status,
            "session_open": self._tool_session_open,
            "intake_inspect": self._tool_intake_inspect,
            "design_audit": self._tool_design_audit,
            "kernel_catalog": self._tool_kernel_catalog,
            "plan_freeze": self._tool_plan_freeze,
            "kernel_run": self._tool_kernel_run,
            "exploratory_run": self._tool_exploratory_run,
            "job_status": self._tool_job_status,
            "aim_propose": self._tool_aim_propose,
            "aim_transition": self._tool_aim_transition,
            "query_table": self._tool_query_table,
            "plot_render": self._tool_plot_render,
            "critic_review": self._tool_critic_review,
            "literature_search": self._tool_literature_search,
        }
        handler = dispatch.get(name)
        if handler is None:
            return list(
                self._error_response(
                    session_id=session_id,
                    tool_name=name,
                    code="UNKNOWN_TOOL",
                    exc=KeyError(f"Unknown MCP tool: {name}"),
                    field="name",
                )
            )
        try:
            return handler(arguments)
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
        receipt = self._emit_receipt(session_id, kind, {"keys": sorted(data.keys())})
        payload = {
            "ok": True,
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
            **data,
        }
        return [mcp_types.TextContent(type="text", text=canonical_json_str(payload))]

    def _tool_workspace_status(
        self, _args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        ok_chain, n_events, head_sha = self.ledger.verify_chain()
        ok_dag, n_nodes = self.dag.verify_root()
        engines = [p.model_dump(mode="json") for p in probe_engines()]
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
        if resolved.name.lower().endswith((".csv", ".tsv", ".parquet")):
            self._table_paths[aid] = resolved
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
        for col in ([str(unit_col)] if unit_col else []) + [
            "biological_unit_id",
            "donor_id",
            "donor",
            "subject_id",
            "patient_id",
            "sample_id",
        ]:
            if col in meta_df.columns:
                for val in meta_df[col].astype(str).tolist()[:500]:
                    if val and val not in self._private_identifiers:
                        self._private_identifiers.append(val)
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
                    "payload": res.payload,
                    "error": res.error,
                }
            )
        elif job.error:
            body["diagnostics"] = [
                build_diagnostic(
                    error_code="JOB_FAILED",
                    message=job.error,
                    workspace=self.workspace,
                    private_identifiers=self._private_identifiers,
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
        )
        job = self.supervisor.submit(req, wait_sec=float(args.get("wait_sec", 30.0)))
        res = job.result
        receipt = (
            res.execution_receipt_sha256
            if res is not None
            else self._emit_receipt(sid, "exploratory_queued", {"job_id": job.job_id})
        )
        body = {
            "ok": job.status == "completed",
            "job_id": job.job_id,
            "status": job.status,
            "tasks": job.tasks,
            "clinical_release_allowed": False,
            "execution_receipt_sha256": receipt,
            "run_id": res.run_id if res else None,
            "payload": res.payload if res else {},
            "error": job.error,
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

    def _tool_aim_transition(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        aim_id = str(args["aim_id"])
        target = args["target_state"]
        plan_id = args.get("plan_id")

        if args.get("approval") and args.get("signer") and plan_id:
            signer = TrustedSigner.model_validate(args["signer"])
            with self.ledger.transaction() as conn:
                prow = conn.execute(
                    "SELECT plan_sha256 FROM plans WHERE plan_id = ?", (str(plan_id),)
                ).fetchone()
                if prow is None:
                    raise ValueError(f"Unknown plan_id: {plan_id}")
                rec = verify_approval(
                    plan_sha256=str(prow["plan_sha256"]),
                    plan_id=str(plan_id),
                    session_id=sid,
                    approval=args["approval"],
                    signers={signer.key_id: signer},
                )
                seq, _ = self.ledger.append_event(
                    conn,
                    session_id=sid,
                    kind="approval_verified",
                    payload={"plan_id": str(plan_id), "role": rec["role"]},
                )
                conn.execute(
                    "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                    "signer_id, public_key_sha256, signature, payload_json, "
                    "verified_at, event_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"app-{uuid.uuid4().hex[:12]}",
                        str(plan_id),
                        str(prow["plan_sha256"]),
                        rec["role"],
                        rec["key_id"],
                        rec["signer_id"],
                        rec["public_key_sha256"],
                        rec["signature"],
                        rec["payload_json"],
                        utc_now_iso(),
                        seq,
                    ),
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

    def _tool_plot_render(
        self, args: dict[str, Any]
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        sid = str(args["session_id"])
        table_path = self._resolve_table(str(args["table_id"]))
        df = pd.read_parquet(table_path)
        chart_type: Any = args["chart_type"]
        x_field = str(args.get("x_field") or "effect")
        y_field = str(args.get("y_field") or "q_value")
        group_field = args.get("group_field")
        kde_profiles = (
            compute_kde_violin_profiles(df, group_col=str(group_field), value_col=x_field)
            if chart_type == "violin_kde" and group_field
            else ()
        )
        spec = PlotSpecV2(
            plot_id=f"plt-{uuid.uuid4().hex[:10]}",
            chart_type=chart_type,
            title=str(args["title"]),
            data_artifact_sha256=sha256_file(table_path),
            x_field=x_field,
            y_field=y_field,
            group_field=str(group_field) if group_field else None,
            feature_field="feature_id" if "feature_id" in df.columns else None,
            epistemic_header=EpistemicPlotHeader(
                evidence_level=args.get("evidence_level", "L2"),
                epistemic_status=args.get("epistemic_status", "confirmatory"),
                biological_unit_count=int(args.get("biological_unit_count", 6)),
                observation_count=int(len(df)),
                tested_universe_size=int(len(df)),
            ),
            kde_profiles=kde_profiles,
        )
        with tempfile.TemporaryDirectory(prefix="dh_plt_") as tmpdir:
            png_path = Path(tmpdir) / "figure.png"
            exp = export_publication_figure(spec, output_path=png_path, fmt="png", data=df, dpi=150)
            b64_png = base64.b64encode(png_path.read_bytes()).decode("ascii")

        receipt = self._emit_receipt(
            sid, "plot_render", {"plot_id": spec.plot_id, "figure_sha256": exp["figure_sha256"]}
        )
        meta = {
            "ok": True,
            "plot_id": spec.plot_id,
            "chart_type": chart_type,
            "figure_sha256": exp["figure_sha256"],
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
        sid = str(args["session_id"])
        aim_id = str(args["aim_id"])
        claim_type: Any = args["claim_type"]
        req_tier: Any = args["requested_tier"]
        cal_status = str(args.get("calibration_status", "calibrated_L2"))

        holds = validate_claim_scope(
            claim_type=claim_type,
            design_kind=str(args.get("design_kind", "observational")),
            calibration_status=cal_status,
            requested_tier=req_tier,
        )
        probes: dict[str, Any] = {}
        primary_rows: list[dict[str, Any]] = []
        if args.get("table_id"):
            df = pd.read_parquet(self._resolve_table(str(args["table_id"])))
            est_df = df.dropna(subset=["effect", "q_value"]) if "effect" in df.columns else df
            primary_rows = est_df.to_dict(orient="records")
            if args.get("lodo_fits"):
                lodo = run_lodo_probe(primary_rows, dict(args["lodo_fits"]))
                probes["FP-LODO"] = lodo
                holds.extend(lodo.get("holds", []))
            if args.get("empty_droplet_counts"):
                amb = run_ambient_probe(primary_rows, dict(args["empty_droplet_counts"]))
                probes["FP-AMBIENT"] = amb
                holds.extend(amb.get("holds", []))
            if "p_value" in df.columns:
                p_valid = [float(x) for x in df["p_value"].dropna().tolist()]
                if p_valid:
                    probes["FP-NULL"] = run_null_probe(p_valid)
            _ = run_depth_probe

        corrob: dict[str, Any] | None = None
        if req_tier == "L3":
            if not args.get("external_table_id") or not primary_rows:
                holds.append("L3_requires_external_cohort_table")
            else:
                ext_df = pd.read_parquet(self._resolve_table(str(args["external_table_id"])))
                ext_rows = ext_df.dropna(subset=["effect", "q_value"]).to_dict(orient="records")
                corrob = corroborate_external_cohort(
                    primary_rows=primary_rows,
                    external_rows=ext_rows,
                    claim_type=claim_type,
                )
                if not corrob["corroborated"]:
                    holds.append(f"L3_corroboration_failed:{corrob.get('reason', 'discordant')}")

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
                    args.get("run_id"),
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
        res = search_public_literature(
            query=str(args["query"]),
            workspace_mode=self.policy.workspace_mode,
            provider=str(args.get("provider", "europepmc")),
            max_results=int(args.get("max_results", 5)),
        )
        return list(self._ok("_workspace", "literature_search", res))


def build_mcp_server(workspace: Path) -> tuple[Server, DevHarnessMcpController]:
    """Construct the STDIO MCP Server bound to a single DevHarnessMcpController."""
    controller = DevHarnessMcpController(workspace)
    server = Server("devharness")

    @server.list_tools()
    async def handle_list_tools() -> list[mcp_types.Tool]:
        return controller.list_tools()

    @server.call_tool()
    async def handle_call_tool(
        name: str, arguments: dict[str, Any] | None
    ) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
        return controller.call_tool(name, dict(arguments or {}))

    return server, controller


async def _run_stdio_async(workspace: Path) -> None:
    server, controller = build_mcp_server(workspace)
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        controller.supervisor.shutdown(wait=True)


def serve_stdio(workspace: Path) -> None:
    """Run the DevHarness STDIO MCP server synchronously."""
    _ = canonical_json_bytes([t.model_dump(mode="json") for t in TOOLS], max_bytes=25_600)
    asyncio.run(_run_stdio_async(workspace))
