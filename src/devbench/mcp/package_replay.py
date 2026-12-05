"""Replay accepted daemon recipes with the original owner's current authorization."""

from __future__ import annotations

import platform
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from devbench.core._files import hash_bounded_file, read_bounded_json
from devbench.daemon import ipc
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import JobStore, digest, require_execution_policy

from .approval import active_policy_digest
from .context import ControlPlane
from .execution import _bind, _collect, _execute_unit, _units
from .intake import verify_artifact_identity
from .receipts import verified_receipt


class _ReplayJob:
    """Capture a fresh isolated launch, without mutating the original job record."""

    def __init__(self, ctx, workspace, plan):
        self.workspace = workspace
        self.authority = ctx.authority
        self.plan = plan
        self.ctx = ctx

    @contextmanager
    def worker_admission(self, rid):
        # A launch flag belongs to the live daemon generation. Its old grant or
        # launch-policy file alone cannot authorize a later replay.
        owner = ipc.daemon_status(self.ctx.workspace)
        policy = active_policy_digest(
            self.ctx.workspace, owner.get("approval_policy_sha256")
        )
        with self.authority.daemon_transaction() as db:
            if self.ctx.protected(self.plan["session_id"], db=db):
                raise OperationBlocked("private_data_local_studio_only")
            require_execution_policy(
                self.authority,
                self.plan,
                digest(self.plan),
                False,
                offline_only=True,
                policy_sha=policy,
                db=db,
            )
            yield

    def stage(self, rid, **fields):
        from devbench.engine.provenance import canonical_json

        with (self.workspace / "launches.jsonl").open("ab") as log:
            log.write(canonical_json({"run_id": rid, **fields}) + b"\n")


def _execute_recipe(source, folder, jobs, plan, receipt, rebuilt, replayable):
    plugin = SimpleNamespace(jobs=jobs, input_root=Path(plan["input_root"]))
    ctx = ControlPlane(plugin, config={"offline_only": True})
    hydration = ControlPlane(
        SimpleNamespace(jobs=jobs, input_root=source), config={"offline_only": True}
    )
    hydration.replay_output_root = folder.parent
    jobs_for_replay = _ReplayJob(ctx, folder, plan)
    rid = uuid4().hex
    actual, files = {}, {}
    units = list(_units(plan))
    with jobs_for_replay.worker_admission(rid):
        pass
    for unit_key, unit in units:
        directory = folder / unit_key
        directory.mkdir(mode=0o700)
        records = _bind(ctx, unit)
        bindings = {}
        for port, record in records.items():
            identity = record["detail"].get("source_sha256") or record["ref"]["sha256"]
            path = source / identity
            producer = record.get("producer_step_id")
            if producer in replayable:
                if producer not in rebuilt:
                    raise ValueError("Daemon replay requires its producing run first")
                _, upstream, produced = rebuilt[producer]
                name = next(
                    (
                        k
                        for k, ref in upstream["outputs"].items()
                        if ref == record["ref"]
                    ),
                    None,
                )
                if name not in produced:
                    raise ValueError(
                        "Daemon replay input differs from its producing receipt"
                    )
                path, _ = produced[name]
            binding = {**record, "path": str(path)}
            verify_artifact_identity(hydration, binding, until=float("inf"))
            bindings[port] = binding
        result = _execute_unit(
            hydration, jobs_for_replay, rid, unit, bindings, directory
        )
        prefix = "" if len(units) == 1 else unit_key + "."
        collected = _collect(directory, result["files"], prefix)
        files.update(
            {port: (path, ref["format"]) for port, (ref, path, _) in collected.items()}
        )
        actual.update({port: ref["sha256"] for port, (ref, _, _) in collected.items()})
    expected = {port: ref["sha256"] for port, ref in receipt["outputs"].items()}
    if actual != expected:
        raise ValueError("Daemon replay outputs differ from the accepted receipt")
    return {"mode": "exact_match_same_arch", "outputs": actual}, files


def replay_mcp_steps(root, source, destination, steps, owner, *, recovered=None):
    if owner is None or not (Path(owner) / "plugin-jobs.sqlite3").is_file():
        raise PermissionError("Daemon replay requires its retained workspace owner")
    jobs = JobStore(Path(owner))
    results, rebuilt = {}, {}
    replayable = {recipe["run_id"] for recipe in steps}
    for index, recipe in enumerate(steps):
        if recipe.get("source_architecture") != platform.machine():
            raise ValueError("Daemon recipe requires its recorded architecture")
        sid, pid, rid = (recipe[k] for k in ("session_id", "plan_id", "run_id"))
        plan = jobs.plan(sid, pid)
        if digest(plan) != recipe["parameters_sha256"] or plan != read_bounded_json(
            root / recipe["plan_path"], 16_000_000
        ):
            raise ValueError("Daemon replay plan differs from its retained owner")
        ctx = ControlPlane(
            SimpleNamespace(jobs=jobs, input_root=Path(plan["input_root"])),
            config={"offline_only": True},
        )
        receipt = ctx.authority.daemon_read(
            lambda db, ctx=ctx, sid=sid, rid=rid: verified_receipt(ctx, sid, rid, db)
        )
        manifest = read_bounded_json(root / recipe["request_path"], 1 << 20)
        if (
            digest(receipt) != recipe["receipt_sha256"]
            or digest(manifest) != recipe["request_sha256"]
            or receipt["replay_bundle_sha256"] != recipe["request_sha256"]
            or receipt["plan_id"] != pid
            or manifest["outputs"] != receipt["outputs"]
        ):
            raise ValueError("Daemon replay request differs from its accepted receipt")
        folder = destination / f"daemon-{index + 1:03d}"
        folder.mkdir(mode=0o700)
        results[recipe["step_id"]], files = _execute_recipe(
            source, folder, jobs, plan, receipt, rebuilt, replayable
        )
        rebuilt[rid] = (plan, receipt, files)
        if recovered is not None:
            recovered.update(
                {
                    ref["sha256"]: files[port][0]
                    for port, ref in receipt["outputs"].items()
                }
            )
    return results, _replay_pools(root, destination, rebuilt)


def _replay_pools(root, destination, rebuilt):
    import hashlib

    from devbench.analysis.thesis_package_v2 import MANIFEST, MAX_INVENTORY_BYTES
    from devbench.core.joint_bh import JointBHSpecification, adjust_joint_bh
    from devbench.platform.thesis_joint_bh_release import JointBHRelease
    from rna_kernels.canonical import canonical_json

    from .joint_multiplicity import pooled_table
    from .review_evidence import inferential_rows

    manifest = read_bounded_json(root / MANIFEST, MAX_INVENTORY_BYTES)
    results = {}
    for key, data in manifest.get("cross_aim_bh", {}).items():
        release = JointBHRelease.model_validate_json(canonical_json(data))
        if not all(s.step_id.startswith("plugin-") for s in release.sources):
            continue
        specs, rows = {}, {}
        for s in release.sources:
            if s.attempt_id not in rebuilt:
                raise ValueError("Daemon joint replay lacks an accepted member")
            plan, receipt, files = rebuilt[s.attempt_id]
            spec = JointBHSpecification.model_validate(plan["joint_specification"])
            if (
                release.receipt_sha256() != key
                or digest(receipt) != s.receipt_sha256
                or plan["plan_id"] != s.step_id[7:]
                or receipt["outputs"][spec.output_port]["sha256"] != s.artifact_sha256
            ):
                raise ValueError("Daemon joint replay member custody changed")
            path, fmt = files[spec.output_port]
            if hash_bounded_file(path, 256 * 1024**2) != s.artifact_sha256:
                raise ValueError("Regenerated native member differs from its source")
            with path.open("rb") as stream:
                rows[s.aim_id] = inferential_rows(stream, fmt)
            specs[s.aim_id] = spec
        adjusted = adjust_joint_bh(
            release.plan,
            specifications=specs,
            measurements={
                aim: [(r["hypothesis_id"], r["p_value"]) for r in items]
                for aim, items in rows.items()
            },
        )
        folder = destination / ("joint-bh-" + key)
        folder.mkdir(mode=0o700)
        outputs = {}
        for i, aim in enumerate(release.plan.aim_ids):
            raw = pooled_table(rows[aim], adjusted[aim])
            sha = hashlib.sha256(raw).hexdigest()
            if sha != release.outputs[aim].sha256:
                raise ValueError("Daemon pooled output differs from the atomic release")
            (folder / f"aim-{i + 1:02d}.parquet").write_bytes(raw)
            outputs[aim] = sha
        results[key] = outputs
    return results
