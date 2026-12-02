"""Input-aware and runtime-aware container memory sizing across all execution lanes."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

AUTO_MEMORY_CEILING_MB = 32 * 1024
_ENGINE_MEM_CACHE_LOCK = threading.Lock()
_ENGINE_MEM_CACHE: tuple[float, int | None] = (0.0, None)
_ENGINE_MEM_TTL_SEC = 10.0

_INTERNAL_STAGE_FILES = frozenset(
    {
        "bindings.json",
        "parameters.json",
        "request.json",
        "script.py",
        "script.R",
        ".devbench-launch.py",
    }
)


def docker_engine_memory_mb(*, force_refresh: bool = False) -> int | None:
    """Best-effort probe of local Docker daemon MemTotal in MiB (cached)."""
    global _ENGINE_MEM_CACHE
    now = time.monotonic()
    with _ENGINE_MEM_CACHE_LOCK:
        ts, cached = _ENGINE_MEM_CACHE
        if not force_refresh and ts > 0.0 and now - ts < _ENGINE_MEM_TTL_SEC:
            return cached
    observed: int | None = None
    try:
        from devharness_controlled.native_runtime import LocalDocker

        runtime = LocalDocker()
        with tempfile.TemporaryDirectory(prefix="devbench-mem-probe-") as tmp:
            runtime.isolate_client(Path(tmp) / "client")
            raw = runtime._call(["info", "--format", "{{.MemTotal}}"], timeout=2)
        total_bytes = int(str(raw).strip())
        if total_bytes > 0:
            observed = total_bytes // (1024 * 1024)
    except Exception:
        observed = None
    with _ENGINE_MEM_CACHE_LOCK:
        _ENGINE_MEM_CACHE = (time.monotonic(), observed)
    return observed


def worker_memory_ceiling_mb(
    *,
    plan: dict[str, Any] | None = None,
    module: str | None = None,
    image_id: str | None = None,
) -> int:
    """Return the exact safe auto-sizing memory ceiling (MiB) for a plan/worker."""
    from devbench.engine.mounted_worker_registry import BUILTIN_WORKERS
    from devharness_controlled.native_contracts import (
        M2_PAIRED_PSEUDOBULK_IMAGES,
        M2_PAIRED_PSEUDOBULK_REPLAY_IMAGES,
        M2_SCENIC_IMAGES,
        M2_WAVE3_IMAGES,
        M2_WAVE4_IMAGES,
    )

    limited_images = {
        *M2_WAVE3_IMAGES.values(),
        *M2_PAIRED_PSEUDOBULK_IMAGES.values(),
        *M2_PAIRED_PSEUDOBULK_REPLAY_IMAGES,
        *M2_WAVE4_IMAGES.values(),
        *M2_SCENIC_IMAGES.values(),
    }
    resolved_image = image_id
    if resolved_image is None and isinstance(plan, dict):
        if plan.get("plan_kind") == "tier2_exploratory_code":
            resolved_image = (plan.get("exploratory_code") or {}).get("base_image_id")
        else:
            resolved_image = (plan.get("runtime_pin") or {}).get("oci_image_digest")

    if isinstance(plan, dict) and plan.get("plan_kind") == "tier2_exploratory_code":
        return AUTO_MEMORY_CEILING_MB

    if resolved_image in limited_images:
        return 4096

    if module and module in BUILTIN_WORKERS.workers:
        ceiling = BUILTIN_WORKERS.workers[module].ceiling.memory_mb
        return min(AUTO_MEMORY_CEILING_MB, ceiling)

    kernel_id = ((plan or {}).get("kernel") or {}).get("kernel_id")
    if kernel_id:
        from rna_kernels.m2_contract import WAVE3_KERNELS, WAVE4_KERNELS

        from .registry_m4_extensions import NAMES as ext_names
        from .registry_m4_spatial import NAMES as spatial_names

        if (
            kernel_id in WAVE3_KERNELS
            or kernel_id in WAVE4_KERNELS
            or kernel_id in spatial_names
            or kernel_id in ext_names
        ):
            return 4096
    return AUTO_MEMORY_CEILING_MB


def _is_scientific_step(step: dict[str, Any]) -> bool:
    if step.get("_curated_diagnostic"):
        return True
    if step.get("plan_kind") != "tier2_exploratory_code":
        return True
    code = step.get("exploratory_code") or {}
    language = code.get("language", "python")
    if language == "r":
        return True
    from devbench.engine.exploratory_images import EXPLORATORY_IMAGE_ID

    return language == "python" and code.get("base_image_id") != EXPLORATORY_IMAGE_ID


def _is_scientific_plan(plan: dict[str, Any]) -> bool:
    steps = (plan, *list(plan.get("graph_steps") or ()))
    return any(_is_scientific_step(step) for step in steps if isinstance(step, dict))


def _plan_binding_refs(plan: dict[str, Any]) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for step in (plan, *list(plan.get("graph_steps") or ())):
        for binding in (step.get("input_bindings") or {}).values():
            if not isinstance(binding, dict):
                continue
            aid, sha = binding.get("artifact_id"), binding.get("sha256")
            if isinstance(aid, str) and isinstance(sha, str) and (aid, sha) not in seen:
                seen.add((aid, sha))
                refs.append((aid, sha))
    return refs


def plan_artifact_sizes_bytes(db: Any, plan: dict[str, Any]) -> list[int]:
    """Read verified byte sizes for all bound inputs in a frozen control-plane plan."""
    sid = plan.get("session_id")
    if not sid or db is None:
        return []
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='mcp_artifacts'"
    ).fetchone():
        return []
    sizes: list[int] = []
    for aid, sha in _plan_binding_refs(plan):
        row = db.execute(
            "SELECT ref_json FROM mcp_artifacts "
            "WHERE session_id=? AND artifact_id=? AND sha256=?",
            (sid, aid, sha),
        ).fetchone()
        if row is None:
            continue
        try:
            size = json.loads(row[0]).get("size_bytes")
        except (ValueError, TypeError, AttributeError):
            continue
        if type(size) is int and size > 0:
            sizes.append(size)
    return sizes


def _entry_size_bytes(entry: Path) -> int:
    try:
        if not entry.is_dir():
            return entry.stat(follow_symlinks=False).st_size
        total = 0
        for root, _dirs, files in os.walk(entry, followlinks=False):
            for fname in files:
                try:
                    total += os.lstat(os.path.join(root, fname)).st_size
                except OSError:
                    continue
        return total
    except OSError:
        return 0


def stage_input_sizes_bytes(inputs_dir: Path) -> list[int]:
    """Measure staged data inputs (excluding control/script metadata files)."""
    if not inputs_dir.is_dir():
        return []
    try:
        entries = list(inputs_dir.iterdir())
    except OSError:
        return []
    sizes: list[int] = []
    for entry in entries:
        if entry.name in _INTERNAL_STAGE_FILES:
            continue
        size = _entry_size_bytes(entry)
        if size > 0:
            sizes.append(size)
    return sizes


def resolve_plan_memory_mb(
    plan: dict[str, Any],
    *,
    input_sizes_bytes: Iterable[int] = (),
    supervisor_budget_mb: int | None = None,
    engine_memory_mb: int | None = None,
    module: str | None = None,
    image_id: str | None = None,
) -> int:
    """Compute container memory limit (MiB) for a plan, respecting explicit overrides.

    When resource_override.memory_mb is explicitly supplied, it is returned verbatim.
    Otherwise, small inputs (<256 MiB single, <512 MiB total) keep the historical
    base defaults (2048 MiB scientific / 512 MiB minimal stdlib), while larger
    datasets automatically scale up to cover eager HDF5/AnnData/R working sets
    bounded safely by the worker ceiling, Docker VM memory, and supervisor budget.
    """
    override = (plan.get("resource_override") or {}).get("memory_mb")
    if type(override) is int and override > 0:
        return override

    base_mb = 2048 if _is_scientific_plan(plan) else 512
    sizes = [s for s in input_sizes_bytes if type(s) is int and s > 0]
    if not sizes:
        target_mb = base_mb
    else:
        max_mb = max(sizes) / (1024.0 * 1024.0)
        total_mb = sum(sizes) / (1024.0 * 1024.0)
        if max_mb < 256.0 and total_mb < 512.0:
            target_mb = base_mb
        else:
            single_est = max_mb * 2.5 + 1024.0
            multi_est = min(total_mb * 1.25 + 1024.0, max_mb * 3.0 + 1536.0)
            raw_mb = max(float(base_mb), single_est, multi_est)
            target_mb = int(math.ceil(raw_mb / 256.0) * 256)

    cap = worker_memory_ceiling_mb(plan=plan, module=module, image_id=image_id)
    if type(engine_memory_mb) is int and engine_memory_mb > 0:
        # Leave 20% headroom for the container VM kernel & daemon.
        usable = min(
            engine_memory_mb, max(512, (int(engine_memory_mb * 0.80) // 256) * 256)
        )
        cap = min(cap, usable)
    if type(supervisor_budget_mb) is int and supervisor_budget_mb > 0:
        cap = min(cap, supervisor_budget_mb)
    return max(256, min(target_mb, cap)) if cap >= 256 else max(1, cap)
