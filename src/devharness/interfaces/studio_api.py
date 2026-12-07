"""Offline Companion Research Studio API: loopback/CSP/cookie auth, 413 uploads, Arrow & SSE."""

from __future__ import annotations

import asyncio
import base64
import datetime
import decimal
import hmac
import io
import json
import math
import os
import queue
import re
import secrets
import sqlite3
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlparse

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.ipc as pa_ipc
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from devharness.bio.critic import ClaimType
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.viz.exporter import ExportFormat, export_publication_figure
from devharness.bio.viz.plot_spec import ChartType, PlotSpecV2
from devharness.custody.canonical import (
    canonical_json_bytes,
    parse_strict_json,
    sha256_bytes,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import evaluate_stopping, propose_aim
from devharness.custody.fs import canonical_workspace_path
from devharness.custody.handoff import HandoffCodes, loopback_origin
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy, load_workspace_policy
from devharness.interfaces.mcp_diagnostics import scrub_sensitive_text
from devharness.interfaces.studio_report import build_session_package_zip, build_session_report
from devharness.interfaces.workspace_ops import (
    WorkspaceKernelService,
    is_de_result_columns,
    read_tabular_file,
    sanitize_finite_records,
    sanitize_finite_value,
)
from devharness.runtime.daemon import DaemonStartupConfig, WorkspaceDaemon
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor
from devharness.runtime.supervisor import JobSupervisor, SupervisorEvent

STATIC_DIR = Path(__file__).resolve().parent / "studio_static"
COOKIE_NAME = "dh_studio_session"
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_VALID_CLAIM_TYPES = frozenset(get_args(ClaimType))
_INVISIBLE_KEY_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\u061c\u034f\u00ad\ufeff\x00-\x1f\x7f]"
)
_SENSITIVE_FIELD_KEYS = frozenset(
    {
        "mrn",
        "mrnid",
        "mrns",
        "patient",
        "patients",
        "patientid",
        "patientids",
        "patientname",
        "patientnames",
        "donor",
        "donors",
        "donorid",
        "donorids",
        "subject",
        "subjects",
        "subjectid",
        "subjectids",
        "dob",
        "dateofbirth",
        "specimen",
        "specimens",
        "specimenid",
        "specimenids",
        "sampleid",
        "sampleids",
        "biologicalunitid",
        "biologicalunitids",
        "ssn",
        "email",
        "phone",
    }
)


def _put_event_nowait(q: asyncio.Queue[dict[str, Any]], evt: dict[str, Any]) -> None:
    try:
        q.put_nowait(evt)
    except asyncio.QueueFull:
        pass


def _is_sensitive_field_key(key: str) -> bool:
    cleaned = _INVISIBLE_KEY_RE.sub("", unicodedata.normalize("NFKC", key))
    compact = re.sub(r"[-_\s]+", "", cleaned.strip().casefold())
    return compact in _SENSITIVE_FIELD_KEYS


def _build_numeric_priv_tokens(priv: list[str]) -> frozenset[str]:
    tokens: set[str] = set()
    for item in priv:
        cleaned = _INVISIBLE_KEY_RE.sub("", unicodedata.normalize("NFKC", str(item))).strip()
        if len(cleaned) < 3:
            continue
        tokens.add(cleaned)
        if cleaned.endswith(".0") and len(cleaned) >= 5 and cleaned[:-2].lstrip("+-").isdigit():
            tokens.add(cleaned[:-2])
    return frozenset(tokens)


def _matches_private_numeric(val: int | float, priv_tokens: frozenset[str]) -> bool:
    if not priv_tokens:
        return False
    if isinstance(val, int):
        s = str(val)
        return len(s) >= 3 and (s in priv_tokens or f"{s}.0" in priv_tokens)
    if not math.isfinite(val):
        return False
    cands = {str(val), f"{val:g}"}
    if val.is_integer() and abs(val) < 1e18:
        iv = str(int(val))
        cands.add(iv)
        cands.add(f"{iv}.0")
    return any(len(c) >= 3 and c in priv_tokens for c in cands)


def _decode_bytes_json(raw: bytes | bytearray | memoryview) -> str:
    data = bytes(raw)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return "base64:" + base64.b64encode(data).decode("ascii")


def _sanitize_temporal_json(val: Any) -> tuple[bool, Any]:
    if isinstance(val, np.datetime64):
        ts = pd.Timestamp(val)
        return True, (None if (ts is pd.NaT or pd.isna(ts)) else ts.isoformat())
    if isinstance(val, (pd.Timestamp, datetime.datetime, datetime.date, datetime.time)):
        if isinstance(val, pd.Timestamp) and pd.isna(val):
            return True, None
        return True, val.isoformat()
    if isinstance(val, (pd.Timedelta, datetime.timedelta, np.timedelta64)):
        return True, (None if pd.isna(val) else str(val))
    return False, None


def _sanitize_scalar_json(val: Any) -> Any:
    if isinstance(val, (bool, np.bool_)):
        return bool(val)
    if isinstance(val, str):
        return val
    if isinstance(val, (int, np.integer)):
        return int(val)
    if isinstance(val, (float, np.floating)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    if isinstance(val, decimal.Decimal):
        fval = float(val) if val.is_finite() else math.nan
        return fval if math.isfinite(fval) else None
    if isinstance(val, (bytes, bytearray, memoryview)):
        return _decode_bytes_json(val)
    is_temp, temp_out = _sanitize_temporal_json(val)
    if is_temp:
        return temp_out
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return str(val)


def _sanitize_json_value(val: Any) -> Any:
    if val is None or val is pd.NA or val is pd.NaT:
        return None
    if isinstance(val, np.ndarray):
        return [_sanitize_json_value(x) for x in val.tolist()]
    if isinstance(val, (list, tuple, set)):
        return [_sanitize_json_value(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _sanitize_json_value(v) for k, v in val.items()}
    return _sanitize_scalar_json(val)


class _PayloadTooLargeError(Exception):
    pass


class _MalformedHostHeaderError(ValueError):
    pass


_IPV6_HOST_RE = re.compile(r"^\[([^\[\]]+)\](?::(.*))?$")


def _parse_host_header(host_header: str) -> tuple[str, str]:
    if not host_header or host_header != host_header.strip():
        return "", ""
    raw = host_header.lower()
    if any(ch in raw for ch in ("@", "/", "?", "#", "\\")) or any(ch.isspace() for ch in raw):
        return "", ""
    port_str: str | None = None
    if "[" in raw or "]" in raw:
        m = _IPV6_HOST_RE.fullmatch(raw)
        if m is None:
            raise _MalformedHostHeaderError("Malformed IPv6 Host header")
        port_str = m.group(2)
    elif ":" in raw:
        if raw.count(":") > 1:
            raise _MalformedHostHeaderError("Malformed Host header")
        _, port_str = raw.split(":", 1)
    if port_str is not None:
        if not port_str or not port_str.isascii() or not port_str.isdigit():
            raise _MalformedHostHeaderError("Malformed port in Host header")
        port_num = int(port_str)
        if port_num < 1 or port_num > 65535:
            raise _MalformedHostHeaderError("Port out of valid range in Host header")
    try:
        parsed = urlparse(f"http://{raw}")
        _ = parsed.port
    except ValueError as exc:
        raise _MalformedHostHeaderError("Malformed Host header") from exc
    return (parsed.hostname or "").lower(), (parsed.netloc or raw).lower()


def _request_origin(request: Request) -> str:
    try:
        _, netloc = _parse_host_header(request.headers.get("host") or request.url.netloc)
    except _MalformedHostHeaderError:
        netloc = ""
    scheme = request.url.scheme or "http"
    return f"{scheme}://{netloc}"


class _LoopbackSecurityMiddleware(BaseHTTPMiddleware):
    """Enforce loopback Host/Origin/Sec-Fetch-Site and inject per-request nonce CSP."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        raw_host = request.headers.get("host") or ""
        try:
            hostname, netloc = _parse_host_header(raw_host)
        except _MalformedHostHeaderError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        if hostname not in _LOOPBACK_HOSTS:
            return JSONResponse({"ok": False, "error": "Loopback Host required"}, status_code=403)

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin is not None:
                if not loopback_origin(origin):
                    return JSONResponse(
                        {"ok": False, "error": "Non-loopback Origin rejected"}, status_code=403
                    )
                parsed_origin = urlparse(origin)
                if parsed_origin.netloc.lower() != netloc:
                    return JSONResponse(
                        {"ok": False, "error": "Cross-origin port/host mismatch rejected"},
                        status_code=403,
                    )
            sec_fetch = (request.headers.get("sec-fetch-site") or "").lower()
            if sec_fetch and sec_fetch not in {"same-origin", "none"}:
                return JSONResponse(
                    {"ok": False, "error": "Cross-site request blocked"}, status_code=403
                )
            referer = request.headers.get("referer")
            if origin is None and referer is not None:
                try:
                    parsed_ref = urlparse(referer)
                    _ = parsed_ref.port
                except ValueError:
                    return JSONResponse(
                        {"ok": False, "error": "Malformed Referer rejected"}, status_code=403
                    )
                ref_origin = (
                    f"{parsed_ref.scheme.lower()}://{parsed_ref.netloc.lower()}"
                    if parsed_ref.scheme and parsed_ref.netloc
                    else ""
                )
                if not loopback_origin(ref_origin):
                    return JSONResponse(
                        {"ok": False, "error": "Non-loopback Referer rejected"}, status_code=403
                    )
                if parsed_ref.netloc.lower() != netloc:
                    return JSONResponse(
                        {"ok": False, "error": "Cross-origin Referer port/host mismatch rejected"},
                        status_code=403,
                    )

        nonce = secrets.token_urlsafe(18)
        request.state.csp_nonce = nonce
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                f"script-src 'nonce-{nonce}' 'strict-dynamic'; "
                "style-src 'self'; "
                "style-src-attr 'unsafe-inline'; "
                "img-src 'self' blob:; "
                "connect-src 'self'; "
                "worker-src 'self' blob:; "
                "child-src 'self' blob:; "
                "object-src 'none'; "
                "base-uri 'none'; "
                "frame-ancestors 'none'"
            )
        return response


class StudioRuntime:
    """In-process state owner for offline Companion Research Studio."""

    def __init__(
        self,
        *,
        workspace: Path,
        session_ttl_seconds: float = 3600.0,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
        handoff_ttl_seconds: float = 30.0,
        read_only: bool = False,
    ) -> None:
        self.workspace = canonical_workspace_path(workspace)
        self.read_only = bool(read_only)
        state_root = self.workspace / ".devharness-daemon"
        self.uploads_dir = state_root / "studio_uploads"
        self.exports_dir = state_root / "studio_exports"
        self.handoff_codes = HandoffCodes(ttl_seconds=handoff_ttl_seconds)
        self.session_ttl_seconds = float(session_ttl_seconds)
        self.max_upload_bytes = int(max_upload_bytes)
        self._sessions: dict[str, tuple[float, str]] = {}
        self._events_lock = threading.Lock()
        self._local_events: list[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]
        ] = []

        self._daemon: WorkspaceDaemon | None = None
        self.policy: WorkspacePolicy
        self.ledger: CustodyLedger
        self.dag: ExecutionDAG
        self.executor: RuntimeExecutor | None = None
        self.supervisor: JobSupervisor | None = None

        if self.read_only:
            self.policy = load_workspace_policy(self.workspace)
            self.ledger = CustodyLedger(
                state_root / "devharness.sqlite3",
                workspace_mode=self.policy.workspace_mode,
                read_only=True,
            )
            self.dag = ExecutionDAG(state_root / "dag", read_only=True)
            self.ops = WorkspaceKernelService(
                workspace=self.workspace,
                ledger=self.ledger,
                dag=self.dag,
                outputs_dir=state_root / "outputs",
                allowed_managed_dirs=(self.uploads_dir, self.exports_dir),
                allowed_input_managed_dirs=(),
                privacy_class=(
                    "private" if self.policy.workspace_mode == "private_offline" else "public"
                ),
                create_dirs=False,
            )
            return

        self._daemon = WorkspaceDaemon(
            workspace=self.workspace,
            mode="studio_offline_private",
            startup_config=DaemonStartupConfig(
                mode="studio_offline_private",
                session_secret=secrets.token_hex(32),
                handoff_ttl_seconds=handoff_ttl_seconds,
            ),
        )
        self.policy = self._daemon.policy
        self.ledger = self._daemon.ledger
        self.dag = self._daemon.dag

        self.uploads_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.exports_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        self.ops = WorkspaceKernelService(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            outputs_dir=state_root / "outputs",
            allowed_managed_dirs=(self.uploads_dir, self.exports_dir),
            allowed_input_managed_dirs=(self.uploads_dir,),
            privacy_class="private",
        )
        self.executor = RuntimeExecutor(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            policy=self.policy,
            tier1_handlers=self.ops.build_handlers(),
        )
        supervisor = JobSupervisor(self.executor, max_workers=2)
        self.supervisor = supervisor

        self._close_lock = threading.Lock()
        self._closed_flag = False
        self._stop_relay = threading.Event()
        self._sup_queue: queue.Queue[SupervisorEvent] = supervisor.subscribe()
        self._relay_thread = threading.Thread(
            target=self._relay_supervisor_events,
            name="dh-studio-sse-relay",
            daemon=True,
        )
        self._relay_thread.start()

        orig_shutdown = supervisor.shutdown
        daemon = self._daemon

        def _shutdown_and_unlock(*, wait: bool = True) -> None:
            with self._close_lock:
                self._stop_relay.set()
                already_closed = self._closed_flag
                self._closed_flag = True
            if not already_closed:
                try:
                    supervisor.unsubscribe(self._sup_queue)
                except Exception:
                    pass
                if self._relay_thread.is_alive():
                    self._relay_thread.join(timeout=2.0)
                try:
                    orig_shutdown(wait=wait)
                finally:
                    daemon.close()

        supervisor.shutdown = _shutdown_and_unlock  # type: ignore[method-assign]

    def _relay_supervisor_events(self) -> None:
        while not self._stop_relay.is_set():
            try:
                evt = self._sup_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            self.push_studio_event(evt.session_id, "job_status", evt.model_dump(mode="json"))

    def close(self) -> None:
        """Idempotently shut down worker pool, SSE relay, and daemon mode lock."""
        if self.supervisor is not None:
            self.supervisor.shutdown(wait=True)

    def subscribe_events(self) -> asyncio.Queue[dict[str, Any]]:
        """Register an async queue bound to the active event loop for SSE events."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)
        with self._events_lock:
            self._local_events.append((loop, q))
        return q

    def unsubscribe_events(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove an SSE subscriber queue cleanly."""
        with self._events_lock:
            self._local_events = [
                (loop, sub_q) for loop, sub_q in self._local_events if sub_q is not q
            ]

    def issue_bootstrap_code(self, origin: str) -> str:
        """Issue a 30s single-use origin-bound bootstrap handoff code (never in URL #token)."""
        return self.handoff_codes.issue(origin)

    def create_session_cookie(self, origin: str) -> str:
        """Mint an opaque HttpOnly session cookie token bound to origin and server TTL."""
        token = secrets.token_urlsafe(32)
        self._sessions[token] = (time.monotonic() + self.session_ttl_seconds, origin.lower())
        return token

    def authenticate(self, request: Request) -> str | None:
        """Verify HttpOnly session cookie constantly, binding exact loopback origin and TTL."""
        raw = request.cookies.get(COOKIE_NAME)
        if not raw:
            return None
        try:
            raw_bytes = raw.encode("utf-8")
            req_origin_bytes = _request_origin(request).lower().encode("utf-8")
        except UnicodeEncodeError:
            return None
        now = time.monotonic()
        matched: str | None = None
        for tok, (exp, bound_origin) in list(self._sessions.items()):
            if exp <= now:
                self._sessions.pop(tok, None)
                continue
            if hmac.compare_digest(raw_bytes, tok.encode("utf-8")) and hmac.compare_digest(
                req_origin_bytes, bound_origin.encode("utf-8")
            ):
                matched = tok
        return matched

    def revoke_cookie(self, token: str | None) -> None:
        """Invalidate an active session cookie on /api/logout."""
        if not token:
            return
        try:
            token_bytes = token.encode("utf-8")
        except UnicodeEncodeError:
            return
        for tok in list(self._sessions):
            if hmac.compare_digest(token_bytes, tok.encode("utf-8")):
                self._sessions.pop(tok, None)

    def push_studio_event(self, session_id: str, kind: str, payload: dict[str, Any]) -> None:
        """Publish an instant event-bus notification to connected SSE subscribers."""
        evt = {
            "event_id": f"sevt-{uuid.uuid4().hex[:10]}",
            "session_id": session_id,
            "kind": kind,
            "payload": payload,
            "clinical_release_allowed": False,
            "timestamp": utc_now_iso(),
        }
        with self._events_lock:
            subscribers = list(self._local_events)
        for loop, q in subscribers:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_put_event_nowait, q, evt)
            except RuntimeError:
                continue

    def _validate_session_upload_path(self, raw_value: str, *, session_id: str) -> None:
        cleaned = raw_value.strip()
        if not cleaned:
            return
        if cleaned.startswith("file://"):
            cleaned = cleaned[len("file://") :]
        if "\x00" in cleaned:
            raise PermissionError("NUL byte disallowed in parameter path")
        p = Path(cleaned)
        ws_real = self.workspace.resolve()
        uploads_real = self.uploads_dir.resolve()
        uploads_parts_folded = tuple(part.casefold() for part in uploads_real.parts)
        own_dir = (uploads_real / session_id).resolve()
        own_parts_exact = own_dir.parts

        candidate = p if p.is_absolute() else (ws_real / p)
        candidates: list[Path] = [Path(os.path.normpath(str(candidate)))]
        try:
            candidates.append(candidate.resolve())
        except (OSError, ValueError):
            pass

        for cand in candidates:
            c_parts = cand.parts
            c_folded = tuple(part.casefold() for part in c_parts)
            if (
                len(c_folded) >= len(uploads_parts_folded)
                and c_folded[: len(uploads_parts_folded)] == uploads_parts_folded
            ):
                if ".." in p.parts:
                    raise PermissionError(
                        "Parent directory traversal ('..') is disallowed in upload paths"
                    )
                if (
                    len(c_parts) <= len(own_parts_exact)
                    or c_parts[: len(own_parts_exact)] != own_parts_exact
                ):
                    raise PermissionError(
                        f"Cross-session upload path access denied for session {session_id!r}"
                    )

        raw_parts_folded = tuple(part.casefold() for part in p.parts)
        for idx, part in enumerate(raw_parts_folded):
            if part == "studio_uploads":
                if ".." in p.parts:
                    raise PermissionError(
                        "Parent directory traversal ('..') is disallowed in upload paths"
                    )
                if idx + 2 >= len(p.parts) or p.parts[idx + 1] != session_id:
                    raise PermissionError(
                        f"Cross-session upload path access denied for session {session_id!r}"
                    )

    def _validate_session_upload_params(self, session_id: str, value: Any) -> None:
        if isinstance(value, str):
            self._validate_session_upload_path(value, session_id=session_id)
        elif isinstance(value, dict):
            for v in value.values():
                self._validate_session_upload_params(session_id, v)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self._validate_session_upload_params(session_id, item)

    def _validate_frozen_plan_upload_params(self, session_id: str, plan_id: str) -> None:
        with self.ledger.transaction() as conn:
            prow = conn.execute(
                "SELECT plan_json FROM plans WHERE session_id = ? AND plan_id = ?",
                (session_id, plan_id),
            ).fetchone()
        if prow is None or not prow["plan_json"]:
            return
        try:
            parsed = parse_strict_json(str(prow["plan_json"]))
        except ValueError:
            return
        if isinstance(parsed, dict) and "parameters" in parsed:
            self._validate_session_upload_params(session_id, parsed["parameters"])


def _sanitize_upload_filename(raw_header: str | None) -> str:
    base = Path(raw_header or "upload.parquet").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
    if not cleaned:
        return "upload.parquet"
    return cleaned[:128]


def _pick_embedding_columns(
    df: pd.DataFrame,
    *,
    x_override: str | None,
    y_override: str | None,
    color_override: str | None,
) -> tuple[str, str, str | None]:
    num_cols = [str(c) for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
    x_col = x_override if x_override and x_override in df.columns else ""
    y_col = y_override if y_override and y_override in df.columns else ""
    if not x_col:
        for cand in ("umap_1", "UMAP_1", "x", "spatial_1", "coord_x", "pc_1"):
            if cand in df.columns:
                x_col = cand
                break
        if not x_col and num_cols:
            x_col = num_cols[0]
    if not y_col:
        for cand in ("umap_2", "UMAP_2", "y", "spatial_2", "coord_y", "pc_2"):
            if cand in df.columns and cand != x_col:
                y_col = cand
                break
        if not y_col:
            rem = [c for c in num_cols if c != x_col]
            if rem:
                y_col = rem[0]
    if not x_col or not y_col:
        raise ValueError("Embedding artifact requires at least two numeric coordinate columns")

    color_col = color_override if color_override and color_override in df.columns else None
    if color_col is None:
        for cand in ("cluster", "cell_type", "leiden", "group", "label", "condition"):
            if cand in df.columns:
                color_col = cand
                break
    return x_col, y_col, color_col


def _extract_h5ad_embedding(
    path: Path, *, limit: int, color_override: str | None
) -> dict[str, Any]:
    adata = ad.read_h5ad(path, backed="r")
    try:
        total_rows = int(adata.n_obs)
        obsm_keys = list(adata.obsm.keys())
        chosen_key: str | None = None
        for cand in ("X_umap", "umap", "X_spatial", "spatial", "X_tsne", "X_pca"):
            if cand in obsm_keys:
                chosen_key = cand
                break
        if chosen_key is None and obsm_keys:
            chosen_key = str(obsm_keys[0])
        if chosen_key is None:
            raise ValueError("H5AD artifact has no obsm embedding coordinates")
        coords = np.asarray(adata.obsm[chosen_key][:limit], dtype=float)
        if coords.ndim != 2 or coords.shape[1] < 2:
            raise ValueError(f"H5AD obsm[{chosen_key!r}] must have at least 2 columns")
        x_vals = coords[:, 0]
        y_vals = coords[:, 1]
        finite_mask = np.isfinite(x_vals) & np.isfinite(y_vals)
        obs_df = adata.obs.iloc[: len(x_vals)]
        color_col: str | None = None
        if color_override and color_override in obs_df.columns:
            color_col = color_override
        else:
            for cand in ("cell_type", "cluster", "leiden", "louvain", "condition", "arm"):
                if cand in obs_df.columns:
                    color_col = cand
                    break
        if color_col is not None:
            cats = pd.Categorical(obs_df.loc[finite_mask, color_col].astype(str))
            clusters = [str(c) for c in cats.categories]
            cluster_codes = [int(c) if int(c) >= 0 else 0 for c in cats.codes]
        else:
            clusters = ["all"]
            cluster_codes = [0] * int(finite_mask.sum())
        return {
            "total_rows": total_rows,
            "x_col": f"{chosen_key}[0]",
            "y_col": f"{chosen_key}[1]",
            "color_col": color_col,
            "clusters": clusters,
            "x_list": x_vals[finite_mask].tolist(),
            "y_list": y_vals[finite_mask].tolist(),
            "cluster_codes": cluster_codes,
        }
    finally:
        adata.file.close()


_FORBIDDEN_EXPORT_HEADER_KEYS = frozenset(
    {
        "evidence_level",
        "epistemic_status",
        "biological_unit_count",
        "observation_count",
        "tested_universe_size",
        "n_failed",
        "clinical_release_allowed",
    }
)


class _StudioHandlers:
    """Clean modular Starlette route handlers bound to a StudioRuntime."""

    def __init__(self, runtime: StudioRuntime, static_dir: Path) -> None:
        self.rt = runtime
        self.static_dir = static_dir

    def _err(self, status: int, code: str, message: str) -> JSONResponse:
        priv = self.rt.ledger.list_private_identifiers()
        return JSONResponse(
            {
                "ok": False,
                "error_code": code,
                "error": scrub_sensitive_text(
                    message, workspace=self.rt.workspace, private_identifiers=priv
                ),
                "clinical_release_allowed": False,
            },
            status_code=status,
        )

    def _require_auth(self, request: Request) -> Response | None:
        if self.rt.authenticate(request) is None:
            return self._err(401, "UNAUTHORIZED", "Valid studio session cookie required")
        return None

    def _require_writable(self) -> Response | None:
        if self.rt.read_only:
            return self._err(403, "READ_ONLY_STUDIO", "Studio is running in read-only report mode")
        return None

    def _validate_session_id(self, sid: str) -> str:
        self.rt.ops.validate_identifier(sid, label="session_id")
        if sid.casefold() == "_workspace":
            raise PermissionError("Reserved session_id '_workspace' is not accessible")
        return sid

    def _session_exists(self, sid: str) -> bool:
        with self.rt.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ? AND session_id != '_workspace'",
                (sid,),
            ).fetchone()
        return row is not None

    def _resolve_verified(self, sid: str, aid: str) -> tuple[Path, str] | JSONResponse:
        try:
            self._validate_session_id(sid)
            self.rt.ops.validate_identifier(aid, label="artifact_id")
        except PermissionError as exc:
            return self._err(400, "INVALID_IDENTIFIER", str(exc))
        try:
            return self.rt.ops.resolve_artifact(aid, session_id=sid)
        except KeyError as exc:
            return self._err(404, "NOT_FOUND", str(exc))
        except FileNotFoundError as exc:
            return self._err(404, "MISSING_FILE", str(exc))
        except PermissionError as exc:
            return self._err(409, "INTEGRITY_ERROR", str(exc))

    async def index_page(self, request: Request) -> Response:
        nonce = getattr(request.state, "csp_nonce", "")
        idx = self.static_dir / "index.html"
        if idx.exists():
            html = idx.read_text(encoding="utf-8").replace("<script ", f'<script nonce="{nonce}" ')
            return Response(html, media_type="text/html; charset=utf-8")
        return Response(
            "<!doctype html><html><head><meta charset='utf-8'><title>DevHarness Studio</title>"
            "</head><body><div id='root'>DevHarness Studio assets missing</div></body></html>",
            media_type="text/html; charset=utf-8",
        )

    async def health(self, request: Request) -> Response:
        return JSONResponse(
            {
                "ok": True,
                "status": "healthy",
                "authenticated": self.rt.authenticate(request) is not None,
                "workspace_mode": self.rt.policy.workspace_mode,
                "read_only": self.rt.read_only,
                "clinical_release_allowed": False,
            }
        )

    async def bootstrap(self, request: Request) -> Response:
        raw = await request.body()
        if len(raw) > 4096:
            return self._err(400, "INVALID_BOOTSTRAP", "Bootstrap payload too large")
        try:
            data = parse_strict_json(raw)
        except Exception as exc:
            return self._err(400, "INVALID_JSON", str(exc))
        if not isinstance(data, dict) or not isinstance(data.get("code"), str):
            return self._err(400, "MISSING_CODE", "Bootstrap code required")

        origin_hdr = request.headers.get("origin")
        if origin_hdr:
            parsed = urlparse(origin_hdr)
            origin = f"{parsed.scheme}://{parsed.netloc}"
        else:
            origin = _request_origin(request)

        if not self.rt.handoff_codes.consume(origin, data["code"]):
            return self._err(401, "INVALID_HANDOFF", "Invalid or expired bootstrap code")

        cookie_tok = self.rt.create_session_cookie(_request_origin(request))
        resp = JSONResponse(
            {
                "ok": True,
                "authenticated": True,
                "workspace_mode": self.rt.policy.workspace_mode,
                "read_only": self.rt.read_only,
                "ttl_seconds": self.rt.session_ttl_seconds,
                "clinical_release_allowed": False,
            }
        )
        resp.set_cookie(
            key=COOKIE_NAME,
            value=cookie_tok,
            max_age=int(self.rt.session_ttl_seconds),
            httponly=True,
            samesite="strict",
            secure=False,
            path="/",
        )
        return resp

    async def logout(self, request: Request) -> Response:
        self.rt.revoke_cookie(request.cookies.get(COOKIE_NAME))
        resp = JSONResponse({"ok": True, "authenticated": False, "clinical_release_allowed": False})
        resp.delete_cookie(key=COOKIE_NAME, path="/")
        return resp

    async def workspace_info(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        ok_chain, n_events, head = self.rt.ledger.verify_chain()
        ok_dag, n_nodes = self.rt.dag.verify_root()
        return JSONResponse(
            {
                "ok": True,
                "workspace_id": self.rt.policy.workspace_id,
                "workspace_mode": self.rt.policy.workspace_mode,
                "read_only": self.rt.read_only,
                "ledger_verified": ok_chain,
                "ledger_events": n_events,
                "ledger_head_sha256": head,
                "dag_verified": ok_dag,
                "dag_nodes": n_nodes,
                "clinical_release_allowed": False,
            }
        )

    async def sessions_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if request.method == "GET":
            with self.rt.ledger.transaction() as conn:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT session_id, title, workspace_mode, revision, created_at, "
                        "updated_at FROM sessions WHERE session_id != '_workspace' "
                        "ORDER BY created_at DESC"
                    ).fetchall()
                ]
            return JSONResponse({"ok": True, "sessions": rows, "clinical_release_allowed": False})
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        try:
            data = parse_strict_json(await request.body())
        except ValueError as exc:
            return self._err(400, "INVALID_JSON", str(exc))
        if not isinstance(data, dict) or not data.get("session_id"):
            return self._err(400, "MISSING_SESSION_ID", "session_id required")
        sid = str(data["session_id"])
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_SESSION_ID", str(exc))
        try:
            created = self.rt.ledger.create_session(
                session_id=sid,
                title=str(data.get("title") or sid),
                workspace_mode=self.rt.policy.workspace_mode,
            )
        except sqlite3.IntegrityError:
            return self._err(409, "SESSION_EXISTS", f"Session {sid!r} already exists")
        self.rt.push_studio_event(sid, "session_created", created)
        return JSONResponse({"ok": True, "session": created, "clinical_release_allowed": False})

    async def session_detail(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_SESSION_ID", str(exc))
        with self.rt.ledger.transaction() as conn:
            srow = conn.execute(
                "SELECT session_id, title, workspace_mode, revision FROM sessions "
                "WHERE session_id = ? AND session_id != '_workspace'",
                (sid,),
            ).fetchone()
            if srow is None:
                return self._err(404, "NOT_FOUND", "Unknown session")
            aims = [
                dict(r)
                for r in conn.execute(
                    "SELECT aim_id, kind, question, estimand, claim_type, epistemic_state, "
                    "claim_tier, disposition FROM aims WHERE session_id = ?",
                    (sid,),
                ).fetchall()
            ]
            artifacts = [
                dict(r)
                for r in conn.execute(
                    "SELECT artifact_id, relative_path, sha256, format, measurement_class, "
                    "count_1_verified, source_lane, metadata_json "
                    "FROM artifacts WHERE session_id = ?",
                    (sid,),
                ).fetchall()
            ]
            plans = [
                dict(r)
                for r in conn.execute(
                    "SELECT plan_id, aim_id, kernel_id, purpose, calibration_status, "
                    "plan_sha256, created_at FROM plans WHERE session_id = ? "
                    "ORDER BY created_at DESC",
                    (sid,),
                ).fetchall()
            ]
            runs = [
                dict(r)
                for r in conn.execute(
                    "SELECT run_id, plan_id, status, evidence_tier, receipt_sha256, "
                    "created_at, updated_at FROM runs WHERE session_id = ? "
                    "ORDER BY created_at DESC",
                    (sid,),
                ).fetchall()
            ]
            reviews = [
                dict(r)
                for r in conn.execute(
                    "SELECT review_id, aim_id, run_id, verdict, claim_tier, stale, "
                    "report_sha256, created_at FROM critic_reviews WHERE session_id = ? "
                    "ORDER BY created_at DESC",
                    (sid,),
                ).fetchall()
            ]
        stop = evaluate_stopping(self.rt.ledger, session_id=sid)
        return JSONResponse(
            {
                "ok": True,
                "session": dict(srow),
                "aims": aims,
                "artifacts": artifacts,
                "plans": plans,
                "runs": runs,
                "reviews": reviews,
                "stopping": stop,
                "clinical_release_allowed": False,
            }
        )

    async def session_report(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_SESSION_ID", str(exc))
        priv = self.rt.ledger.list_private_identifiers()
        try:
            report = build_session_report(
                policy=self.rt.policy,
                ledger=self.rt.ledger,
                dag=self.rt.dag,
                ops=self.rt.ops,
                session_id=sid,
                read_only=self.rt.read_only,
                scrub_fn=lambda v: self._scrub_value(v, priv=priv),
            )
        except KeyError:
            return self._err(404, "NOT_FOUND", "Unknown session")
        return Response(canonical_json_bytes(report), media_type="application/json")

    async def figure_asset(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        path, _ = verified
        ext = path.suffix.lower()
        media_map = {
            ".png": "image/png",
            ".svg": "image/svg+xml",
            ".pdf": "application/pdf",
        }
        if ext not in media_map:
            return self._err(400, "UNSUPPORTED_FIGURE_FORMAT", f"Not a figure artifact: {ext!r}")
        disp = "attachment" if request.query_params.get("download") == "1" else "inline"
        safe_name = _sanitize_upload_filename(path.name)
        headers: dict[str, str] = {
            "Content-Disposition": f'{disp}; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        }
        if ext in {".svg", ".pdf"}:
            headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return Response(path.read_bytes(), media_type=media_map[ext], headers=headers)

    async def session_package(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_SESSION_ID", str(exc))
        priv = self.rt.ledger.list_private_identifiers()
        try:
            report = build_session_report(
                policy=self.rt.policy,
                ledger=self.rt.ledger,
                dag=self.rt.dag,
                ops=self.rt.ops,
                session_id=sid,
                read_only=self.rt.read_only,
                scrub_fn=lambda v: self._scrub_value(v, priv=priv),
            )
            zip_bytes, filename = build_session_package_zip(
                report=report,
                ops=self.rt.ops,
                session_id=sid,
            )
        except KeyError:
            return self._err(404, "NOT_FOUND", "Unknown session")
        except FileNotFoundError as exc:
            return self._err(404, "MISSING_FILE", str(exc))
        except PermissionError as exc:
            return self._err(409, "INTEGRITY_ERROR", str(exc))
        return Response(
            zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def aims_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
            data = parse_strict_json(await request.body())
        except (PermissionError, ValueError) as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        if not isinstance(data, dict) or not data.get("aim_id") or not data.get("question"):
            return self._err(400, "MISSING_FIELDS", "aim_id and question required")
        try:
            aim_id = self.rt.ops.validate_identifier(str(data["aim_id"]), label="aim_id")
            claim_type_raw = (
                str(data["claim_type"])
                if "claim_type" in data and data["claim_type"] is not None
                else "differential_expression"
            )
            if claim_type_raw not in _VALID_CLAIM_TYPES:
                return self._err(
                    400, "INVALID_CLAIM_TYPE", f"Unsupported claim_type: {claim_type_raw!r}"
                )
            defn = dict(data.get("definition") or {})
            if data.get("parent_artifact_ids"):
                defn["parent_artifact_ids"] = [str(x) for x in data["parent_artifact_ids"]]
            res = propose_aim(
                self.rt.ledger,
                session_id=sid,
                aim_id=aim_id,
                kind=str(data.get("kind") or "bulk_de"),
                question=str(data["question"]),
                estimand=str(data.get("estimand") or "log2FC"),
                claim_type=claim_type_raw,
                definition=defn,
            )
        except Exception as exc:
            return self._err(400, "AIM_PROPOSE_FAILED", str(exc))
        self.rt.push_studio_event(sid, "aim_proposed", res)
        return JSONResponse({"ok": True, "aim": res, "clinical_release_allowed": False})

    async def plans_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None or self.rt.executor is None:
            return ro_err or self._err(403, "READ_ONLY_STUDIO", "Studio is read-only")
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
            data = parse_strict_json(await request.body())
        except (PermissionError, ValueError) as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        if not isinstance(data, dict) or not data.get("kernel_id"):
            return self._err(400, "MISSING_KERNEL", "kernel_id and parameters required")
        purpose_raw = str(data.get("purpose", "confirmatory"))
        if purpose_raw not in {"exploratory", "confirmatory", "benchmark"}:
            return self._err(400, "INVALID_PURPOSE", "Unsupported plan purpose")
        purpose: Literal["exploratory", "confirmatory", "benchmark"] = purpose_raw  # type: ignore[assignment]
        raw_params = data.get("parameters") or {}
        if not isinstance(raw_params, dict):
            return self._err(400, "INVALID_PARAMETERS", "parameters must be a JSON object")
        params = dict(raw_params)
        try:
            self.rt._validate_session_upload_params(sid, params)
            req = ExecutionRequest(
                session_id=sid,
                branch_id=str(data.get("branch_id") or f"{sid}:main"),
                aim_id=str(data["aim_id"]) if data.get("aim_id") else None,
                execution_lane="tier1_curated",
                kernel_id=str(data["kernel_id"]),
                purpose=purpose,
                design_regime=str(data.get("design_regime", "two_arm_independent_counts")),
                operator_acknowledged_l1=bool(data.get("operator_acknowledged_l1", False)),
                parameters=params,
            )
            frozen = self.rt.executor.freeze_plan(req)
            with self.rt.ledger.transaction() as conn:
                srow = conn.execute(
                    "SELECT revision FROM sessions WHERE session_id = ?", (sid,)
                ).fetchone()
                frozen["session_revision"] = int(srow["revision"]) if srow is not None else 1
        except PermissionError as exc:
            return self._err(403, "PLAN_DENIED", str(exc))
        except Exception as exc:
            return self._err(400, "PLAN_FREEZE_FAILED", str(exc))
        self.rt.push_studio_event(sid, "plan_frozen", frozen)
        return JSONResponse({"ok": True, "plan": frozen, "clinical_release_allowed": False})

    async def aim_transition_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        aim_id = request.path_params["aim_id"]
        try:
            self._validate_session_id(sid)
            self.rt.ops.validate_identifier(aim_id, label="aim_id")
            data = parse_strict_json(await request.body())
        except (PermissionError, ValueError) as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        if not isinstance(data, dict) or not data.get("target_state"):
            return self._err(400, "MISSING_STATE", "target_state required")
        try:
            res = self.rt.ops.transition_aim_with_approvals(
                session_id=sid,
                aim_id=aim_id,
                target_state=data["target_state"],
                plan_id=str(data["plan_id"]) if data.get("plan_id") else None,
                run_id=str(data["run_id"]) if data.get("run_id") else None,
                review_id=str(data["review_id"]) if data.get("review_id") else None,
                requested_tier=data.get("requested_tier", "none"),
                approvals=list(data["approvals"]) if data.get("approvals") is not None else None,
                approval=data.get("approval"),
                reason=str(data.get("reason") or ""),
            )
        except PermissionError as exc:
            return self._err(403, "APPROVAL_OR_GATE_DENIED", str(exc))
        except Exception as exc:
            return self._err(400, "TRANSITION_FAILED", str(exc))
        self.rt.push_studio_event(sid, "aim_transitioned", res)
        return JSONResponse({"ok": True, "transition": res, "clinical_release_allowed": False})

    async def runs_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None or self.rt.supervisor is None:
            return ro_err or self._err(403, "READ_ONLY_STUDIO", "Studio is read-only")
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
            data = parse_strict_json(await request.body())
        except (PermissionError, ValueError) as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        if not isinstance(data, dict) or not data.get("kernel_id"):
            return self._err(400, "MISSING_KERNEL", "kernel_id required")
        purpose_raw = str(data.get("purpose", "confirmatory"))
        if purpose_raw not in {"exploratory", "confirmatory", "benchmark"}:
            return self._err(400, "INVALID_PURPOSE", "Unsupported run purpose")
        purpose: Literal["exploratory", "confirmatory", "benchmark"] = purpose_raw  # type: ignore[assignment]
        raw_wait = data.get("wait_sec", 30.0)
        if isinstance(raw_wait, bool) or raw_wait is None:
            return self._err(400, "INVALID_WAIT_SEC", "wait_sec must be a finite number")
        try:
            wait_sec = float(raw_wait)
        except (TypeError, ValueError):
            return self._err(400, "INVALID_WAIT_SEC", "wait_sec must be a finite number")
        if not math.isfinite(wait_sec) or wait_sec < 0.0:
            return self._err(
                400, "INVALID_WAIT_SEC", "wait_sec must be a nonnegative finite number"
            )
        raw_params = data.get("parameters") or {}
        if not isinstance(raw_params, dict):
            return self._err(400, "INVALID_PARAMETERS", "parameters must be a JSON object")
        params = dict(raw_params)
        plan_id_val = str(data["plan_id"]) if data.get("plan_id") else None
        try:
            self.rt._validate_session_upload_params(sid, params)
            if plan_id_val:
                self.rt._validate_frozen_plan_upload_params(sid, plan_id_val)
            req = ExecutionRequest(
                session_id=sid,
                branch_id=str(data.get("branch_id") or f"{sid}:main"),
                aim_id=str(data["aim_id"]) if data.get("aim_id") else None,
                plan_id=plan_id_val,
                execution_lane="tier1_curated",
                kernel_id=str(data["kernel_id"]),
                purpose=purpose,
                design_regime=str(data.get("design_regime", "two_arm_independent_counts")),
                operator_acknowledged_l1=bool(data.get("operator_acknowledged_l1", False)),
                parameters=params,
            )
            job = self.rt.supervisor.submit(req, wait_sec=wait_sec)
        except PermissionError as exc:
            return self._err(403, "EXECUTION_DENIED", str(exc))
        except Exception as exc:
            return self._err(400, "RUN_FAILED", str(exc))
        res = job.result
        out: dict[str, Any] = {
            "ok": job.status == "completed",
            "job_id": job.job_id,
            "status": job.status,
            "error": (
                scrub_sensitive_text(
                    job.error,
                    workspace=self.rt.workspace,
                    private_identifiers=self.rt.ledger.list_private_identifiers(),
                )
                if job.error
                else None
            ),
            "clinical_release_allowed": False,
        }
        priv = self.rt.ledger.list_private_identifiers()
        if res is not None:
            out.update(
                {
                    "run_id": res.run_id,
                    "plan_id": res.plan_id,
                    "calibration_status": res.calibration_status,
                    "evidence_tier": res.evidence_tier,
                    "execution_receipt_sha256": res.execution_receipt_sha256,
                    "payload": self._scrub_value(res.payload, priv=priv),
                }
            )
        return Response(
            canonical_json_bytes(out),
            status_code=200 if job.status in {"completed", "queued", "running"} else 400,
            media_type="application/json",
        )

    def _redact_sensitive_field_value(self, val: Any, *, priv: list[str]) -> Any:
        if val is None:
            return None
        if isinstance(val, (list, tuple)):
            return [self._redact_sensitive_field_value(x, priv=priv) for x in val]
        if isinstance(val, np.ndarray):
            return [self._redact_sensitive_field_value(x, priv=priv) for x in val.tolist()]
        if isinstance(val, dict):
            out: dict[str, Any] = {}
            for k, v in val.items():
                ks = str(k)
                safe_k = (
                    scrub_sensitive_text(ks, workspace=self.rt.workspace, private_identifiers=priv)
                    if ks
                    else ""
                )
                out[safe_k] = self._redact_sensitive_field_value(v, priv=priv)
            return out
        return "[REDACTED_PII]"

    def _scrub_scalar(self, obj: Any, *, priv: list[str], priv_tokens: frozenset[str]) -> Any:
        if isinstance(obj, str):
            return (
                scrub_sensitive_text(obj, workspace=self.rt.workspace, private_identifiers=priv)
                if obj
                else ""
            )
        if isinstance(obj, (bytes, bytearray, memoryview)):
            decoded = _decode_bytes_json(obj)
            return (
                scrub_sensitive_text(decoded, workspace=self.rt.workspace, private_identifiers=priv)
                if decoded
                else ""
            )
        if isinstance(obj, (int, np.integer)):
            iv = int(obj)
            return "[REDACTED_UNIT]" if _matches_private_numeric(iv, priv_tokens) else iv
        if isinstance(obj, (float, np.floating, decimal.Decimal)):
            fv = float(obj) if not isinstance(obj, decimal.Decimal) or obj.is_finite() else math.nan
            if not math.isfinite(fv):
                return None
            return "[REDACTED_UNIT]" if _matches_private_numeric(fv, priv_tokens) else fv
        return sanitize_finite_value(_sanitize_json_value(obj))

    def _scrub_value(
        self, obj: Any, *, priv: list[str], _priv_tokens: frozenset[str] | None = None
    ) -> Any:
        priv_tokens = _build_numeric_priv_tokens(priv) if _priv_tokens is None else _priv_tokens
        if obj is None or obj is pd.NA or obj is pd.NaT:
            return None
        if isinstance(obj, (bool, np.bool_)):
            return bool(obj)
        if isinstance(obj, np.ndarray):
            return [self._scrub_value(x, priv=priv, _priv_tokens=priv_tokens) for x in obj.tolist()]
        if isinstance(obj, (list, tuple)):
            return [self._scrub_value(x, priv=priv, _priv_tokens=priv_tokens) for x in obj]
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                raw_k = str(k)
                safe_k = (
                    scrub_sensitive_text(
                        raw_k, workspace=self.rt.workspace, private_identifiers=priv
                    )
                    if raw_k
                    else ""
                )
                if _is_sensitive_field_key(raw_k):
                    out[safe_k] = self._redact_sensitive_field_value(v, priv=priv)
                else:
                    out[safe_k] = self._scrub_value(v, priv=priv, _priv_tokens=priv_tokens)
            return out
        return self._scrub_scalar(obj, priv=priv, priv_tokens=priv_tokens)

    async def run_detail(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        rid = request.path_params["run_id"]
        try:
            self._validate_session_id(sid)
            self.rt.ops.validate_identifier(rid, label="run_id")
        except PermissionError as exc:
            return self._err(400, "INVALID_IDENTIFIER", str(exc))
        with self.rt.ledger.transaction() as conn:
            rrow = conn.execute(
                "SELECT run_id, session_id, plan_id, plan_sha256, status, backend, "
                "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
                "created_at, updated_at FROM runs WHERE session_id = ? AND run_id = ?",
                (sid, rid),
            ).fetchone()
        if rrow is None:
            return self._err(404, "RUN_NOT_FOUND", f"Unknown run_id {rid!r}")
        receipt: Any = {}
        if bool(rrow["receipt_json"]) != bool(rrow["receipt_sha256"]):
            return self._err(
                403, "RECEIPT_TAMPERED", f"Incomplete run receipt or digest for {rid!r}"
            )
        if rrow["receipt_json"]:
            try:
                receipt = parse_strict_json(str(rrow["receipt_json"]))
            except ValueError:
                return self._err(403, "RECEIPT_TAMPERED", f"Corrupt receipt JSON for {rid!r}")
            if not isinstance(receipt, dict):
                return self._err(
                    403, "RECEIPT_TAMPERED", f"Run receipt JSON must be an object for {rid!r}"
                )
            if sha256_json(receipt) != str(rrow["receipt_sha256"]):
                return self._err(
                    403, "RECEIPT_TAMPERED", f"Run receipt integrity check failed for {rid!r}"
                )
        try:
            raw_tasks = parse_strict_json(str(rrow["tasks_json"])) if rrow["tasks_json"] else []
        except ValueError:
            return self._err(403, "RECEIPT_TAMPERED", f"Corrupt tasks JSON for {rid!r}")
        tasks_list = raw_tasks if isinstance(raw_tasks, list) else []
        priv = self.rt.ledger.list_private_identifiers()

        payload_out = {
            "ok": True,
            "run": {
                "run_id": str(rrow["run_id"]),
                "session_id": str(rrow["session_id"]),
                "plan_id": str(rrow["plan_id"]),
                "plan_sha256": str(rrow["plan_sha256"]),
                "backend": str(rrow["backend"]),
                "evidence_tier": str(rrow["evidence_tier"]),
                "status": str(rrow["status"]),
                "receipt_sha256": rrow["receipt_sha256"],
                "receipt": self._scrub_value(receipt, priv=priv),
                "created_at": str(rrow["created_at"]),
                "updated_at": str(rrow["updated_at"]),
            },
            "tasks": self._scrub_value(tasks_list, priv=priv),
            "clinical_release_allowed": False,
        }
        return Response(canonical_json_bytes(payload_out), media_type="application/json")

    async def reviews_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
            data = parse_strict_json(await request.body())
        except (PermissionError, ValueError) as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        if not isinstance(data, dict):
            return self._err(400, "INVALID_JSON", "Object payload expected")
        for req_k in ("aim_id", "run_id", "claim_type", "requested_tier"):
            if not data.get(req_k):
                return self._err(400, "MISSING_FIELDS", f"{req_k} required")
        claim_type_raw = str(data["claim_type"])
        if claim_type_raw not in _VALID_CLAIM_TYPES:
            return self._err(
                400, "INVALID_CLAIM_TYPE", f"Unsupported claim_type: {claim_type_raw!r}"
            )
        try:
            report = self.rt.ops.run_critic_review(
                session_id=sid,
                aim_id=str(data["aim_id"]),
                run_id=str(data["run_id"]),
                claim_type=claim_type_raw,  # type: ignore[arg-type]
                requested_tier=data["requested_tier"],
                design_kind=str(data.get("design_kind", "observational")),
                table_id=str(data["table_id"]) if data.get("table_id") else None,
                external_table_id=str(data["external_table_id"])
                if data.get("external_table_id")
                else None,
                lodo_table_id=str(data["lodo_table_id"]) if data.get("lodo_table_id") else None,
                lodo_fits=dict(data["lodo_fits"]) if data.get("lodo_fits") else None,
                empty_droplet_counts=dict(data["empty_droplet_counts"])
                if data.get("empty_droplet_counts")
                else None,
                library_depths=[float(x) for x in data["library_depths"]]
                if data.get("library_depths")
                else None,
                group_labels=[str(x) for x in data["group_labels"]]
                if data.get("group_labels")
                else None,
                donor_proportions=dict(data["donor_proportions"])
                if data.get("donor_proportions")
                else None,
                null_table_id=str(data["null_table_id"]) if data.get("null_table_id") else None,
            )
        except PermissionError as exc:
            return self._err(403, "REVIEW_DENIED", str(exc))
        except KeyError as exc:
            return self._err(404, "NOT_FOUND", str(exc))
        except Exception as exc:
            return self._err(400, "REVIEW_FAILED", str(exc))
        self.rt.push_studio_event(sid, "critic_reviewed", report)
        return JSONResponse({"ok": True, "review": report, "clinical_release_allowed": False})

    def _prepare_session_upload_dest(
        self, sid: str, raw_name: str
    ) -> tuple[Path, Path, bool] | JSONResponse:
        uploads_root = self.rt.uploads_dir.resolve()
        session_dir = self.rt.uploads_dir / sid
        if session_dir.is_symlink():
            return self._err(
                400, "INVALID_UPLOAD_DIR", "Session upload directory cannot be a symlink"
            )
        created_session_dir = not session_dir.exists()
        session_dir.mkdir(mode=0o700, parents=False, exist_ok=True)
        os.chmod(session_dir, 0o700)
        session_dir_resolved = session_dir.resolve()
        if session_dir_resolved.parent != uploads_root:
            return self._err(
                400, "INVALID_SESSION_ID", "Session upload directory escapes upload vault"
            )
        dest = (session_dir_resolved / f"{uuid.uuid4().hex[:8]}_{raw_name}").resolve()
        if dest.parent != session_dir_resolved or not dest.is_relative_to(session_dir_resolved):
            return self._err(400, "INVALID_FILENAME", "Upload path escapes upload vault")
        return session_dir, dest, created_session_dir

    async def _read_bounded_upload_body(self, request: Request) -> bytes | JSONResponse:
        content_len = request.headers.get("content-length")
        if content_len is not None:
            try:
                parsed_len = int(content_len)
            except ValueError:
                return self._err(400, "INVALID_CONTENT_LENGTH", "Content-Length must be an integer")
            if parsed_len < 0:
                return self._err(
                    400, "INVALID_CONTENT_LENGTH", "Content-Length must be nonnegative"
                )
            if parsed_len > self.rt.max_upload_bytes:
                return self._err(413, "PAYLOAD_TOO_LARGE", "Upload exceeds size cap")
        chunks: list[bytes] = []
        total = 0
        try:
            async for chunk in request.stream():
                total += len(chunk)
                if total > self.rt.max_upload_bytes:
                    raise _PayloadTooLargeError()
                chunks.append(chunk)
        except _PayloadTooLargeError:
            return self._err(413, "PAYLOAD_TOO_LARGE", "Upload exceeds size cap")
        if total == 0:
            return self._err(400, "EMPTY_UPLOAD", "Uploaded file is empty")
        return b"".join(chunks)

    async def upload_artifact(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_SESSION_ID", str(exc))
        if not self._session_exists(sid):
            return self._err(404, "NOT_FOUND", "Unknown session")
        body = await self._read_bounded_upload_body(request)
        if isinstance(body, JSONResponse):
            return body
        raw_name = _sanitize_upload_filename(request.headers.get("x-filename"))
        prep = self._prepare_session_upload_dest(sid, raw_name)
        if isinstance(prep, JSONResponse):
            return prep
        session_dir, dest, created_session_dir = prep
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, body)
        finally:
            os.close(fd)
        try:
            return self._register_uploaded_file(sid, dest, raw_name, len(body))
        except Exception as exc:
            dest.unlink(missing_ok=True)
            if created_session_dir:
                try:
                    session_dir.rmdir()
                except OSError:
                    pass
            return self._err(400, "UPLOAD_INVALID", str(exc))

    def _register_uploaded_file(
        self, sid: str, dest: Path, raw_name: str, total_bytes: int
    ) -> JSONResponse:
        aid = f"art_{uuid.uuid4().hex[:12]}"
        rel = dest.relative_to(self.rt.workspace).as_posix()
        digest = sha256_bytes(dest.read_bytes())
        low = raw_name.lower()
        is_tab = low.endswith((".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc"))
        if is_tab:
            df_tab = read_tabular_file(dest)
            if df_tab.empty or len(df_tab.columns) == 0:
                raise ValueError("Uploaded tabular file contains no data rows")
            if is_de_result_columns(df_tab.columns):
                meas_class = "derived_result"
                c1 = False
                fmt = (
                    "parquet"
                    if low.endswith((".parquet", ".pq"))
                    else (
                        "arrow"
                        if low.endswith((".arrow", ".ipc"))
                        else ("tsv" if low.endswith(".tsv") else "csv")
                    )
                )
                meta: dict[str, Any] = {
                    "n_rows": int(len(df_tab)),
                    "columns": [str(c) for c in df_tab.columns],
                }
            else:
                try:
                    insp = inspect_expression_artifact(dest)
                    meas_class = insp.measurement_class
                    c1 = insp.count_1_verified
                    fmt = insp.format
                    meta = {
                        "n_obs": insp.n_obs,
                        "n_vars": insp.n_vars,
                        "selected_layer": insp.selected_layer,
                    }
                except ValueError:
                    if low.endswith((".csv", ".tsv")):
                        meas_class = "metadata_only"
                        c1 = False
                        fmt = "tsv" if low.endswith(".tsv") else "csv"
                        meta = {
                            "n_rows": int(len(df_tab)),
                            "columns": [str(c) for c in df_tab.columns],
                        }
                    else:
                        meas_class = "derived_result"
                        c1 = False
                        fmt = raw_name.rsplit(".", 1)[-1]
                        meta = {"bytes": total_bytes}
        elif low.endswith(".h5ad"):
            insp = inspect_expression_artifact(dest)
            meas_class = insp.measurement_class
            c1 = insp.count_1_verified
            fmt = insp.format
            meta = {
                "n_obs": insp.n_obs,
                "n_vars": insp.n_vars,
                "selected_layer": insp.selected_layer,
            }
        else:
            meas_class = "derived_result"
            c1 = False
            fmt = raw_name.rsplit(".", 1)[-1] if "." in raw_name else "bin"
            meta = {"bytes": total_bytes}
        self._record_uploaded_sensitive_ids(dest, low)
        self.rt.ledger.register_artifact(
            artifact_id=aid,
            session_id=sid,
            relative_path=rel,
            sha256=digest,
            fmt=fmt,
            measurement_class=meas_class,
            count_1_verified=c1,
            tainted_noncount=not c1,
            privacy_class="private",
            source_lane="intake",
            metadata=meta,
        )
        self.rt.push_studio_event(sid, "artifact_uploaded", {"artifact_id": aid, "path": rel})
        return JSONResponse(
            {
                "ok": True,
                "artifact_id": aid,
                "relative_path": rel,
                "sha256": digest,
                "measurement_class": meas_class,
                "count_1_verified": c1,
                "clinical_release_allowed": False,
            }
        )

    def _record_uploaded_sensitive_ids(self, dest: Path, low: str) -> None:
        if low.endswith(".h5ad"):
            adata = ad.read_h5ad(dest, backed="r")
            try:
                if not adata.obs.empty:
                    self.rt.ops.record_sensitive_ids_from_df(adata.obs)
            finally:
                adata.file.close()
        elif low.endswith((".csv", ".tsv", ".parquet", ".pq", ".arrow", ".ipc")):
            self.rt.ops.record_sensitive_ids_from_df(read_tabular_file(dest))

    async def table_stream(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        path, _ = verified
        try:
            df_loaded = read_tabular_file(path)
        except ValueError:
            return self._err(400, "UNSUPPORTED_TABLE", "Artifact is not tabular")
        total_rows = int(len(df_loaded))

        want_fmt = request.query_params.get("format", "")
        want_arrow = want_fmt == "arrow" or "application/vnd.apache.arrow.stream" in (
            request.headers.get("accept") or ""
        )
        if want_arrow:
            try:
                table = pa.Table.from_pandas(df_loaded, preserve_index=False)
            except (pa.ArrowInvalid, pa.ArrowTypeError, TypeError, ValueError) as exc:
                return self._err(400, "UNSUPPORTED_TABLE", str(exc))
            buf = io.BytesIO()
            with pa_ipc.new_stream(buf, table.schema) as writer:
                writer.write_table(table)
            return Response(buf.getvalue(), media_type="application/vnd.apache.arrow.stream")

        if want_fmt == "volcano_columns":
            df_capped = df_loaded.iloc[:50_000]
            cols_out: dict[str, Any] = {
                "ok": True,
                "total_rows": total_rows,
                "returned_rows": int(len(df_capped)),
                "clinical_release_allowed": False,
            }
            for cname in ("feature_id", "effect", "p_value", "q_value"):
                if cname in df_capped.columns:
                    cols_out[cname] = sanitize_finite_value(
                        _sanitize_json_value(df_capped[cname].tolist())
                    )
            return Response(canonical_json_bytes(cols_out), media_type="application/json")

        df_view = df_loaded.copy()
        search = (request.query_params.get("search") or "").strip().lower()
        if search and "feature_id" in df_view.columns:
            df_view = df_view[
                df_view["feature_id"].astype(str).str.lower().str.contains(search, regex=False)
            ]
        order_by = request.query_params.get("order_by")
        if order_by and order_by in df_view.columns:
            desc = request.query_params.get("desc", "false").lower() == "true"
            try:
                df_view = df_view.sort_values(by=order_by, ascending=not desc, na_position="last")
            except (TypeError, ValueError) as exc:
                return self._err(
                    400, "UNSORTABLE_COLUMN", f"Cannot sort by column {order_by!r}: {exc}"
                )

        try:
            offset = max(0, int(request.query_params.get("offset", "0")))
            limit = max(1, min(200, int(request.query_params.get("limit", "100"))))
        except ValueError:
            return self._err(400, "INVALID_PAGINATION", "offset and limit must be integers")
        raw_rows = df_view.iloc[offset : offset + limit].to_dict(orient="records")
        sliced_rows = sanitize_finite_records(
            [{str(k): _sanitize_json_value(v) for k, v in r.items()} for r in raw_rows]
        )
        return Response(
            canonical_json_bytes(
                {
                    "ok": True,
                    "total_rows": total_rows,
                    "matched_rows": int(len(df_view)),
                    "offset": offset,
                    "limit": limit,
                    "rows": sliced_rows,
                    "clinical_release_allowed": False,
                }
            ),
            media_type="application/json",
        )

    async def embedding_stream(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        path, _ = verified
        try:
            limit = max(1, min(250_000, int(request.query_params.get("limit", "100000"))))
        except ValueError:
            return self._err(400, "INVALID_LIMIT", "limit must be an integer")
        if path.name.lower().endswith(".h5ad"):
            try:
                emb = _extract_h5ad_embedding(
                    path, limit=limit, color_override=request.query_params.get("color_col")
                )
            except ValueError as exc:
                return self._err(400, "INVALID_EMBEDDING", str(exc))
            return Response(
                canonical_json_bytes(
                    {
                        "ok": True,
                        "artifact_id": aid,
                        "total_rows": emb["total_rows"],
                        "returned_rows": len(emb["x_list"]),
                        "x_col": emb["x_col"],
                        "y_col": emb["y_col"],
                        "color_col": emb["color_col"],
                        "clusters": emb["clusters"],
                        "x": sanitize_finite_value(emb["x_list"]),
                        "y": sanitize_finite_value(emb["y_list"]),
                        "cluster_codes": emb["cluster_codes"],
                        "clinical_release_allowed": False,
                    }
                ),
                media_type="application/json",
            )
        try:
            df = read_tabular_file(path)
            x_col, y_col, color_col = _pick_embedding_columns(
                df,
                x_override=request.query_params.get("x_col"),
                y_override=request.query_params.get("y_col"),
                color_override=request.query_params.get("color_col"),
            )
        except ValueError as exc:
            return self._err(400, "INVALID_EMBEDDING", str(exc))

        total_rows = int(len(df))
        sliced = df.iloc[:limit]
        x_vals = pd.to_numeric(sliced[x_col], errors="coerce").to_numpy(dtype=float)
        y_vals = pd.to_numeric(sliced[y_col], errors="coerce").to_numpy(dtype=float)
        finite_mask = np.isfinite(x_vals) & np.isfinite(y_vals)
        x_list = x_vals[finite_mask].tolist()
        y_list = y_vals[finite_mask].tolist()

        clusters: list[str] = []
        cluster_codes: list[int] = []
        if color_col is not None:
            cats = pd.Categorical(sliced.loc[finite_mask, color_col].astype(str))
            clusters = [str(c) for c in cats.categories]
            cluster_codes = [int(c) if int(c) >= 0 else 0 for c in cats.codes]
        else:
            clusters = ["all"]
            cluster_codes = [0] * len(x_list)

        return Response(
            canonical_json_bytes(
                {
                    "ok": True,
                    "artifact_id": aid,
                    "total_rows": total_rows,
                    "returned_rows": len(x_list),
                    "x_col": x_col,
                    "y_col": y_col,
                    "color_col": color_col,
                    "clusters": clusters,
                    "x": sanitize_finite_value(x_list),
                    "y": sanitize_finite_value(y_list),
                    "cluster_codes": cluster_codes,
                    "clinical_release_allowed": False,
                }
            ),
            media_type="application/json",
        )

    async def export_figure(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
            data = parse_strict_json(await request.body())
        except (PermissionError, ValueError) as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        if not isinstance(data, dict) or not data.get("artifact_id"):
            return self._err(400, "INVALID_JSON", "Object with artifact_id expected")
        if _FORBIDDEN_EXPORT_HEADER_KEYS & data.keys():
            return self._err(
                400,
                "HEADER_OVERRIDE_FORBIDDEN",
                "Caller cannot override server-derived epistemic header fields",
            )
        aid = str(data["artifact_id"])
        raw_fmt = data.get("format", "svg")
        if not isinstance(raw_fmt, str) or raw_fmt not in {"svg", "pdf", "png"}:
            return self._err(400, "BAD_FORMAT", "format must be svg, pdf, or png")
        fmt: ExportFormat = raw_fmt  # type: ignore[assignment]
        raw_chart = data.get("chart_type", "volcano")
        if not isinstance(raw_chart, str) or raw_chart not in {
            "volcano",
            "ma",
            "violin_kde",
            "umap_scatter",
            "spatial_scatter",
            "dotplot",
            "heatmap",
            "forest_ci",
        }:
            return self._err(400, "BAD_CHART_TYPE", "Unsupported chart_type")
        chart_type: ChartType = raw_chart  # type: ignore[assignment]

        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        src, expected_sha = verified
        try:
            df = read_tabular_file(src)
        except ValueError as exc:
            return self._err(400, "UNSUPPORTED_TABLE", str(exc))
        with self.rt.ledger.transaction() as conn:
            arow = conn.execute(
                "SELECT metadata_json FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                (sid, aid),
            ).fetchone()
        art_meta: dict[str, Any] = {}
        if arow is not None and arow["metadata_json"]:
            parsed_meta = parse_strict_json(str(arow["metadata_json"]))
            if isinstance(parsed_meta, dict):
                art_meta = parsed_meta

        x_field = str(data["x_field"]) if data.get("x_field") else None
        y_field = str(data["y_field"]) if data.get("y_field") else None
        if chart_type == "violin_kde" and y_field is None:
            return self._err(400, "MISSING_REQUIRED_FIELD", "violin_kde export requires y_field")

        # Epistemic headers MUST be derived from verified ledger records, never request payload.
        try:
            header = self.rt.ops.derive_plot_epistemic_header(
                session_id=sid,
                aim_id=str(data["aim_id"]) if data.get("aim_id") else None,
                run_id=str(data["run_id"]) if data.get("run_id") else None,
                df=df,
                artifact_metadata=art_meta,
                artifact_id=aid,
                artifact_sha256=expected_sha,
            )
        except PermissionError as exc:
            return self._err(403, "EXPORT_DENIED", str(exc))
        plot_id = f"plt_{uuid.uuid4().hex[:10]}"
        out_path = self.rt.exports_dir / f"{plot_id}.{fmt}"
        try:
            spec = PlotSpecV2(
                plot_id=plot_id,
                chart_type=chart_type,
                title=str(data.get("title") or "Studio Export"),
                data_artifact_sha256=expected_sha,
                x_field=x_field,
                y_field=y_field,
                feature_field=str(data["feature_field"]) if data.get("feature_field") else None,
                group_field=str(data["group_field"]) if data.get("group_field") else None,
                color_field=str(data["color_field"]) if data.get("color_field") else None,
                epistemic_header=header,
            )
            exp = export_publication_figure(
                spec,
                output_path=out_path,
                fmt=fmt,
                data=src,
                dpi=300,
                verify_data_sha256=True,
            )
        except (KeyError, ValueError, TypeError) as exc:
            out_path.unlink(missing_ok=True)
            out_path.with_suffix(f".{fmt}.provenance.json").unlink(missing_ok=True)
            return self._err(400, "EXPORT_FAILED", str(exc))
        self.rt.ops.register_derived_artifact(
            artifact_id=plot_id,
            session_id=sid,
            path=out_path,
            fmt=fmt,
            source_lane="export",
            measurement_class="plot_spec",
            metadata={
                "source_artifact_id": aid,
                "title": spec.title,
                "chart_type": chart_type,
                "evidence_level": header.evidence_level,
                "epistemic_status": header.epistemic_status,
            },
        )
        self.rt.push_studio_event(sid, "figure_exported", {"plot_id": spec.plot_id, "format": fmt})
        return JSONResponse(
            {
                "ok": True,
                "artifact_id": plot_id,
                "plot_id": spec.plot_id,
                "output_path": out_path.relative_to(self.rt.workspace).as_posix(),
                "figure_sha256": exp["figure_sha256"],
                "provenance_sha256": exp["provenance_sha256"],
                "epistemic_header": header.model_dump(mode="json"),
                "clinical_release_allowed": False,
            }
        )

    async def sse_events(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_SESSION_ID", str(exc))
        if not self._session_exists(sid):
            return self._err(404, "NOT_FOUND", "Unknown session")
        q = self.rt.subscribe_events()

        async def _stream() -> AsyncIterator[bytes]:
            try:
                ready = {
                    "event": "connected",
                    "session_id": sid,
                    "clinical_release_allowed": False,
                }
                yield f"event: connected\ndata: {json.dumps(ready)}\n\n".encode()
                while not await request.is_disconnected():
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=5.0)
                        if item.get("session_id") in {sid, "_workspace"}:
                            yield f"event: studio\ndata: {json.dumps(item)}\n\n".encode()
                    except TimeoutError:
                        yield b": keepalive\n\n"
            finally:
                self.rt.unsubscribe_events(q)

        return StreamingResponse(_stream(), media_type="text/event-stream")


def create_studio_app(
    runtime: StudioRuntime,
    *,
    static_dir: Path = STATIC_DIR,
) -> Starlette:
    """Create the hardened Companion Research Studio Starlette ASGI app."""
    h = _StudioHandlers(runtime, static_dir)
    routes: list[Route | Mount] = [
        Route("/", h.index_page, methods=["GET"]),
        Route("/api/health", h.health, methods=["GET"]),
        Route("/api/bootstrap", h.bootstrap, methods=["POST"]),
        Route("/api/logout", h.logout, methods=["POST"]),
        Route("/api/workspace", h.workspace_info, methods=["GET"]),
        Route("/api/sessions", h.sessions_endpoint, methods=["GET", "POST"]),
        Route("/api/sessions/{session_id}", h.session_detail, methods=["GET"]),
        Route("/api/sessions/{session_id}/report", h.session_report, methods=["GET"]),
        Route("/api/sessions/{session_id}/figures/{artifact_id}", h.figure_asset, methods=["GET"]),
        Route("/api/sessions/{session_id}/package.zip", h.session_package, methods=["GET"]),
        Route("/api/sessions/{session_id}/aims", h.aims_endpoint, methods=["POST"]),
        Route(
            "/api/sessions/{session_id}/aims/{aim_id}/transition",
            h.aim_transition_endpoint,
            methods=["POST"],
        ),
        Route("/api/sessions/{session_id}/plans", h.plans_endpoint, methods=["POST"]),
        Route("/api/sessions/{session_id}/runs", h.runs_endpoint, methods=["POST"]),
        Route("/api/sessions/{session_id}/runs/{run_id}", h.run_detail, methods=["GET"]),
        Route("/api/sessions/{session_id}/reviews", h.reviews_endpoint, methods=["POST"]),
        Route("/api/sessions/{session_id}/upload", h.upload_artifact, methods=["POST"]),
        Route("/api/sessions/{session_id}/table/{artifact_id}", h.table_stream, methods=["GET"]),
        Route(
            "/api/sessions/{session_id}/embedding/{artifact_id}",
            h.embedding_stream,
            methods=["GET"],
        ),
        Route("/api/sessions/{session_id}/export", h.export_figure, methods=["POST"]),
        Route("/api/sessions/{session_id}/events", h.sse_events, methods=["GET"]),
    ]
    assets_dir = static_dir / "assets"
    if assets_dir.exists():
        routes.append(Mount("/assets", app=StaticFiles(directory=str(assets_dir)), name="assets"))

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            runtime.close()

    app = Starlette(routes=routes, lifespan=_lifespan)
    app.add_middleware(_LoopbackSecurityMiddleware)
    return app


def serve_studio(
    *,
    workspace: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    read_only: bool | None = None,
) -> None:
    """Launch Companion Research Studio strictly bound to loopback interface."""
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("Companion Research Studio can ONLY bind loopback addresses")
    ws = canonical_workspace_path(workspace)
    policy = load_workspace_policy(ws)
    effective_read_only = (
        (policy.workspace_mode == "public_only") if read_only is None else bool(read_only)
    )
    runtime = StudioRuntime(workspace=ws, read_only=effective_read_only)
    origin = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    try:
        code = runtime.issue_bootstrap_code(origin)
        default_sid: str | None = None
        with runtime.ledger.transaction() as conn:
            srow = conn.execute(
                "SELECT session_id FROM sessions WHERE session_id != '_workspace' "
                "ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if srow is not None:
                default_sid = str(srow["session_id"])
        startup_info: dict[str, Any] = {
            "studio_url": origin,
            "bootstrap_code": code,
            "workspace_mode": runtime.policy.workspace_mode,
            "read_only": runtime.read_only,
            "clinical_release_allowed": False,
        }
        if default_sid:
            startup_info["default_session_id"] = default_sid
            startup_info["report_url"] = f"{origin}/?session_id={default_sid}&view=overview"
        sys.stdout.write(json.dumps(startup_info) + "\n")
        sys.stdout.flush()
        app = create_studio_app(runtime)
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        runtime.close()
