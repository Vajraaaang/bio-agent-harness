"""Join daemon and adaptive evidence at the authority transaction's exact revision."""

from __future__ import annotations

import json
import math
import tempfile
import time
from pathlib import Path

from devbench.analysis import thesis_package_v2 as v2
from devbench.analysis.scientific_review_holds import ReviewHoldLifecycle
from devbench.analysis.thesis_synthesis import (
    FollowUp,
    _aims_in_snapshot,
    _v2_snapshot,
    verify_thesis_package,
)
from devbench.analysis.thesis_synthesis_evidence import FigureRef, read_figure_pair
from devbench.core._files import read_bounded_file
from devbench.engine.dispatch_deadline import deadline as _dispatch_deadline
from devbench.engine.epistemic_graph import transition_aim
from devbench.engine.permissions import require_protected_storage
from devbench.engine.scientific_authority import verify_frozen_plan
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import canonical, digest
from devbench.platform.thesis_aims import ThesisAimLifecycle

from .receipts import verified_receipt

_CLOSED_DISPOSITIONS = frozenset(
    {
        "supported_confirmatory",
        "negative_finding",
        "provisional_exploratory",
        "scientific_refusal",
        "awaiting_information",
    }
)
_ACTIVE_RUN_STATES = (
    "queued",
    "starting",
    "running",
    "finishing",
    "cancelling",
    "awaiting_approval",
)


def _packaging_deadline() -> float:
    active = _dispatch_deadline.get()
    return active if math.isfinite(active) else time.monotonic() + 55.0


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()


def _plans(db, sid):
    plans = {}
    if _has_table(db, "mcp_frozen_plans"):
        for key, sha, raw in db.execute(
            "SELECT plan_id,plan_sha256,plan_json FROM mcp_frozen_plans "
            "WHERE session_id=? ORDER BY plan_id",
            (sid,),
        ):
            plan = json.loads(raw)
            verify_frozen_plan(plan, sid, key, sha)
            plans[key] = plan
    return plans


def _inputs(ctx, db, sid, *, until=None):
    from .intake import verify_artifact_identity

    until = _packaging_deadline() if until is None else until
    inventory, tables, pointers, binaries, external = [], [], [], {}, {}
    for aid, sealed in db.execute(
        "SELECT artifact_id,json_extract(detail_json,'$.sealed_representation') "
        "FROM mcp_artifacts "
        "WHERE session_id=? ORDER BY artifact_id",
        (sid,),
    ):
        if sealed:
            inventory.append(
                {
                    "artifact_id": aid,
                    "status": "sealed_joint_member",
                    "permitted_uses": [],
                }
            )
            continue
        entry = ctx.artifact(sid, aid, db=db, allow_stale=True)
        ref = entry["ref"]
        verify_artifact_identity(ctx, entry, until=until)
        path = Path(entry["path"])
        sha = entry["detail"].get("source_sha256") or ref["sha256"]
        size = path.stat().st_size if path.is_file() else ref["size_bytes"]
        record = {
            "artifact": ref,
            "artifact_id": aid,
            "description": (
                f"{ref['kind']} {aid} in {ref['format']} format, "
                f"{size} bytes ({entry['status']})."
            ),
            "status": entry["status"],
            "provenance": entry["detail"],
            "source_sha256": sha,
            "run_id": entry.get("producer_step_id"),
        }
        inventory.append(record)
        name = None
        if (
            ref["format"] == "parquet"
            and ref["kind"] == "table"
            and entry.get("producer_step_id")
        ):
            area = "cross_aim_bh" if entry["detail"].get("joint_release") else "tables"
            name = f"results/{area}/{sha}.parquet"
            tables.append(
                {"path": name, "sha256": sha, "run_id": entry["producer_step_id"]}
            )
        if size > v2.MAX_ARTIFACT_BYTES:
            pointers.append(
                {
                    "version_id": aid,
                    "sha256": sha,
                    "byte_size": size,
                    "representation_class": ref["representation_class"],
                    "hydration_protocol": "local_directory_keyed_by_sha256",
                    **(
                        {"directory_digest_format": "devbench.input-tree/1"}
                        if path.is_dir()
                        else {}
                    ),
                    **({"package_path": name} if name else {}),
                }
            )
            external[sha] = path
        elif name:
            binaries[name] = path
    return inventory, tables, pointers, binaries, external


def _read_package_figure(pair):
    if not pair or pair.get("expected_numeric_sha256") != pair["numeric"].sha256:
        raise ValueError("Unverified numeric sidecar")
    ref = FigureRef.model_validate(pair["reference"])
    image, data, state = read_figure_pair(
        ref, **{k: pair[k] for k in ("figure", "numeric", "report", "opener")}
    )
    return ref, image, data, state


def _figures(ctx, db, receipts, binaries):
    from .review_evidence import figures

    verified, missing = [], []
    for receipt in receipts:
        if not receipt["figure_artifacts"]:
            continue
        try:
            pairs = figures(ctx, db, receipt)
        except (ValueError, OperationBlocked):
            pairs = [{} for _ in receipt["figure_artifacts"]]
        for pair in pairs:
            try:
                ref, image, data, state = _read_package_figure(pair)
            except (ValueError, OSError):
                missing.append(
                    {
                        "run_id": receipt["run_id"],
                        "reason": "unverified_rendering_or_sidecar",
                    }
                )
                continue
            stem = f"figures/figure-{len(verified) + 1:02d}"
            image_path, side_path = stem + ref.figure_suffix, stem + ref.numeric_suffix
            binaries.update({image_path: image, side_path: data})
            verified.append(
                {
                    "image": image_path,
                    "numeric_sidecar": side_path,
                    "plot_state": state,
                    "run_id": receipt["run_id"],
                    "image_sha256": pair["figure"].sha256,
                    "data_sha256": pair["numeric"].sha256,
                }
            )
    return verified, missing


def _negative(aims, receipts, tables, binaries, external, releases):
    result = {}
    table_index = {(t["sha256"], t["run_id"]): t["path"] for t in tables}
    for aim in aims:
        if (
            aim.get("status") != "no_significant_finding"
            or aim.get("kind") != "confirmatory"
        ):
            continue
        values = []
        for citation in (aim.get("outcome") or {}).get("evidence", []):
            sha = citation["artifact_sha256"]
            receipt = next(
                (r for r in receipts if digest(r) == citation["receipt_sha256"]), None
            )
            name = table_index.get((sha, receipt["run_id"])) if receipt else None
            if pool := releases.get(citation["receipt_sha256"]):
                source = next(
                    (
                        s
                        for s in pool["sources"]
                        if s["aim_id"] == aim["aim_id"]
                        and s["step_id"] == citation["step_id"]
                    ),
                    None,
                )
                if source and pool["outputs"][aim["aim_id"]]["sha256"] == sha:
                    name = table_index.get((sha, source["attempt_id"]))
            if name:
                stats = v2._table(binaries.get(name) or external[sha])
                if stats:
                    values.append(
                        {
                            **citation,
                            "tested_hypotheses": stats[0],
                            "minimum_q": stats[1],
                        }
                    )
        if not values:
            raise OperationBlocked("thesis_negative_family_unverified")
        result[aim["aim_id"]] = values
    return result


def _chained_plans(plans, receipts):
    """The native statistics-only shortcut cannot rebuild a plan's other ports."""
    completed = [r for r in receipts if r["status"] == "completed"]
    producers = {
        ref["artifact_id"]: r["plan_id"]
        for r in completed
        for ref in r["outputs"].values()
    }
    chained = set()
    for receipt in completed:
        plan = plans[receipt["plan_id"]]
        for unit in (plan, *(plan.get("graph_steps") or ())):
            for ref in unit.get("input_bindings", {}).values():
                if parent := producers.get(ref["artifact_id"]):
                    chained.update((parent, receipt["plan_id"]))
    return chained


def _retained_recipes(ctx, plans, receipts, binaries):
    recipes, mounted = [], []
    chained = _chained_plans(plans, receipts)
    for plan in plans.values():
        plan_sha = digest(plan)
        binaries[f"replay_bundle/plans/{plan_sha}.json"] = canonical(plan)
        script_hashes = []
        for unit in (plan, *(plan.get("graph_steps") or [])):
            code = unit.get("exploratory_code")
            if code:
                import hashlib

                source = code["source_code"].encode()
                sha = hashlib.sha256(source).hexdigest()
                script_hashes.append(sha)
                binaries[f"replay_bundle/tier2_scripts/{sha}"] = source
        if script_hashes and plan["script_sha256"] != (
            script_hashes[0] if len(script_hashes) == 1 else digest(script_hashes)
        ):
            raise OperationBlocked("plan_identity_mismatch")
    for receipt in receipts:
        if receipt["status"] != "completed":
            continue
        rid = receipt["run_id"]
        raw = read_bounded_file(
            ctx.workspace / "runs" / rid / "control-plane" / "manifest.json", 1 << 20
        )
        path = f"replay_bundle/requests/{rid}.json"
        binaries[path] = raw
        recorded = json.loads(raw)
        native = recorded.get("mounted_replay", {})
        plan = plans[receipt["plan_id"]]
        if (
            set(native) == {"statistics"}
            and plan["plan_id"] not in chained
            and not plan.get("joint_family_id")
            and not plan.get("graph_steps")
            and not plan.get("sweep_spec")
        ):
            evidence = native["statistics"]
            req = evidence["request"]
            summary = evidence["summary"]
            raw_req = canonical(req)
            raw_summary = canonical(summary)
            plan_digest = receipt["plan_sha256"]
            if (
                digest(req) != evidence["request_sha256"]
                or summary["request_sha256"] != digest(req)
                or summary["genes_sha256"] != receipt["outputs"]["statistics"]["sha256"]
                or evidence["image_id"] != plan["runtime_pin"].get("oci_image_digest")
            ):
                raise OperationBlocked("plan_identity_mismatch")
            req_path = f"replay_bundle/requests/native-{rid}.json"
            summary_path = f"replay_bundle/requests/summary-{rid}.json"
            binaries[req_path] = raw_req
            binaries[summary_path] = raw_summary
            mounted.append(
                {
                    "step_id": "plugin-" + plan["plan_id"],
                    "branch_id": plan["branch_id"],
                    "request_path": req_path,
                    "request_sha256": digest(req),
                    "plan_path": f"replay_bundle/plans/{plan_digest}.json",
                    "parameters_sha256": plan_digest,
                    "inputs": evidence["inputs"],
                    "image_id": evidence["image_id"],
                    "platform": evidence["platform"],
                    "package_versions": evidence["package_versions"],
                    "source_summary_path": summary_path,
                    "source_summary_sha256": digest(summary),
                    "genes_sha256": summary["genes_sha256"],
                    "receipt_sha256": digest(receipt),
                    "alpha": plan["kernel"]["parameters"].get("fdr", 0.05),
                }
            )
            continue
        observed_arch = json.loads(raw).get("coordinator_architecture")
        if not observed_arch:
            continue
        recipes.append(
            {
                "step_id": "run-" + rid,
                "source_architecture": observed_arch,
                "run_id": rid,
                "session_id": receipt["session_id"],
                "plan_id": receipt["plan_id"],
                "plan_path": f"replay_bundle/plans/{receipt['plan_sha256']}.json",
                "parameters_sha256": receipt["plan_sha256"],
                "request_path": path,
                "request_sha256": receipt["replay_bundle_sha256"],
                "receipt_sha256": digest(receipt),
            }
        )
    return recipes, mounted


def _benchmark(ctx, db, sid, options, receipts, binaries, *, until=None):
    """Only registered benchmark schema and accepted JSON result bytes may be bound."""
    from devbench.core._hashing import decode_receipt_json

    from .intake import verify_artifact_file

    until = _packaging_deadline() if until is None else until
    ids = options.get("benchmark_binding") or {}
    if set(ids) != {"schema_artifact_id", "result_artifact_id"}:
        raise OperationBlocked("awaiting_information")
    schema, result = (
        ctx.artifact(sid, ids[key], db=db)
        for key in ("schema_artifact_id", "result_artifact_id")
    )
    accepted = [ref for receipt in receipts for ref in receipt["outputs"].values()]
    if (
        schema["ref"]["kind"] not in {"reference", "metadata"}
        or result["ref"] not in accepted
    ):
        raise OperationBlocked("input_scope_violation")
    for name, record in [(v2.SCHEMA_PATH, schema), (v2.ANSWER_PATH, result)]:
        if record["ref"]["format"] != "json":
            raise OperationBlocked("invalid_request")
        with verify_artifact_file(ctx, record, until=until) as stream:
            binaries[name] = stream.read(v2.MAX_ARTIFACT_BYTES + 1)
    v2.validate_answer(
        *(decode_receipt_json(binaries[p]) for p in (v2.SCHEMA_PATH, v2.ANSWER_PATH))
    )
    return {
        "status": "validated",
        "answer_schema_sha256": schema["ref"]["sha256"],
        "final_discovery_sha256": result["ref"]["sha256"],
    }


def _package_releases(db, life, binaries, tables, pointers, external):
    from devbench.core._files import hash_bounded_file
    from devbench.engine.tier_a_executor import TierAExecutor
    from devbench.platform.thesis_joint_bh import (
        ThesisJointBHRegistry,
        read_joint_event,
    )
    from devbench.platform.thesis_joint_bh_release import _decode_release

    releases = {}
    for (key,) in db.execute(
        """SELECT record_id FROM scientific_records WHERE lineage_id=?
               AND json_extract(payload,'$.event')='thesis_joint_bh_result'
               ORDER BY revision""",
        (life.lineage_id,),
    ):
        release = _decode_release(read_joint_event(db, life.lineage_id, key))
        try:
            ThesisJointBHRegistry(life).read(release.family_id, connection=db)
        except OperationBlocked:
            continue
        releases[release.receipt_sha256()] = release.model_dump(mode="json")
        binaries["results/cross_aim_bh/" + release.plan_sha256 + ".json"] = (
            v2.canonical_json(release.plan.model_dump(mode="json"))
        )
        for source in release.sources:
            out = release.outputs[source.aim_id]
            name = "results/cross_aim_bh/" + out.sha256 + ".parquet"
            if any(t["path"] == name for t in tables):
                continue
            executor = TierAExecutor(life.ledger, allow_data_execution=False)
            path = executor._outputs.root / out.sha256
            size = path.stat().st_size
            if hash_bounded_file(path, size) != out.sha256:
                raise OperationBlocked("plan_identity_mismatch")
            if size <= v2.MAX_ARTIFACT_BYTES:
                binaries[name] = path
            else:
                pointers.append(
                    {
                        "sha256": out.sha256,
                        "version_id": out.version_id,
                        "byte_size": size,
                        "representation_class": "derived_summary",
                        "package_path": name,
                        "hydration_protocol": "local_directory_keyed_by_sha256",
                    }
                )
                external[out.sha256] = path
            tables.append(
                {"path": name, "sha256": out.sha256, "run_id": source.attempt_id}
            )
    return releases


def _adaptive_replay(db, life, releases, binaries, mounted_image):
    from copy import copy
    from functools import partial

    from devbench.analysis.thesis_replay import replay_files
    from devbench.analysis.thesis_synthesis import ThesisSynthesisSpec
    from devbench.engine.tier_a_executor import TierAExecutor

    adaptive = {
        key: r
        for key, r in releases.items()
        if any(not s["step_id"].startswith("plugin-") for s in r["sources"])
    }
    if not adaptive:
        return {"steps": []}
    flow = life.workflow
    reader = copy(flow)
    reader._read_projection = partial(flow._read_projection, connection=db)
    spec = ThesisSynthesisSpec(
        question="Replay the frozen joint families.",
        outcome="partial",
        package_mode="general_research",
        expected_revision=flow.authority._revision(db, life.lineage_id),
    )
    executor = TierAExecutor(
        life.ledger, allow_data_execution=False, mounted_image_id=mounted_image
    )
    files, _ = replay_files(
        reader, spec, executor, joint_publications=adaptive, v2=True
    )
    index = json.loads(files.pop(v2.INDEX))
    files.pop(v2.PARAMETERS)
    for name, content in files.items():
        if name in binaries and content != binaries[name]:
            raise OperationBlocked("plan_identity_mismatch")
        binaries[name] = content
    return index


def _completable_aim_rows(ctx, db, sid, flow, state):
    """Return aim rows when every aim and review gate is closed for completion."""
    if not _has_table(db, "aim_epistemic_state"):
        return None
    rows = db.execute(
        "SELECT aim_id,aim_version,epistemic_state,claim_tier,disposition,"
        "ai_critic_verified,l3_corroboration_basis,invalidated_by_basis "
        "FROM aim_epistemic_state WHERE lineage_id=? ORDER BY aim_id",
        (sid,),
    ).fetchall()
    if not rows or any(
        row["invalidated_by_basis"] is not None
        or row["epistemic_state"] not in {"E6", "DONE", "E_ABSTAIN"}
        or row["disposition"] not in _CLOSED_DISPOSITIONS
        for row in rows
    ):
        return None
    review = ReviewHoldLifecycle(ctx.authority, sid).state(connection=db)
    if state.holds or any(
        hold.get("status") == "open" for hold in review["holds"].values()
    ):
        return None
    if (
        _has_table(db, "mcp_holds")
        and db.execute(
            "SELECT 1 FROM mcp_holds WHERE session_id=? "
            "AND status IN ('pending','flagged') LIMIT 1",
            (sid,),
        ).fetchone()
    ):
        return None
    placeholders = ",".join("?" for _ in _ACTIVE_RUN_STATES)
    if (
        _has_table(db, "scientific_daemon_runs")
        and db.execute(
            f"SELECT 1 FROM scientific_daemon_runs WHERE session_id=? "
            f"AND status IN ({placeholders}) LIMIT 1",
            (sid, *_ACTIVE_RUN_STATES),
        ).fetchone()
    ):
        return None
    if flow._pending(db, state):
        return None
    return rows


def _resolve_outcome(ctx, db, sid, flow, state, spec, records):
    if "outcome" in spec:
        return spec["outcome"]
    if _completable_aim_rows(ctx, db, sid, flow, state) is None:
        return "partial"
    try:
        v2._closed({"outcome": "completed"}, records)
    except OperationBlocked:
        return "partial"
    return "completed"


def _complete_sealed_aims(ctx, db, sid, flow, state, root, manifest):
    """Transition closed E6 aims to DONE once a completed package is sealed."""
    if manifest.get("outcome") != "completed":
        return False
    rows = _completable_aim_rows(ctx, db, sid, flow, state)
    if rows is None:
        return False
    e6_rows = [row for row in rows if row["epistemic_state"] == "E6"]
    for row in e6_rows:
        transition_aim(
            db,
            sid,
            row["aim_id"],
            row["aim_version"],
            "DONE",
            {
                "all_dispositioned": True,
                "reviews_current": True,
                "no_pending_decisions": True,
                "package_sealed": True,
                "package_root_sha256": root,
                "claim_tier": row["claim_tier"],
                "disposition": row["disposition"],
                "ai_critic_verified": bool(row["ai_critic_verified"]),
                "l3_corroboration_basis": row["l3_corroboration_basis"],
                "clinical_release_allowed": False,
            },
        )
    if e6_rows or any(row["epistemic_state"] == "DONE" for row in rows):
        db.execute(
            "UPDATE mcp_sessions SET epistemic_state='DONE' WHERE session_id=?",
            (sid,),
        )
    aims_revision = db.execute(
        "SELECT coalesce(max(updated_revision),0) FROM aim_epistemic_state "
        "WHERE lineage_id=?",
        (sid,),
    ).fetchone()[0]
    ctx.authority._event(
        db,
        sid,
        "research_package_sealed",
        {
            "package_root_sha256": root,
            "aims_revision": aims_revision,
            "clinical_release_allowed": False,
            "outcome": "completed",
        },
    )
    return bool(e6_rows or any(row["epistemic_state"] == "DONE" for row in rows))


def build(ctx, args, db):
    sid = args["session_id"]
    spec = args.get("spec", {})
    if set(spec) - {
        "question",
        "title",
        "outcome",
        "package_mode",
        "benchmark_binding",
        "follow_up",
        "report_sections",
    }:
        raise OperationBlocked("invalid_request")
    life = ThesisAimLifecycle(ctx.authority.ledger, sid)
    flow = life.workflow
    state, head = flow._projection(db)
    aims = _aims_in_snapshot(life, flow, db)
    joined = _v2_snapshot(db, flow, state, aims)
    history = aims.pop("revision_history", [])
    plans = _plans(db, sid)
    receipts = [
        verified_receipt(ctx, sid, r[0], db, allow_stale=True)
        for r in db.execute(
            "SELECT run_id FROM scientific_daemon_runs WHERE session_id=? AND "
            "status IN ('completed','failed','cancelled') ORDER BY started_at,rowid",
            (sid,),
        )
    ]
    if not receipts:
        raise OperationBlocked("awaiting_information")
    until = _packaging_deadline()
    inventory, tables, pointers, binaries, external = _inputs(ctx, db, sid, until=until)
    recipes, mounted = _retained_recipes(ctx, plans, receipts, binaries)
    figures, missing = _figures(ctx, db, receipts, binaries)
    dag = flow.projection_snapshot(connection=db)
    releases = _package_releases(db, life, binaries, tables, pointers, external)
    completed_receipts = [r for r in receipts if r.get("status") == "completed"]
    completed_plan_ids = {r["plan_id"] for r in completed_receipts}
    methods = [
        {
            "plan_id": key,
            "plan_sha256": digest(p),
            "operation_id": (p.get("kernel") or {}).get(
                "kernel_id", "exploratory_code"
            ),
            "version": (p.get("kernel") or {}).get("version") or p.get("script_sha256"),
            "runtime_pin": p.get("runtime_pin"),
            "rationale": (
                (p.get("rationale") or p.get("objective") or "")
                if key in completed_plan_ids
                else ""
            ),
        }
        for key, p in plans.items()
    ]
    holds = joined["holds"]
    reviews = joined["reviews"]
    adaptive_index = _adaptive_replay(
        db, life, releases, binaries, ctx.plugin.mounted_image_id
    )
    aim_uncertainties = [
        a["outcome"]["uncertainty"]
        for a in aims["research_aims"]
        if isinstance(a.get("outcome"), dict)
        and not a.get("invalidated_by_basis")
        and isinstance(a["outcome"].get("uncertainty"), str)
        and a["outcome"]["uncertainty"].strip()
    ]
    scientific_limitations = list(
        dict.fromkeys(
            [
                x
                for r in completed_receipts
                for x in r["limitations"]
                if isinstance(x, str)
                and x.strip()
                and not any(
                    tok in x.casefold()
                    for tok in (
                        "no accepted scientific output",
                        "failure_diagnostics",
                        "inspect failure_diagnostics",
                        "python script exited with code",
                        "exited with non-zero",
                    )
                )
            ]
            + aim_uncertainties
        )
    )
    records = {
        v2.INDEX: {
            **adaptive_index,
            "format": v2.REPLAY_FORMAT,
            "steps": [*adaptive_index["steps"], *mounted],
            "mcp_steps": recipes,
            "source_protocol": "local_directory_keyed_by_sha256",
        },
        v2.PARAMETERS: spec,
        v2.HISTORY: history,
        v2.PATHS["aim_lifecycle_path"]: aims,
        v2.PATHS["execution_dag_path"]: {
            **dag,
            "receipts": receipts,
            "edges": joined["edges"],
            "branches": joined["branches"],
        },
        v2.PATHS["data_inventory_path"]: {
            "observed": inventory,
            "registered_inputs": joined["registered"],
        },
        v2.PATHS["representation_lineage_path"]: {
            "artifacts": joined["lineage"],
            "edges": joined["edges"],
            "external_large_artifacts": pointers,
        },
        v2.REFERENCES: {
            "references": [
                r for r in inventory if r.get("artifact", {}).get("kind") == "reference"
            ]
        },
        v2.PATHS["forensics_report_path"]: {
            "reports": [
                r["provenance"]["donor_forensics"]
                for r in inventory
                if r.get("provenance", {}).get("donor_forensics")
            ]
        },
        v2.PATHS["falsification_probes_path"]: {"probes": joined["probes"]},
        v2.PATHS["benchmark_comparisons_path"]: {"comparisons": joined["benchmarks"]},
        v2.PATHS["critic_reviews_path"]: {
            "reviews": reviews,
            "holds": holds,
            "history": joined["review_history"],
        },
        v2.PATHS["literature_comparison_path"]: joined["literature_audit"],
        v2.FINDINGS: {
            "tables": tables,
            "methods": methods,
            "findings": [
                {
                    "statement": a["outcome"]["rationale"],
                    "aim_id": a["aim_id"],
                    "claim_tier": a.get("claim_tier", "none"),
                }
                for a in aims["research_aims"]
                if a.get("outcome") and not a.get("invalidated_by_basis")
            ],
            "limitations": scientific_limitations,
        },
    }
    manifest = {
        "lineage_id": sid,
        "cross_aim_bh": releases,
        "ledger_revision": args["expected_revision"],
        "adaptive_root_sha256": head.records_sha256,
        "privacy_floor": joined["privacy_floor"],
        "question": spec.get("question")
        or spec.get("title")
        or next(
            (a["question"] for a in aims["research_aims"]),
            "What did the retained investigation establish?",
        ),
        "outcome": _resolve_outcome(ctx, db, sid, flow, state, spec, records),
        "external_large_artifacts": pointers,
        "negative_aim_families": _negative(
            aims["research_aims"], receipts, tables, binaries, external, releases
        ),
        "figures": figures,
        "unavailable_figures": missing,
        "runtime": {
            "container_image_digests": sorted(
                {
                    p["runtime_pin"]["oci_image_digest"]
                    for p in plans.values()
                    if p.get("runtime_pin", {}).get("oci_image_digest")
                }
            )
        },
        "requirement_sources": {
            "aims": {
                a["aim_id"]: a["requirement_sources"] for a in aims["research_aims"]
            }
        },
        "follow_up": [
            FollowUp.model_validate(f).model_dump() for f in spec.get("follow_up", [])
        ],
    }
    mode = spec.get("package_mode", "general_research")
    if mode == "benchmark_schema_bound":
        manifest["answer_binding"] = _benchmark(
            ctx, db, sid, spec, receipts, binaries, until=until
        )
    elif mode != "general_research" or "benchmark_binding" in spec:
        raise OperationBlocked("invalid_request")
    parent = ctx.workspace / "research-packages" / sid
    require_protected_storage(parent)
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def fence():
        if ctx.session(sid, db)["revision"] != args["expected_revision"]:
            raise OperationBlocked("stale_revision_conflict")

    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp) / "package"
        seal = v2.write_snapshot_package(
            stage,
            manifest=manifest,
            records=records,
            artifacts=binaries,
            external_sources=external,
            revision_fence=fence,
        )
        root = seal["root_sha256"]
        final = parent / root
        if not final.exists():
            stage.rename(final)
        verify_thesis_package(final, root)
    v2.index_seal(db, sid, args["expected_revision"], root, joined["literature_audit"])
    _complete_sealed_aims(ctx, db, sid, flow, state, root, manifest)
    return {"package_root_sha256": root, "status": "built"}
