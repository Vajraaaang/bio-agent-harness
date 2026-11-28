"""Coordinator-owned DE evidence for the historical standalone enrichment tools."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import RLock

from devbench.core._hashing import contract_json_bytes
from devbench.core.rna_pathway_analysis import TestedGeneUniverse
from devharness_core.provenance import hash_artifact
from rna_kernels.network import unbound_enrichment_scope, verified_enrichment_scope

_ENRICHMENT = {"regulon_enrichment", "motif_enrichment"}


def _digest(value):
    return sha256(contract_json_bytes(value)).hexdigest()


def _source_hashes(args):
    return tuple(
        hash_artifact(Path(args[k]), max_bytes=1 << 40, max_entries=200000)["sha256"]
        for k in ("counts_path", "metadata_path")
    )


@dataclass(frozen=True)
class CanonicalDE:
    """A host-selected daemon source. Participant JSON cannot specify this binding."""

    workspace: Path
    session_id: str
    run_id: str

    def resolve(self, q_max, source_hashes):
        from types import SimpleNamespace

        from devbench.mcp.context import ControlPlane
        from devbench.mcp.receipts import verified_receipt
        from devbench.mcp.registry_execution import _canonical_universe
        from devbench.platform.plugin_jobs import JobStore
        from devharness_server._runtime_scope import require_coordinator_runtime

        require_coordinator_runtime()
        if not (self.workspace / "plugin-jobs.sqlite3").is_file():
            raise PermissionError(
                "The supplied workspace has no retained daemon ledger"
            )
        ctx = ControlPlane(
            SimpleNamespace(jobs=JobStore(self.workspace), input_root=self.workspace)
        )
        sid, rid = self.session_id, self.run_id
        receipt = ctx.authority.daemon_read(
            lambda db: verified_receipt(ctx, sid, rid, db)
        )
        stats = receipt["outputs"].get("statistics")
        if not stats:
            raise PermissionError("Selected DE run has no verified statistics")
        binding = ctx.artifact(sid, stats["artifact_id"], stats["sha256"])
        plan = ctx.jobs.plan(sid, receipt["plan_id"])
        if source_hashes:
            for key, wanted in zip(
                ("expression", "metadata"), source_hashes, strict=True
            ):
                ref = plan["input_bindings"][key]
                src = ctx.artifact(sid, ref["artifact_id"], ref["sha256"])
                if wanted not in {ref["sha256"], src["detail"].get("source_sha256")}:
                    raise PermissionError("Staged assay and retained DE inputs differ")
        return _canonical_universe(
            ctx, sid, binding, {"tested_step_id": rid, "foreground_q_max": q_max}
        )


def _producer(function, name, args):
    from devharness_server.tools_bulk import bulk_condition_contrast

    if name == "bulk_condition_contrast" and function is bulk_condition_contrast:
        return "mean_contrast"
    if (
        name == "coordinator_observed_singlecell_analysis"
        and args.get("tool_name") == "cell_type_state_analysis"
    ):
        from devbench.study.biology_tools_singlecell import analyze_singlecell_tool

        if function is analyze_singlecell_tool:
            return "cell_state_effect"
    if (
        name == "coordinator_observed_bulk_analysis"
        and args.get("tool_name") == "mean_condition_analysis"
    ):
        from devbench.study.biology_tools_bulk import analyze_bulk_tool

        if function is analyze_bulk_tool:
            return "mean_contrast"
    return None


def _observed_family(result, target, args, component):
    targets = [t for t in result.get("target_results", []) if t["target_id"] == target]
    if len(targets) != 1:
        return None
    payload = targets[0].get("payload") or {}
    if (
        payload.get("kind") != "effects"
        or payload.get("analysis_performed") is not True
    ):
        return None
    rows = payload["gene_statistics"]
    if target == "cell_state_effect":
        components = {r["component_id"] for r in rows}
        if component is None and len(components) != 1:
            return None
        selected = component if component is not None else next(iter(components))
        rows = [r for r in rows if r["component_id"] == selected]
    genes = tuple(r["gene_id"] for r in rows)
    declared = args["public_task"].get("gene_ids")
    if (
        not genes
        or len(genes) != len(set(genes))
        or (declared and genes != tuple(declared))
    ):
        return None
    estimated = [r for r in rows if r["estimate_status"] == "estimated"]
    if not all(
        type(v) in (int, float) for r in estimated for v in (r["p_value"], r["q_value"])
    ) or not all(0 <= r["p_value"] <= r["q_value"] <= 1 for r in estimated):
        return None
    return rows if estimated else None


@dataclass(frozen=True)
class _ExecutedFamily:
    rows_json: bytes
    receipt: str
    source_hashes: tuple[str, ...]
    input_paths: tuple[str, str]

    def universe(self, q_max):
        rows = json.loads(self.rows_json)
        estimated = [r for r in rows if r["estimate_status"] == "estimated"]
        genes = tuple(r["gene_id"] for r in estimated)
        selected = tuple(r["gene_id"] for r in estimated if r["q_value"] <= q_max)
        return TestedGeneUniverse(
            genes=genes,
            selected=selected,
            result_receipt_sha256=self.receipt,
            gene_statistics_sha256=_digest(rows),
            filter_receipt_sha256=_digest(
                {
                    "receipt": self.receipt,
                    "q_max": q_max,
                    "genes": genes,
                    "selected": selected,
                }
            ),
        )


class DispatcherDE:
    """Retain the latest actual contrast in this dispatcher with frozen selection."""

    def __init__(self, source=None, *, q_max=0.05, component=None):
        if type(q_max) not in (int, float) or not 0 < q_max <= 1:
            raise ValueError("Foreground cutoff must be in (0, 1]")
        if source is not None and type(source) is not CanonicalDE:
            raise TypeError("A DE source must identify a retained daemon run")
        self.source = source
        self.q_max = q_max
        self.component = component
        self._fit = None
        self._lock = RLock()

    def _authorized_scope(self, observed):
        if self.source is not None:
            universe = self.source.resolve(self.q_max, observed)
            return verified_enrichment_scope(universe, lambda value: value == universe)
        if self._fit is None:
            return unbound_enrichment_scope()
        paths = dict(
            zip(("counts_path", "metadata_path"), self._fit.input_paths, strict=True)
        )
        if self._fit.source_hashes != _source_hashes(paths):
            raise PermissionError("Retained DE inputs changed since fitting")
        if observed and self._fit.source_hashes != observed:
            raise PermissionError("Enrichment requires the same observed DE inputs")
        universe = self._fit.universe(self.q_max)
        return verified_enrichment_scope(universe, lambda value: value == universe)

    def dispatch(self, function, name, args):
        if (
            name.startswith("coordinator_observed_")
            and args.get("allow_data_execution") is not True
        ):
            # Preserve each driver's denial before any input is read.
            return function(**args)
        target = _producer(function, name, args)
        staged = (
            name == "coordinator_observed_singlecell_analysis"
            and args.get("tool_name") in _ENRICHMENT
        )
        if target is None and name not in _ENRICHMENT and not staged:
            return function(**args)
        with self._lock:
            if target is None:
                with self._authorized_scope(_source_hashes(args) if staged else None):
                    return function(**args)
            self._fit = None
            source_hashes = _source_hashes(args)
            result = function(**args)
            component = self.component
            if component is None:
                selection = (
                    args["public_task"]
                    .get("context", {})
                    .get("enrichment_query_selection", {})
                )
                component = selection.get("component_id")
            rows = _observed_family(result, target, args, component)
            if rows and source_hashes == _source_hashes(args):
                receipt = _digest(
                    {
                        "tool": name,
                        "arguments": args,
                        "inputs": source_hashes,
                        "result": _digest(result),
                        "target": target,
                        "component": component,
                    }
                )
                self._fit = _ExecutedFamily(
                    json.dumps(rows, allow_nan=False).encode(),
                    receipt,
                    source_hashes,
                    (args["counts_path"], args["metadata_path"]),
                )
            return result
