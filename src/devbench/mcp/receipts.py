"""Hash-bound terminal evidence and read-only public receipt projection."""

from __future__ import annotations

import hashlib
import json
import platform
from pathlib import Path

from devbench.core._files import hash_bounded_file, read_bounded_file, read_bounded_json
from devbench.engine.scientific_authority import _row
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import canonical, digest

from .context import PRIVATE


def _record_id(rid, status):
    return "mcp-receipt-" + rid + "-" + status


def _base(row, lane):
    return {
        "session_id": row["session_id"],
        "run_id": row["run_id"],
        "plan_id": row["plan_id"],
        "plan_sha256": row["plan_sha256"],
        "status": row["status"],
        "execution_lane": lane,
        "claim_tier": "none",
        "clinical_release_allowed": False,
        "ai_critic_verified": False,
        "probability_bounds_status": "not_evaluated",
        "critic_audit": {
            "status": "not_run",
            "critic_origin": "deterministic_verifier",
            "findings": [],
        },
        "metrics": {},
        "summary_tables": [],
        "outputs": {},
        "figure_artifacts": [],
        "limitations": [],
        "studio_url": None,
    }


def _seal(authority, db, receipt):
    state = {
        "run_id": receipt["run_id"],
        "status": receipt["status"],
        "receipt_sha256": digest(receipt),
        "replay_bundle_sha256": receipt["replay_bundle_sha256"],
    }
    record = {
        "record_id": _record_id(receipt["run_id"], receipt["status"]),
        "kind": "execution_event",
        "event": "mcp_terminal_receipt",
        "state": state,
        "state_sha256": digest(state),
    }
    authority._append_execution_record(db, receipt["session_id"], record)


def _terminal_receipt(row, lane):
    from .failure_diagnostics import extract_diagnostics_from_stage
    from .schemas import MULTIMODAL_DEFERRALS

    receipt = _base(row, lane)
    receipt["limitations"] = ["The run produced no accepted scientific output."]
    if "error_text" in row.keys() and row["error_text"] in MULTIMODAL_DEFERRALS:
        receipt["deferred_reason"] = row["error_text"]
    stage_raw = row["stage_json"] if "stage_json" in row.keys() else None
    if isinstance(stage_raw, str) and stage_raw:
        try:
            stage = json.loads(stage_raw)
        except ValueError:
            stage = None
        diag = extract_diagnostics_from_stage(stage)
        if diag is not None:
            receipt["failure_diagnostics"] = diag
            summary = diag.get("summary")
            if isinstance(summary, str) and summary:
                receipt["limitations"].append(summary)
            remediation = diag.get("remediation")
            if (
                isinstance(remediation, str)
                and remediation
                and remediation != summary
            ):
                receipt["limitations"].append(remediation)
    receipt["replay_bundle_sha256"] = digest(
        {
            k: row[k]
            for k in (
                "session_id",
                "run_id",
                "plan_id",
                "plan_sha256",
                "status",
                "cleanup_state",
            )
        }
    )
    return receipt


def seal_terminal(authority, db, row):
    if row["status"] not in {"failed", "cancelled"}:
        return
    plan = db.execute(
        "SELECT execution_lane FROM mcp_frozen_plans WHERE session_id=? "
        "AND plan_id=? AND plan_sha256=?",
        (row["session_id"], row["plan_id"], row["plan_sha256"]),
    ).fetchone()
    if plan is None:
        raise OperationBlocked("plan_identity_mismatch")
    receipt = _terminal_receipt(row, plan[0])
    existing = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id=?",
        (row["session_id"], _record_id(row["run_id"], row["status"])),
    ).fetchone()
    if existing is None:
        _seal(authority, db, receipt)
    elif _row(existing)["record"]["state"]["receipt_sha256"] != digest(receipt):
        raise OperationBlocked("plan_identity_mismatch")


def _spatial_group_probabilities(raw):
    refits = raw.get("lodo_refits", [])
    if not isinstance(refits, list):
        return None
    rows = []
    for fit in (raw, *refits):
        if not isinstance(fit, dict):
            return None
        group = fit.get("group_fit", [])
        if not isinstance(group, list):
            return None
        for row in group:
            if not isinstance(row, dict) or not {"p", "q"} <= row.keys():
                return None
            rows.append({"p_value": row["p"], "q_value": row["q"]})
    return rows


def _json_probabilities(path):
    from devbench.core._hashing import decode_receipt_json

    raw = decode_receipt_json(read_bounded_file(path, 32 * 1024 * 1024))
    rows = raw.get("rows") if isinstance(raw, dict) else None
    if isinstance(raw, dict) and raw.get("schema") == "devbench.spatial-svg/1":
        rows = [
            row
            for section in raw["sections"]
            for name in ("sparkx_unadjusted", "sparkx_depth_conditioned", "nnsvg")
            for row in (section.get(name) or {}).values()
        ]
    elif (
        isinstance(raw, dict)
        and raw.get("schema") == "devbench.spatial-domains-deconv/1"
    ):
        rows = _spatial_group_probabilities(raw)
        if rows is None:
            return -1
    if (
        not isinstance(rows, list)
        or not rows
        or not isinstance(rows[0], dict)
        or not {"p_value", "q_value"} <= rows[0].keys()
    ):
        return 0
    count = 0
    for row in rows:
        p, q = row["p_value"], row["q_value"]
        if p is None and q is None:
            continue
        if (
            type(p) not in {int, float}
            or type(q) not in {int, float}
            or not 0 <= p <= q <= 1
        ):
            return -1
        count += 1
    return count


def _probability_bounds(files):
    """Verify the full numerical family of each declared Parquet result."""
    import numpy as np
    import pyarrow.parquet as pq

    observed = 0
    for ref, path, _ in files.values():
        if ref["kind"] == "table" and ref["format"] == "json":
            count = _json_probabilities(path)
            if count < 0:
                return "failed"
            observed += count
            continue
        if ref["kind"] != "table" or ref["format"] != "parquet":
            continue
        table = pq.ParquetFile(path)
        names = set(table.schema_arrow.names)
        p = next((key for key in ("p_value", "pvalue", "p") if key in names), None)
        q = next(
            (
                key
                for key in ("q_value", "padj", "adjusted_p_value", "q")
                if key in names
            ),
            None,
        )
        if p is None or q is None:
            continue
        for batch in table.iter_batches(batch_size=2048, columns=[p, q]):
            for raw, adjusted in zip(
                *(c.to_pylist() for c in batch.columns), strict=True
            ):
                if raw is None and adjusted is None:
                    continue
                if not (
                    type(raw) in {int, float}
                    and type(adjusted) in {int, float}
                    and np.isfinite(raw)
                    and np.isfinite(adjusted)
                    and 0 <= raw <= adjusted <= 1
                ):
                    return "failed"
                observed += 1
    return "verified" if observed else "not_evaluated"


def _upstream_holds(db, unit, custody):
    # Only the verified nf-core custody adapter can mark these read bindings.
    params = unit["kernel"]["parameters"]
    reads = {s[mate] for s in params["samples"] for mate in ("fastq_1", "fastq_2")}
    for port, sha in custody.get("upstream_conflicts", {}).items():
        if port not in reads:
            raise OperationBlocked("plan_identity_mismatch")
        ref = unit["input_bindings"][port]
        row = db.execute(
            "SELECT detail_json FROM mcp_artifacts WHERE session_id=? "
            "AND artifact_id=? AND sha256=?",
            (unit["session_id"], ref["artifact_id"], ref["sha256"]),
        ).fetchone()
        if row is None or json.loads(row[0]).get("source_sha256", ref["sha256"]) != sha:
            raise OperationBlocked("plan_identity_mismatch")
        db.executemany(
            "INSERT OR IGNORE INTO mcp_donor_conflicts VALUES (?)",
            [(ref["sha256"],), (sha,)],
        )


def _publish_forensic_holds(db, plan, files):
    # Bind forensic holds to the verified input digest in the frozen unit.
    # Arbitrary Tier 2 output declarations never grant forensic authority.
    from .execution import _units

    units = list(_units(plan))
    for key, unit in units:
        if (
            unit["plan_kind"] == "tier1_kernel"
            and unit["kernel"]["kernel_id"] == "nfcore_rnaseq"
        ):
            port = "custody" if len(units) == 1 else key + ".custody"
            _upstream_holds(db, unit, files[port][2])
        if (
            unit["plan_kind"] == "tier1_kernel"
            and unit["kernel"]["kernel_id"] == "donor_forensics"
        ):
            port = "result" if len(units) == 1 else key + ".result"
            observed = files[port][2].get("forensic_conflict_sha256")
            if observed is not None:
                if observed != unit["input_bindings"]["expression"]["sha256"]:
                    raise OperationBlocked("plan_identity_mismatch")
                db.execute(
                    "INSERT OR IGNORE INTO mcp_donor_conflicts VALUES (?)", (observed,)
                )
    if plan["epistemic_purpose"] == "confirmatory":
        from .context import roots_query

        if roots_query(
            db,
            None,
            plan["session_roots"],
            "SELECT 1 FROM ancestry JOIN mcp_donor_conflicts USING(sha256) LIMIT 1",
        ).fetchone():
            raise OperationBlocked("scientific_refusal")


def _qc_products(plan):
    from .execution import _units

    units = list(_units(plan))
    return {
        ("metrics" if len(units) == 1 else key + ".metrics"): {
            "qc_expression_sha256": unit["input_bindings"]["expression"]["sha256"],
        }
        for key, unit in units
        if unit["plan_kind"] == "tier1_kernel"
        and unit["kernel"]["kernel_id"] == "snrna_droplet_qc"
    }


def worker_execution_identity(workspace, db, row, plan):
    """Recover the actual supervised OCI attempt for one accepted kernel."""
    if (
        plan.get("graph_steps")
        or plan.get("sweep_spec")
        or plan.get("plan_kind") != "tier1_kernel"
    ):
        return {}
    retained = db.execute(
        "SELECT stage_json FROM scientific_daemon_runs WHERE session_id=? AND run_id=?",
        (row["session_id"], row["run_id"]),
    ).fetchone()
    stage = json.loads(retained[0]).get("mounted_container") if retained else None
    if not stage:
        return {}
    root = Path(stage["stage"]).parent
    if (
        not root.is_relative_to(workspace / "runs" / row["run_id"])
        or root.resolve(strict=True) != root
    ):
        raise OperationBlocked("plan_identity_mismatch")
    if not (root / "oci-create-intent.json").is_file():
        return {}
    intent, created, cleanup = [
        read_bounded_json(root / name, 65536)
        for name in ("oci-create-intent.json", "oci-created.json", "oci-cleanup.json")
    ]
    image = plan["runtime_pin"]["oci_image_digest"]
    if (
        intent["name"] != "devbench-rna-tier-a-" + stage["attempt_id"]
        or stage["image_id"] != image
        or any(
            r["image_id"] != image
            or r["request_sha256"] != stage["request_sha"]
            or r["name"] != intent["name"]
            for r in (intent, created, cleanup)
        )
        or created["container_id"] != cleanup["container_id"]
        or cleanup["cleanup_confirmed"] is not True
    ):
        raise OperationBlocked("plan_identity_mismatch")
    executor = plan["runtime_pin"].get("script_sha256")
    if intent.get("worker_module"):
        executor = digest(
            {"module": intent["worker_module"], "oci_image_digest": image}
        )
    if not executor:
        from .registry import catalog

        # Historical workspace promotions predate executable identity in the pin.
        if plan["kernel"]["kernel_id"] not in catalog():
            return {}
        raise OperationBlocked("plan_identity_mismatch")
    return {
        "worker_execution": {
            "attempt_id": stage["attempt_id"],
            "producer_step_id": row["run_id"],
            "accepted_record_id": _record_id(row["run_id"], "completed"),
            "oci_image_digest": image,
            "executor_contract_sha256": executor,
            "request_sha256": stage["request_sha"],
            "container_id": created["container_id"],
        }
    }


def publish(ctx, db, row, files, result, directory):
    from .context import store_artifact

    plan = row["plan"]
    from .approval import _current_basis

    _current_basis(db, plan)
    sid = row["session_id"]
    receipt = _base(row, plan["execution_lane"])
    receipt.update(worker_execution_identity(ctx.workspace, db, row, plan))
    receipt.update(
        claim_tier="L1_execution_verified",
        metrics=result["metrics"],
        summary_tables=result["tables"],
        limitations=result["limitations"],
    )
    files = {
        port: (
            {
                **ref,
                "artifact_id": "out-" + digest([row["run_id"], port, ref["sha256"]]),
            },
            path,
            spec,
        )
        for port, (ref, path, spec) in files.items()
    }
    bounds = _probability_bounds(files)
    receipt["probability_bounds_status"] = bounds
    if bounds != "not_evaluated":
        receipt["critic_audit"] = {
            "status": "passed" if bounds == "verified" else "flagged",
            "critic_origin": "deterministic_verifier",
            "findings": ["Checked the retained probability and adjustment columns."],
        }
    classification = (
        "private"
        if ctx.protected(sid, plan["session_roots"], db)
        else plan["data_classification"]
    )
    from .registry_m4_spatial import publish_spatial_gate

    publish_spatial_gate(ctx, db, plan, receipt, files)
    _publish_forensic_holds(db, plan, files)
    exploratory_ceiling = any(
        spec.get("exploratory_ceiling") for _, _, spec in files.values()
    )
    from .context import roots_query

    inherited_ceiling = plan["epistemic_purpose"] == "exploratory" and bool(
        roots_query(
            db,
            None,
            plan["session_roots"],
            "SELECT 1 FROM ancestry JOIN mcp_velocity_outputs USING(sha256) LIMIT 1",
        ).fetchone()
    )
    from .context import m4_exploratory_ancestry

    m4_inherited = m4_exploratory_ancestry(db, plan["session_roots"])
    exploratory_only = (
        m4_inherited
        or plan["exploratory_only"]
        or exploratory_ceiling
        or inherited_ceiling
    )
    qc_products = _qc_products(plan)
    for port, (ref, path, spec) in files.items():
        if m4_inherited or spec.get("m4_exploratory_only"):
            hashes = {ref["sha256"], *spec.get("m4_exploratory_members", ())}
            db.executemany(
                "INSERT OR IGNORE INTO mcp_m4_exploratory_outputs VALUES (?)",
                [(sha,) for sha in hashes],
            )
        if spec.get("failed_ntc_calibration") is True:
            db.execute(
                "INSERT OR IGNORE INTO mcp_failed_ntc_outputs VALUES (?)",
                (ref["sha256"],),
            )
        if spec.get("velocity_derived") is True:
            db.execute(
                "INSERT OR IGNORE INTO mcp_velocity_outputs VALUES (?)",
                (ref["sha256"],),
            )
        if ref["representation_class"] in {
            "ambient_adjusted_counts",
            "integrated_latent_or_graph",
        }:
            db.execute(
                "INSERT OR IGNORE INTO mcp_noncount_roots VALUES (?)", (ref["sha256"],)
            )
        ctx._enroll_source(db, sid, ref, classification, parents=plan["session_roots"])
        store_artifact(
            db,
            sid,
            ref,
            path,
            classification,
            {
                "source_sha256": ref["sha256"],
                "parent_sha256s": plan["session_roots"],
                **qc_products.get(port, {}),
                **spec.get("upstream_lineage", {}),
                **(
                    {
                        "sealed_representation": "joint_bh_unadjusted_parquet",
                        "permitted_uses": [],
                    }
                    if plan.get("joint_family_id")
                    else {}
                ),
                "execution_lane": plan["execution_lane"],
                "exploratory_only": exploratory_only,
                "clinical_release_allowed": False,
                "contains_expression_matrix": ref["kind"] == "expression_matrix",
                **(
                    {"host_rendered": True}
                    if spec.get("_host_rendered") is True
                    else {}
                ),
            },
            row["run_id"],
        )
        receipt["outputs"][port] = ref
        if ref["kind"] == "figure":
            sidecar = files[spec["sidecar_port"]][0]
            if sidecar["kind"] != "plot_sidecar":
                raise OperationBlocked("scientific_refusal")
            receipt["figure_artifacts"].append(
                {
                    "artifact": ref,
                    "sidecar": sidecar,
                    "verification_state": "produced_unverified",
                }
            )
    manifest = {
        "plan_sha256": row["plan_sha256"],
        "session_id": sid,
        "run_id": row["run_id"],
        "input_bindings": plan["input_bindings"],
        "outputs": receipt["outputs"],
        "execution_lane": plan["execution_lane"],
        "oci_isolated": True,
        "coordinator_architecture": platform.machine(),
        "claim_tier": "L1_execution_verified",
        "exploratory_only": exploratory_only,
        "clinical_release_allowed": False,
    }
    mounted = {
        port: spec["mounted_replay"]
        for port, (_, _, spec) in files.items()
        if spec.get("mounted_replay")
    }
    if mounted:
        manifest["mounted_replay"] = mounted
    receipt["replay_bundle_sha256"] = digest(manifest)
    with (directory / "manifest.json").open("xb") as handle:
        handle.write(canonical(manifest))
    (directory / "manifest.json").chmod(0o400)
    from .epistemic_guards import record_postfit

    record_postfit(db, plan, receipt)
    _seal(ctx.authority, db, receipt)
    ctx.event(
        db,
        sid,
        "mcp_outputs_accepted",
        {
            "run_id": row["run_id"],
            "receipt_sha256": digest(receipt),
            "clinical_release_allowed": False,
        },
    )
    aim_state = db.execute(
        "SELECT epistemic_state FROM aim_epistemic_state "
        "WHERE lineage_id=? AND aim_id=?",
        (sid, plan.get("aim_id")),
    ).fetchone()
    db.execute(
        "UPDATE mcp_sessions SET epistemic_state=? WHERE session_id=?",
        (
            aim_state[0]
            if aim_state
            else "E5"
            if plan["epistemic_purpose"] == "confirmatory" and not exploratory_ceiling
            else "E2",
            sid,
        ),
    )
    return receipt


def _terminal_body(ctx, row, plan, record):
    if row["status"] == "completed":
        receipt = json.loads(row["receipt_json"])
        manifest = read_bounded_file(
            ctx.workspace / "runs" / row["run_id"] / "control-plane" / "manifest.json",
            2**20,
        )

        if hashlib.sha256(manifest).hexdigest() != record["replay_bundle_sha256"]:
            raise OperationBlocked("plan_identity_mismatch")
    else:
        receipt = _terminal_receipt(row, plan["execution_lane"])
    return receipt


def verified_receipt(ctx, sid, rid, db, *, local_offline=False, allow_stale=False):
    if ctx.protected(sid, db=db) and not (local_offline and ctx.offline_only):
        raise OperationBlocked(PRIVATE)
    row = db.execute(
        "SELECT * FROM scientific_daemon_runs WHERE run_id=? AND session_id=?",
        (rid, sid),
    ).fetchone()
    if row is None:
        raise OperationBlocked("input_scope_violation")
    status = row["status"]
    if status not in {"completed", "failed", "cancelled"}:
        raise OperationBlocked("awaiting_information")
    retained = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id=?",
        (sid, _record_id(rid, status)),
    ).fetchone()
    if retained is None:
        raise OperationBlocked("plan_identity_mismatch")
    record = _row(retained)["record"]["state"]
    plan = ctx.jobs.plan(sid, row["plan_id"])
    if digest(plan) != row["plan_sha256"]:
        raise OperationBlocked("plan_identity_mismatch")
    ctx.check_embargo(plan.get("session_roots", ()), db)
    receipt = _terminal_body(ctx, row, plan, record)
    if (
        digest(receipt) != record["receipt_sha256"]
        or receipt["clinical_release_allowed"] is not False
        or any(
            receipt[key] != row[key]
            for key in ("session_id", "run_id", "plan_id", "plan_sha256", "status")
        )
    ):
        raise OperationBlocked("plan_identity_mismatch")
    from .joint_multiplicity import receipt_access

    with receipt_access(sid, rid):
        for ref in receipt["outputs"].values():
            artifact = ctx.artifact(
                sid, ref["artifact_id"], ref["sha256"], db, allow_stale=allow_stale
            )
            ctx.check_source(db, sid, ref["sha256"])
            if (
                hash_bounded_file(Path(artifact["path"]), ref["size_bytes"])
                != ref["sha256"]
            ):
                raise OperationBlocked("plan_identity_mismatch")
    return receipt


def _encode_figure_preview(ctx, db, sid, figure_artifacts, *, max_bytes=20_000):
    import base64
    import io

    for pair in figure_artifacts:
        art = pair.get("artifact")
        if not isinstance(art, dict) or art.get("format") != "png":
            continue
        item = ctx.artifact(sid, art["artifact_id"], art["sha256"], db)
        raw = read_bounded_file(Path(item["path"]), 8 * 1024**2)
        if hashlib.sha256(raw).hexdigest() != art["sha256"]:
            raise OperationBlocked("plan_identity_mismatch")
        if len(raw) <= max_bytes and raw.startswith(b"\x89PNG\r\n\x1a\n"):
            png_bytes = raw
        else:
            from PIL import Image

            png_bytes = None
            with Image.open(io.BytesIO(raw), formats=("PNG",)) as img:
                base = img.convert("RGB")
                for box in (
                    (640, 480),
                    (480, 360),
                    (320, 240),
                    (240, 180),
                    (160, 120),
                    (120, 90),
                ):
                    resized = base.copy()
                    resized.thumbnail(box, Image.Resampling.LANCZOS)
                    for quantize in (False, True):
                        candidate = (
                            resized.quantize(colors=256) if quantize else resized
                        )
                        buf = io.BytesIO()
                        candidate.save(buf, format="PNG", optimize=True,
                                       compress_level=9)
                        encoded = buf.getvalue()
                        if len(encoded) <= max_bytes:
                            png_bytes = encoded
                            break
                    if png_bytes is not None:
                        break
            if png_bytes is None:
                continue
        return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    return None


def _preview_index(receipt, args):
    index, port = args.get("figure_index"), args.get("figure_port")
    if index is None and port is None:
        return None
    if args.get("include_figure_preview") is not True or (
        index is not None and port is not None
    ):
        raise OperationBlocked("invalid_request")
    pairs = receipt["figure_artifacts"]
    if port is not None:
        ref = receipt["outputs"].get(port)
        indices = [i for i, pair in enumerate(pairs) if pair["artifact"] == ref]
        if len(indices) != 1:
            raise OperationBlocked("invalid_request")
        index = indices[0]
    if type(index) is not int or not 0 <= index < len(pairs):
        raise OperationBlocked("invalid_request")
    if pairs[index]["artifact"]["format"] != "png":
        raise OperationBlocked("invalid_request")
    return index


def _receipt_bytes(doc):
    from .server import _packet

    packet = _packet(doc).model_dump_json(by_alias=True, exclude_none=True)
    return len(packet.encode())


def _with_figure_preview(ctx, db, doc, pairs, limit):
    # Base64 appears in the compatibility text, structured result and native image.
    budget = min(20_000, (limit - _receipt_bytes(doc) - 256) // 4)
    if budget < 512:
        return None
    preview = _encode_figure_preview(
        ctx, db, doc["session_id"], pairs, max_bytes=budget
    )
    if preview is None:
        return None
    result = {**doc, "figure_preview": preview}
    return result if _receipt_bytes(result) <= limit else None


def _compact_receipt(data, receipt_sha):
    def compact(ref):
        return {key: val for key, val in ref.items() if key != "schema_preview"}

    return {
        **data,
        "execution_receipt_sha256": receipt_sha,
        "metrics": {},
        "summary_tables": [],
        "projection_truncated": True,
        "limitations": [
            "Full previews are retained under the execution receipt digest."
        ],
        "outputs": {port: compact(ref) for port, ref in data["outputs"].items()},
        "figure_artifacts": [
            {
                **pair,
                "artifact": compact(pair["artifact"]),
                "sidecar": compact(pair["sidecar"]),
            }
            for pair in data["figure_artifacts"]
        ],
    }


def _one_pair_projection(data, index):
    # Long sweeps can exceed a packet on artifact identities alone. Preserve the
    # original count so a client can request each figure and its bound sidecar.
    pairs = data["figure_artifacts"]
    pair = pairs[index]
    ids = {pair["artifact"]["artifact_id"], pair["sidecar"]["artifact_id"]}
    return {
        **data,
        "figure_count": len(pairs),
        "output_count": len(data["outputs"]),
        "next_output_offset": 0,
        "outputs": {
            p: ref for p, ref in data["outputs"].items() if ref["artifact_id"] in ids
        },
        "figure_artifacts": [pair],
        "limitations": [
            "Request each zero-based figure_index with include_figure_preview "
            "for its bound image and sidecar. Page all output ports with output_offset."
        ],
    }


def _selected_figure_preview(ctx, db, data, args, receipt_sha, index, limit):
    pairs = data["figure_artifacts"]
    selected = pairs[index]
    # Ports distinguish outputs even when the rendered PNGs have equal digests.
    ports = [p for p, ref in data["outputs"].items() if ref == selected["artifact"]]
    if not ports:
        raise OperationBlocked("plan_identity_mismatch")
    if len(ports) > 1 and args.get("figure_port") is not None:
        raise OperationBlocked("invalid_request")
    data = {
        **data,
        "figure_preview_index": index,
        **({"figure_preview_port": ports[0]} if len(ports) == 1 else {}),
        "figure_count": len(pairs),
        "execution_receipt_sha256": receipt_sha,
    }
    # Give a requested image the available pixel budget before unrelated metadata.
    compact = _one_pair_projection(_compact_receipt(data, receipt_sha), index)
    preview = _with_figure_preview(ctx, db, compact, [selected], limit)
    if preview is None:
        raise OperationBlocked("resource_quota_exceeded")
    full = {**data, "figure_preview": preview["figure_preview"]}
    return full if _receipt_bytes(full) <= limit else preview



def _output_page(data, offset, page_size, limit):
    outputs = sorted(data["outputs"].items())
    if type(offset) is not int or not 0 <= offset <= len(outputs):
        raise OperationBlocked("invalid_request")
    if type(page_size) is not int or not 1 <= page_size <= 32:
        raise OperationBlocked("invalid_request")
    page = outputs[offset : offset + page_size]
    data = {
        **data,
        "figure_count": len(data["figure_artifacts"]),
        "figure_artifacts": [],
        "output_count": len(outputs),
        "limitations": ["Page output ports with next_output_offset."],
    }
    while True:
        end = offset + len(page)
        data["outputs"] = dict(page)
        data["next_output_offset"] = end if end < len(outputs) else None
        if _receipt_bytes(data) <= limit:
            return data
        if len(page) < 2:
            raise OperationBlocked("resource_quota_exceeded")
        page = page[:max(1, len(page) // 2)]


def _fit_receipt_payload(ctx, db, data, args, receipt_sha):
    from .schemas import PAYLOAD_BYTES

    limit = PAYLOAD_BYTES - 128
    index = _preview_index(data, args)
    if "output_offset" in args or "output_limit" in args:
        if args.get("include_figure_preview"):
            raise OperationBlocked("invalid_request")
        return _output_page(
            _compact_receipt(data, receipt_sha), args.get("output_offset", 0),
            args.get("output_limit", 16), limit,
        )
    if index is not None:
        return _selected_figure_preview(ctx, db, data, args, receipt_sha, index, limit)

    return _default_receipt_projection(
        ctx, db, data, args.get("include_figure_preview"), receipt_sha, limit
    )


def _default_receipt_projection(ctx, db, data, include_preview, receipt_sha, limit):
    pairs = data["figure_artifacts"]
    png_index = next(
        (i for i, pair in enumerate(pairs) if pair["artifact"]["format"] == "png"), None
    )
    want_png = include_preview and png_index is not None
    if _receipt_bytes(data) <= limit:
        if not want_png:
            return data
        preview = _with_figure_preview(ctx, db, data, pairs, limit)
        if preview is not None:
            return preview
    data = _compact_receipt(data, receipt_sha)
    if _receipt_bytes(data) > limit:
        if not pairs:
            if isinstance(data.get("failure_diagnostics"), dict):
                from .failure_diagnostics import fit_failure_diagnostics

                fit_failure_diagnostics(data, lambda: _receipt_bytes(data) <= limit)
            if _receipt_bytes(data) <= limit:
                return data
            return _output_page(data, 0, 16, limit)
        data = _one_pair_projection(data, png_index if want_png else 0)
    if want_png:
        preview = _with_figure_preview(ctx, db, data, pairs, limit)
        if preview is None and len(data["outputs"]) > 2:
            data = _one_pair_projection(data, png_index)
            preview = _with_figure_preview(ctx, db, data, pairs, limit)
        return preview or data
    return data


def get_run_receipt(ctx, args):
    sid = args["session_id"]

    # A client can reuse the digest of this exact document in post-evidence
    # literature bindings, even after the daemon's loopback port has changed.
    def read(db):
        from .joint_multiplicity import receipt_access

        with receipt_access(sid, args["run_id"]):
            receipt = verified_receipt(ctx, sid, args["run_id"], db)
        plan = ctx.jobs.plan(sid, receipt["plan_id"])
        result = receipt
        if plan.get("joint_family_id"):
            from .joint_multiplicity import pooled_ref

            projection = {
                **receipt,
                "metrics": {},
                "summary_tables": [],
                "outputs": {},
                "figure_artifacts": [],
                "limitations": [
                    "Member outputs are sealed for the atomic joint release."
                ],
                "execution_receipt_sha256": digest(receipt),
            }
            try:
                pooled, release_sha = pooled_ref(ctx, db, plan, receipt)
            except OperationBlocked:
                return projection
            projection.update(
                outputs={"pooled": pooled},
                joint_release_sha256=release_sha,
                limitations=list(receipt["limitations"]),
            )
            result = projection
        elif plan.get("epistemic_purpose") == "confirmatory" and plan.get("aim_id"):
            from .critic import RELEASE, current_review

            decision = current_review(db, plan, RELEASE)
            if decision and decision["fit_sha256"] == digest(receipt):
                review = decision["review"]
                released = db.execute(
                    "SELECT claim_tier,ai_critic_verified FROM aim_epistemic_state "
                    "WHERE lineage_id=? AND aim_id=? AND aim_version=? AND "
                    "epistemic_state IN ('E6','DONE') AND invalidated_by_basis IS NULL",
                    (sid, plan["aim_id"], plan["aim_version"]),
                ).fetchone()
                result = {
                    **receipt,
                    "execution_receipt_sha256": digest(receipt),
                    "critic_audit": {
                        "status": (
                            "passed" if review["status"] == "passed" else "flagged"
                        ),
                        "critic_origin": review["critic_origin"],
                        "findings": review["veto_codes"],
                    },
                    "ai_critic_verified": bool(
                        released and released["ai_critic_verified"]
                    ),
                    "claim_tier": (
                        released["claim_tier"] if released else receipt["claim_tier"]
                    ),
                    **(
                        {
                            "selection_conditional": True,
                            "selection_receipt_sha256": decision[
                                "selection_receipt_sha256"
                            ],
                        }
                        if decision["selection_receipt_sha256"]
                        else {}
                    ),
                }
        return _fit_receipt_payload(ctx, db, result, args, digest(receipt))

    return ctx.authority.daemon_read(read)
