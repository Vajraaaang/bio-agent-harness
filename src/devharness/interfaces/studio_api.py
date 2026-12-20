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
import anyio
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
    canonical_json_str,
    parse_strict_json,
    sha256_bytes,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import backtrack_branch, evaluate_stopping, fork_branch
from devharness.custody.fs import canonical_workspace_path
from devharness.custody.handoff import HandoffCodes, loopback_origin
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy, load_workspace_policy
from devharness.interfaces.mcp_diagnostics import TextScrubber, scrub_sensitive_text
from devharness.interfaces.retirement import (
    acknowledged,
    compute_withdrawals,
    current_artifact_rows,
    display_record,
    historical,
    mark_withdrawn,
    mark_withdrawn_seals,
    require_current,
    retired_run,
    retired_session,
)
from devharness.interfaces.studio_report import (
    build_plotly_spec_for_artifact,
    build_session_package_zip,
    build_session_report,
    load_vendored_plotly_bytes,
    read_provenance_sidecar,
    render_plotly_iframe_html,
    sort_dataframe_naturally,
    verified_studio_rows,
    verify_saved_figure,
)
from devharness.interfaces.workspace_ops import (
    SENSITIVE_PII_KEYS,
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
_VALID_CHART_TYPES = frozenset(get_args(ChartType))
_SAFE_BRANCH_ID_RE = re.compile(r"^[A-Za-z0-9_:-]{1,96}$")
_TEXT_ARTIFACT_EXTS = frozenset(
    {".py", ".r", ".sh", ".json", ".md", ".txt", ".csv", ".tsv", ".yml", ".yaml"}
)
_MAX_TEXT_PREVIEW_BYTES = 256 * 1024
_MAX_JSON_POST_BYTES = 1024 * 1024
_INVISIBLE_KEY_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\u061c\u034f\u00ad\ufeff\x00-\x1f\x7f]"
)
_SENSITIVE_FIELD_KEYS = SENSITIVE_PII_KEYS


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
        try:
            fval = float(cleaned)
        except ValueError:
            continue
        if not math.isfinite(fval):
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


def _redact_sensitive_field_value(
    val: Any,
    *,
    scrubber: TextScrubber,
) -> Any:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        return [_redact_sensitive_field_value(x, scrubber=scrubber) for x in val]
    if isinstance(val, np.ndarray):
        return [_redact_sensitive_field_value(x, scrubber=scrubber) for x in val.tolist()]
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in val.items():
            ks = str(k)
            safe_k = scrubber.scrub(ks) if ks else ""
            out[safe_k] = _redact_sensitive_field_value(v, scrubber=scrubber)
        return out
    return "[REDACTED_PII]"


def _scrub_str_cached(
    text: str,
    *,
    scrubber: TextScrubber,
    str_cache: dict[str, str],
) -> str:
    if not text:
        return ""
    hit = str_cache.get(text)
    if hit is not None:
        return hit
    cleaned = scrubber.scrub(text)
    str_cache[text] = cleaned
    return cleaned


def _scrub_str_list_batch(
    items: list[str],
    *,
    scrubber: TextScrubber,
    str_cache: dict[str, str],
) -> list[str]:
    out: list[str] = []
    chunk_size = 400
    for start in range(0, len(items), chunk_size):
        chunk = items[start : start + chunk_size]
        missing = [s for s in chunk if s and s not in str_cache]
        if missing and all("\n" not in s and "\r" not in s for s in missing):
            uniq = list(dict.fromkeys(missing))
            joined = "\n".join(uniq)
            scrubbed_joined = scrubber.scrub(joined)
            parts = scrubbed_joined.split("\n")
            if len(parts) == len(uniq):
                for raw_s, clean_s in zip(uniq, parts, strict=True):
                    str_cache[raw_s] = clean_s
        for s in chunk:
            out.append(_scrub_str_cached(s, scrubber=scrubber, str_cache=str_cache))
    return out


def _scrub_scalar(
    obj: Any,
    *,
    scrubber: TextScrubber,
    priv_tokens: frozenset[str],
    str_cache: dict[str, str] | None = None,
) -> Any:
    if isinstance(obj, str):
        if str_cache is not None:
            return _scrub_str_cached(obj, scrubber=scrubber, str_cache=str_cache)
        return scrubber.scrub(obj) if obj else ""
    if isinstance(obj, (bytes, bytearray, memoryview)):
        decoded = _decode_bytes_json(obj)
        return scrubber.scrub(decoded) if decoded else ""
    if isinstance(obj, (int, np.integer)):
        iv = int(obj)
        return "[REDACTED_UNIT]" if _matches_private_numeric(iv, priv_tokens) else iv
    if isinstance(obj, (float, np.floating, decimal.Decimal)):
        fv = float(obj) if not isinstance(obj, decimal.Decimal) or obj.is_finite() else math.nan
        if not math.isfinite(fv):
            return None
        return "[REDACTED_UNIT]" if _matches_private_numeric(fv, priv_tokens) else fv
    return sanitize_finite_value(_sanitize_json_value(obj))


def _scrub_list(
    seq: list[Any] | tuple[Any, ...],
    *,
    workspace: Path,
    priv: list[str],
    priv_tokens: frozenset[str],
    max_length: int | None,
    preserve_api_routes: bool,
    scrubber: TextScrubber,
    key_scrubber: TextScrubber,
    str_cache: dict[str, str],
) -> list[Any]:
    if seq and not priv_tokens and all(type(x) is float or type(x) is int for x in seq):
        return [x if (type(x) is int or math.isfinite(x)) else None for x in seq]
    if max_length is None and len(seq) >= 32 and all(type(x) is str for x in seq):
        return _scrub_str_list_batch(list(seq), scrubber=scrubber, str_cache=str_cache)
    return [
        _scrub_studio_value(
            x,
            workspace=workspace,
            priv=priv,
            _priv_tokens=priv_tokens,
            _str_cache=str_cache,
            _scrubber=scrubber,
            _key_scrubber=key_scrubber,
            max_length=max_length,
            preserve_api_routes=preserve_api_routes,
        )
        for x in seq
    ]


def _scrub_studio_value(
    obj: Any,
    *,
    workspace: Path,
    priv: list[str],
    _priv_tokens: frozenset[str] | None = None,
    _str_cache: dict[str, str] | None = None,
    _scrubber: TextScrubber | None = None,
    _key_scrubber: TextScrubber | None = None,
    max_length: int | None = 400,
    preserve_api_routes: bool = False,
) -> Any:
    priv_tokens = _build_numeric_priv_tokens(priv) if _priv_tokens is None else _priv_tokens
    str_cache = {} if _str_cache is None else _str_cache
    scrubber = (
        TextScrubber(
            workspace=workspace,
            private_identifiers=priv,
            max_length=max_length,
            preserve_api_routes=preserve_api_routes,
        )
        if _scrubber is None
        else _scrubber
    )
    key_scrubber = (
        (
            scrubber
            if max_length == 400 and not preserve_api_routes
            else TextScrubber(workspace=workspace, private_identifiers=priv)
        )
        if _key_scrubber is None
        else _key_scrubber
    )
    if obj is None or obj is pd.NA or obj is pd.NaT:
        return None
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return _scrub_list(
            obj.tolist(),
            workspace=workspace,
            priv=priv,
            priv_tokens=priv_tokens,
            max_length=max_length,
            preserve_api_routes=preserve_api_routes,
            scrubber=scrubber,
            key_scrubber=key_scrubber,
            str_cache=str_cache,
        )
    if isinstance(obj, (list, tuple)):
        return _scrub_list(
            obj,
            workspace=workspace,
            priv=priv,
            priv_tokens=priv_tokens,
            max_length=max_length,
            preserve_api_routes=preserve_api_routes,
            scrubber=scrubber,
            key_scrubber=key_scrubber,
            str_cache=str_cache,
        )
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            raw_k = str(k)
            safe_k = _scrub_str_cached(raw_k, scrubber=scrubber, str_cache=str_cache)
            if _is_sensitive_field_key(raw_k):
                out[safe_k] = _redact_sensitive_field_value(v, scrubber=key_scrubber)
            else:
                out[safe_k] = _scrub_studio_value(
                    v,
                    workspace=workspace,
                    priv=priv,
                    _priv_tokens=priv_tokens,
                    _str_cache=str_cache,
                    _scrubber=scrubber,
                    _key_scrubber=key_scrubber,
                    max_length=max_length,
                    preserve_api_routes=preserve_api_routes,
                )
        return out
    return _scrub_scalar(
        obj,
        scrubber=scrubber,
        priv_tokens=priv_tokens,
        str_cache=str_cache,
    )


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
        if "X-Frame-Options" not in response.headers:
            response.headers["X-Frame-Options"] = "DENY"
        if "Cache-Control" not in response.headers:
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
                "frame-src 'self'; "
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
            if self._stop_relay.is_set():
                break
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
        priv = self.ledger.list_private_identifiers()
        scrubbed_payload = _scrub_studio_value(
            payload,
            workspace=self.workspace,
            priv=priv,
            max_length=None,
            preserve_api_routes=True,
        )
        evt = {
            "event_id": f"sevt-{uuid.uuid4().hex[:10]}",
            "session_id": session_id,
            "kind": kind,
            "payload": scrubbed_payload,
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


_H5AD_COLOR_PRIORITY = (
    "celltypes",
    "cell_type",
    "predicted_labels",
    "cluster",
    "leiden",
    "louvain",
    "age",
    "stage",
    "condition",
    "arm",
    "batch",
)


def _available_categorical_cols(df: pd.DataFrame, *, exclude: set[str] | None = None) -> list[str]:
    excl = exclude or set()
    prioritized: list[str] = []
    other: list[str] = []
    for col in df.columns:
        cname = str(col)
        if cname in excl:
            continue
        series = df[col]
        is_cat = (
            isinstance(series.dtype, pd.CategoricalDtype)
            or pd.api.types.is_object_dtype(series)
            or pd.api.types.is_string_dtype(series)
            or pd.api.types.is_bool_dtype(series)
        )
        if not is_cat:
            continue
        try:
            nunique = int(series.nunique(dropna=True))
        except Exception:
            continue
        if nunique < 1 or nunique > 64:
            continue
        if cname in _H5AD_COLOR_PRIORITY:
            prioritized.append(cname)
        else:
            other.append(cname)
    prio_sorted = sorted(
        prioritized,
        key=lambda c: _H5AD_COLOR_PRIORITY.index(c) if c in _H5AD_COLOR_PRIORITY else 999,
    )
    return (prio_sorted + sorted(other))[:24]


def _ordered_json_bytes(value: Any) -> bytes:
    """Serialize finite JSON while preserving dict insertion order (e.g. CSV column order)."""
    cleaned = sanitize_finite_value(value)
    return json.dumps(cleaned, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _extract_h5ad_embedding(
    path: Path,
    *,
    limit: int,
    color_override: str | None,
    obsm_key_override: str | None = None,
) -> dict[str, Any]:
    adata = ad.read_h5ad(path, backed="r")
    try:
        total_rows = int(adata.n_obs)
        obsm_keys = [str(k) for k in adata.obsm.keys()]
        available_obsm: list[str] = []
        for k in obsm_keys:
            try:
                shape = getattr(adata.obsm[k], "shape", None)
                if shape is not None and len(shape) == 2 and int(shape[1]) >= 2:
                    available_obsm.append(k)
            except Exception:
                continue
        chosen_key: str | None = (
            obsm_key_override if obsm_key_override and obsm_key_override in available_obsm else None
        )
        if chosen_key is None:
            for cand in ("X_umap", "umap", "X_spatial", "spatial", "X_tsne", "X_pca"):
                if cand in available_obsm:
                    chosen_key = cand
                    break
        if chosen_key is None and available_obsm:
            chosen_key = available_obsm[0]
        if chosen_key is None:
            raise ValueError("H5AD artifact has no obsm embedding coordinates")
        coords = np.asarray(adata.obsm[chosen_key][:limit], dtype=float)
        if coords.ndim != 2 or coords.shape[1] < 2:
            raise ValueError(f"H5AD obsm[{chosen_key!r}] must have at least 2 columns")
        x_vals = coords[:, 0]
        y_vals = coords[:, 1]
        finite_mask = np.isfinite(x_vals) & np.isfinite(y_vals)
        obs_df = adata.obs.iloc[: len(x_vals)]
        available_colors = _available_categorical_cols(obs_df)
        color_col: str | None = None
        if color_override and color_override in obs_df.columns:
            color_col = color_override
        else:
            for cand in _H5AD_COLOR_PRIORITY:
                if cand in obs_df.columns:
                    color_col = cand
                    break
            if color_col is None and available_colors:
                color_col = available_colors[0]
        if color_col is not None:
            raw_series = obs_df.loc[finite_mask, color_col]
            filled = raw_series.astype(object).where(raw_series.notna(), "unassigned").astype(str)
            cats = pd.Categorical(filled)
            clusters = [str(c) for c in cats.categories]
            cluster_codes = [int(c) if int(c) >= 0 else 0 for c in cats.codes]
        else:
            clusters = ["all"]
            cluster_codes = [0] * int(finite_mask.sum())
        return {
            "total_rows": total_rows,
            "obsm_key": chosen_key,
            "available_obsm_keys": available_obsm,
            "available_color_cols": available_colors,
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
        "evidence_tier",
        "claim_tier",
        "calibration_status",
        "epistemic_header",
        "epistemic_status",
        "biological_unit_count",
        "observation_count",
        "tested_universe_size",
        "n_failed",
        "clinical_release_allowed",
    }
)


def _filter_table_search(df_view: pd.DataFrame, search: str) -> pd.DataFrame:
    if not search:
        return df_view
    if "feature_id" in df_view.columns:
        return df_view[
            df_view["feature_id"].astype(str).str.lower().str.contains(search, regex=False)
        ]
    mask = pd.Series(False, index=df_view.index)
    for col in df_view.columns:
        mask = mask | df_view[col].astype(str).str.lower().str.contains(search, regex=False)
    return df_view[mask]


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
            result = self.rt.ops.resolve_artifact(aid, session_id=sid)
            self.rt.ops.verify_display_families(sid, aid)
            verify_saved_figure(self.rt.ops, sid, aid, result[0])
            return result
        except KeyError as exc:
            return self._err(404, "NOT_FOUND", str(exc))
        except FileNotFoundError as exc:
            return self._err(404, "MISSING_FILE", str(exc))
        except PermissionError as exc:
            return self._err(409, "INTEGRITY_ERROR", str(exc))
        except (ValueError, RuntimeError, sqlite3.Error):
            # Relational or DAG inconsistency may be found before a table is opened.
            return JSONResponse(
                {"ok": False, "error_code": "INTEGRITY_ERROR", "clinical_release_allowed": False},
                status_code=409,
            )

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

    async def _read_bounded_json_body(
        self, request: Request, *, max_bytes: int = _MAX_JSON_POST_BYTES
    ) -> tuple[Any, JSONResponse | None]:
        content_len = request.headers.get("content-length")
        if content_len is not None:
            try:
                parsed_len = int(content_len)
            except ValueError:
                return None, self._err(
                    400, "INVALID_CONTENT_LENGTH", "Content-Length must be an integer"
                )
            if parsed_len < 0:
                return None, self._err(
                    400, "INVALID_CONTENT_LENGTH", "Content-Length must be nonnegative"
                )
            if parsed_len > max_bytes:
                return None, self._err(
                    413, "PAYLOAD_TOO_LARGE", "JSON request body exceeds size cap"
                )
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > max_bytes:
                return None, self._err(
                    413, "PAYLOAD_TOO_LARGE", "JSON request body exceeds size cap"
                )
            chunks.append(chunk)
        try:
            return parse_strict_json(b"".join(chunks)), None
        except ValueError as exc:
            return None, self._err(400, "INVALID_JSON", str(exc))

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
            priv = self.rt.ledger.list_private_identifiers()
            scrubbed_rows = self._scrub_value(
                rows, priv=priv, max_length=None, preserve_api_routes=True
            )
            return JSONResponse(
                {"ok": True, "sessions": scrubbed_rows, "clinical_release_allowed": False}
            )
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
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
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_created = self._scrub_value(
            created, priv=priv, max_length=None, preserve_api_routes=True
        )
        self.rt.push_studio_event(sid, "session_created", created)
        return JSONResponse(
            {"ok": True, "session": scrubbed_created, "clinical_release_allowed": False}
        )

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
            artifact_rows = conn.execute(
                "SELECT artifact_id, relative_path, sha256, format, measurement_class, "
                "count_1_verified, source_lane, metadata_json "
                "FROM artifacts WHERE session_id = ?",
                (sid,),
            ).fetchall()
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
            archived = retired_session(conn, sid)
            withdrawn = compute_withdrawals(conn, sid)
            mark_withdrawn(runs, withdrawn)
            mark_withdrawn(reviews, withdrawn)
            artifacts = (
                [dict(r) for r in artifact_rows]
                if archived
                else current_artifact_rows(conn, artifact_rows)
            )
        if not archived:
            artifacts, _ = verified_studio_rows(self.rt.ops, sid, artifacts)
        stop = evaluate_stopping(self.rt.ledger, session_id=sid)
        mark_withdrawn_seals(aims, stop, withdrawn)
        priv = self.rt.ledger.list_private_identifiers()
        payload_out = self._scrub_value(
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
            },
            priv=priv,
            max_length=None,
            preserve_api_routes=True,
        )
        if isinstance(payload_out, dict):
            payload_out["clinical_release_allowed"] = False
        return JSONResponse(display_record(payload_out, archived=archived))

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
                scrub_fn=lambda v: self._scrub_value(
                    v, priv=priv, max_length=None, preserve_api_routes=True
                ),
            )
        except PermissionError as exc:
            return self._err(409, "REPORT_DENIED", str(exc))
        except KeyError:
            return self._err(404, "NOT_FOUND", "Unknown session")
        return Response(_ordered_json_bytes(report), media_type="application/json")

    async def vendor_plotly_js(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        try:
            gz_bytes, plain_bytes = load_vendored_plotly_bytes()
        except (FileNotFoundError, RuntimeError) as exc:
            return self._err(500, "PLOTLY_VENDOR_UNAVAILABLE", str(exc))
        accept_enc = (request.headers.get("accept-encoding") or "").lower()
        headers = {
            "Cache-Control": "private, max-age=3600",
            "Vary": "Accept-Encoding",
        }
        if "gzip" in accept_enc:
            headers["Content-Encoding"] = "gzip"
            return Response(
                gz_bytes, media_type="application/javascript; charset=utf-8", headers=headers
            )
        return Response(
            plain_bytes, media_type="application/javascript; charset=utf-8", headers=headers
        )

    def _build_plotly_iframe_payload(self, *, sid: str, aid: str, theme: str, nonce: str) -> str:
        spec_bundle = build_plotly_spec_for_artifact(
            ops=self.rt.ops,
            ledger=self.rt.ledger,
            session_id=sid,
            artifact_id=aid,
            theme=theme,
        )
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_fig = self._scrub_value(
            spec_bundle["figure"], priv=priv, max_length=None, preserve_api_routes=True
        )
        scrubbed_title = str(
            self._scrub_value(
                spec_bundle["title"], priv=priv, max_length=None, preserve_api_routes=True
            )
        )
        return render_plotly_iframe_html(
            scrubbed_fig if isinstance(scrubbed_fig, dict) else spec_bundle["figure"],
            theme=theme,
            nonce=nonce,
            title=scrubbed_title,
        )

    async def figure_plotly_iframe(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        theme = "dark" if request.query_params.get("theme") == "dark" else "light"
        nonce = str(getattr(request.state, "csp_nonce", "") or secrets.token_urlsafe(18))
        try:
            html_body = await anyio.to_thread.run_sync(
                lambda: self._build_plotly_iframe_payload(
                    sid=sid, aid=aid, theme=theme, nonce=nonce
                )
            )
        except KeyError as exc:
            return self._err(404, "NOT_FOUND", str(exc))
        except FileNotFoundError as exc:
            return self._err(404, "MISSING_FILE", str(exc))
        except PermissionError as exc:
            return self._err(409, "INTEGRITY_ERROR", str(exc))
        except ValueError as exc:
            return self._err(400, "PLOTLY_UNAVAILABLE", str(exc))
        headers = {
            "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": (
                "default-src 'none'; "
                f"script-src 'nonce-{nonce}' 'self'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; "
                "font-src 'self' data:; "
                "connect-src 'none'; "
                "frame-ancestors 'self'; "
                "base-uri 'none'; "
                "object-src 'none'"
            ),
        }
        return Response(html_body, media_type="text/html; charset=utf-8", headers=headers)

    def _build_plotly_spec_payload(self, *, sid: str, aid: str, theme: str) -> bytes:
        spec_bundle = build_plotly_spec_for_artifact(
            ops=self.rt.ops,
            ledger=self.rt.ledger,
            session_id=sid,
            artifact_id=aid,
            theme=theme,
        )
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed = self._scrub_value(
            spec_bundle, priv=priv, max_length=None, preserve_api_routes=True
        )
        if isinstance(scrubbed, dict):
            scrubbed["clinical_release_allowed"] = False
        return _ordered_json_bytes(scrubbed)

    async def figure_plotly_spec(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        theme = "dark" if request.query_params.get("theme") == "dark" else "light"
        try:
            body_bytes = await anyio.to_thread.run_sync(
                lambda: self._build_plotly_spec_payload(sid=sid, aid=aid, theme=theme)
            )
        except KeyError as exc:
            return self._err(404, "NOT_FOUND", str(exc))
        except FileNotFoundError as exc:
            return self._err(404, "MISSING_FILE", str(exc))
        except PermissionError as exc:
            return self._err(409, "INTEGRITY_ERROR", str(exc))
        except ValueError as exc:
            return self._err(400, "PLOTLY_UNAVAILABLE", str(exc))
        return Response(body_bytes, media_type="application/json")

    async def artifact_text(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        verified = self._resolve_verified(sid, aid)
        if isinstance(verified, JSONResponse):
            return verified
        path, expected_sha = verified
        ext = path.suffix.lower()
        if ext not in _TEXT_ARTIFACT_EXTS:
            return self._err(
                400, "UNSUPPORTED_TEXT_ARTIFACT", f"Artifact format {ext!r} is not text-previewable"
            )
        size_bytes = int(path.stat().st_size)
        with path.open("rb") as fh:
            raw = fh.read(_MAX_TEXT_PREVIEW_BYTES + 1)
        truncated = len(raw) > _MAX_TEXT_PREVIEW_BYTES
        text_raw = raw[:_MAX_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_text = scrub_sensitive_text(
            text_raw,
            workspace=self.rt.workspace,
            private_identifiers=priv,
            max_length=None,
            preserve_api_routes=True,
        )
        return Response(
            canonical_json_bytes(
                {
                    "ok": True,
                    "artifact_id": aid,
                    "name": path.name,
                    "format": ext.lstrip("."),
                    "sha256": expected_sha,
                    "size_bytes": size_bytes,
                    "truncated": truncated,
                    "content": scrubbed_text,
                    "clinical_release_allowed": False,
                }
            ),
            media_type="application/json",
        )

    @staticmethod
    def _collect_run_code_outputs(
        art_rows: list[Any], *, rid: str
    ) -> tuple[list[dict[str, Any]], str | None]:
        output_arts: list[dict[str, Any]] = []
        fallback_code_aid: str | None = None
        for ar in art_rows:
            ameta: dict[str, Any] = {}
            if ar["metadata_json"]:
                p_m = parse_strict_json(str(ar["metadata_json"]))
                if isinstance(p_m, dict):
                    ameta = p_m
            if ar["producer_run_id"] == rid:
                name = Path(str(ar["relative_path"])).name
                fmt_l = str(ar["format"]).lower()
                output_arts.append(
                    {
                        "artifact_id": str(ar["artifact_id"]),
                        "name": name,
                        "format": fmt_l,
                        "sha256": str(ar["sha256"]),
                        "size_bytes": ameta.get("bytes"),
                    }
                )
                if fmt_l == "py" and fallback_code_aid is None:
                    fallback_code_aid = str(ar["artifact_id"])
        return output_arts, fallback_code_aid

    async def run_code(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        rid = request.path_params["run_id"]
        try:
            self._validate_session_id(sid)
            self.rt.ops.validate_identifier(rid, label="run_id")
        except PermissionError as exc:
            return self._err(400, "INVALID_IDENTIFIER", str(exc))
        plan_obj: dict[str, Any] = {}
        try:
            with self.rt.ledger.transaction() as conn:
                row = conn.execute(
                    "SELECT r.run_id, r.plan_id, r.plan_sha256, r.status, p.kernel_id, "
                    "p.execution_lane, p.plan_json "
                    "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                    "WHERE r.session_id = ? AND r.run_id = ?",
                    (sid, rid),
                ).fetchone()
                if row is None:
                    return self._err(404, "RUN_NOT_FOUND", f"Unknown run_id {rid!r}")
                art_rows = conn.execute(
                    "SELECT artifact_id, relative_path, sha256, format, metadata_json "
                    "FROM artifacts WHERE session_id = ? ORDER BY created_at ASC",
                    (sid,),
                ).fetchall()
                archived = retired_session(conn, sid)
                visible_outputs = [] if archived else current_artifact_rows(conn, art_rows)
            visible_outputs, _ = verified_studio_rows(self.rt.ops, sid, visible_outputs)
            if row["plan_json"]:
                parsed = parse_strict_json(str(row["plan_json"]))
                if isinstance(parsed, dict):
                    plan_obj = parsed
            output_arts, fallback_code_aid = self._collect_run_code_outputs(
                visible_outputs, rid=rid
            )
        except ValueError as exc:
            return self._err(409, "INTEGRITY_ERROR", f"Corrupt stored custody JSON: {exc}")
        raw_code = plan_obj.get("inline_code")
        code_str = str(raw_code) if isinstance(raw_code, str) and raw_code.strip() else ""
        if not code_str and fallback_code_aid is not None:
            try:
                cpath, _ = self.rt.ops.resolve_artifact(fallback_code_aid, session_id=sid)
                with cpath.open("rb") as fh:
                    code_str = fh.read(_MAX_TEXT_PREVIEW_BYTES + 1).decode(
                        "utf-8", errors="replace"
                    )
            except Exception:
                code_str = ""
        truncated = len(code_str) > _MAX_TEXT_PREVIEW_BYTES
        code_str = code_str[:_MAX_TEXT_PREVIEW_BYTES]
        priv = self.rt.ledger.list_private_identifiers()
        payload_out = self._scrub_value(
            {
                "ok": True,
                "run_id": str(row["run_id"]),
                "plan_id": str(row["plan_id"]),
                "step_name": str(plan_obj.get("step_name") or row["kernel_id"]),
                "kernel_id": str(row["kernel_id"]),
                "execution_lane": str(row["execution_lane"]),
                "language": str(plan_obj.get("language") or "python"),
                "code_sha256": plan_obj.get("code_sha256"),
                "plan_sha256": str(row["plan_sha256"]),
                "inline_code": code_str or None,
                "code_truncated": truncated,
                "parameters": (
                    plan_obj["parameters"] if isinstance(plan_obj.get("parameters"), dict) else {}
                ),
                "input_artifact_ids": (
                    [str(x) for x in plan_obj["input_artifact_ids"]]
                    if isinstance(plan_obj.get("input_artifact_ids"), list)
                    else []
                ),
                "output_artifacts": output_arts,
                "replay_hint": (
                    "devharness verify ledger --workspace <WORKSPACE> && "
                    "devharness verify dag --workspace <WORKSPACE>"
                ),
                "clinical_release_allowed": False,
            },
            priv=priv,
            max_length=None,
            preserve_api_routes=True,
        )
        if isinstance(payload_out, dict):
            payload_out["clinical_release_allowed"] = False
        return Response(
            canonical_json_bytes(display_record(payload_out, archived=archived)),
            media_type="application/json",
        )

    async def branches_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
        if not isinstance(data, dict) or not str(data.get("title") or "").strip():
            return self._err(400, "MISSING_TITLE", "Branch title required")
        bid = str(data.get("branch_id") or f"{sid}:branch-{uuid.uuid4().hex[:8]}")
        if not _SAFE_BRANCH_ID_RE.fullmatch(bid):
            return self._err(400, "INVALID_BRANCH_ID", f"Invalid branch_id: {bid!r}")
        parent_bid = str(data.get("parent_branch_id") or f"{sid}:main")
        if not _SAFE_BRANCH_ID_RE.fullmatch(parent_bid):
            return self._err(400, "INVALID_BRANCH_ID", f"Invalid parent_branch_id: {parent_bid!r}")
        raw_aids = data.get("from_artifact_ids")
        if raw_aids is not None and not isinstance(raw_aids, list):
            return self._err(400, "INVALID_REQUEST", "from_artifact_ids must be a list")
        raw_from_run = data.get("from_run_id") or data.get("fork_from_run_id")
        from_run_id = str(raw_from_run) if raw_from_run else None
        from_dag_node = str(data["from_dag_node"]) if data.get("from_dag_node") else None
        try:
            res = fork_branch(
                self.rt.ledger,
                self.rt.dag,
                session_id=sid,
                branch_id=bid,
                title=str(data["title"]).strip(),
                parent_branch_id=parent_bid,
                from_run_id=from_run_id,
                from_dag_node=from_dag_node,
                from_artifact_ids=tuple(str(x) for x in (raw_aids or ())),
                reason=str(data.get("reason") or ""),
            )
        except Exception as exc:
            return self._err(400, "BRANCH_CREATE_FAILED", str(exc))
        self.rt.push_studio_event(sid, "branch_created", res)
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_res = self._scrub_value(res, priv=priv, max_length=None, preserve_api_routes=True)
        return JSONResponse({"ok": True, "branch": scrubbed_res, "clinical_release_allowed": False})

    async def branch_backtrack_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        src_bid = str(request.path_params["branch_id"])
        try:
            self._validate_session_id(sid)
            if not _SAFE_BRANCH_ID_RE.fullmatch(src_bid):
                raise PermissionError(f"Invalid branch_id: {src_bid!r}")
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
        if (
            not isinstance(data, dict)
            or not str(data.get("title") or "").strip()
            or not str(data.get("reason") or "").strip()
        ):
            return self._err(400, "MISSING_FIELDS", "title and reason required")
        new_bid = str(data.get("new_branch_id") or f"{sid}:backtrack-{uuid.uuid4().hex[:8]}")
        if not _SAFE_BRANCH_ID_RE.fullmatch(new_bid):
            return self._err(400, "INVALID_BRANCH_ID", f"Invalid new_branch_id: {new_bid!r}")
        raw_aids = data.get("from_artifact_ids")
        if raw_aids is not None and not isinstance(raw_aids, list):
            return self._err(400, "INVALID_REQUEST", "from_artifact_ids must be a list")
        raw_aims = data.get("invalidate_aim_ids")
        if raw_aims is not None and not isinstance(raw_aims, list):
            return self._err(400, "INVALID_REQUEST", "invalidate_aim_ids must be a list")
        try:
            res = backtrack_branch(
                self.rt.ledger,
                self.rt.dag,
                session_id=sid,
                source_branch_id=src_bid,
                new_branch_id=new_bid,
                title=str(data["title"]).strip(),
                reason=str(data["reason"]).strip(),
                from_run_id=str(data["from_run_id"]) if data.get("from_run_id") else None,
                from_artifact_ids=tuple(str(x) for x in (raw_aids or ())),
                retire_source=bool(data.get("retire_source", True)),
                invalidate_aim_ids=tuple(str(x) for x in (raw_aims or ())),
            )
        except Exception as exc:
            return self._err(400, "BACKTRACK_FAILED", str(exc))
        self.rt.push_studio_event(sid, "branch_backtracked", res)
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_res = self._scrub_value(res, priv=priv, max_length=None, preserve_api_routes=True)
        return JSONResponse(
            {"ok": True, "backtrack": scrubbed_res, "clinical_release_allowed": False}
        )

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
        if historical(read_provenance_sidecar(path)):
            return self._err(
                409, "HISTORICAL_ONLY", "Historical V2 figure has no current authority"
            )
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
                scrub_fn=lambda v: self._scrub_value(
                    v, priv=priv, max_length=None, preserve_api_routes=True
                ),
            )
            zip_bytes, filename = build_session_package_zip(
                report=report,
                ops=self.rt.ops,
                session_id=sid,
                ledger=self.rt.ledger,
                scrub_fn=lambda v: self._scrub_value(
                    v, priv=priv, max_length=None, preserve_api_routes=True
                ),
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
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
        if not isinstance(data, dict) or not data.get("aim_id") or not data.get("question"):
            return self._err(400, "MISSING_FIELDS", "aim_id and question required")
        raw_parents = data.get("parent_artifact_ids")
        if raw_parents is not None and not isinstance(raw_parents, list):
            return self._err(400, "INVALID_REQUEST", "parent_artifact_ids must be a list")
        branch_id = str(data["branch_id"]).strip() if data.get("branch_id") else None
        if branch_id is not None and not _SAFE_BRANCH_ID_RE.fullmatch(branch_id):
            return self._err(400, "INVALID_BRANCH_ID", f"Invalid branch_id: {branch_id!r}")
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
            parent_ids = [str(x) for x in (raw_parents or ())]
            if parent_ids:
                defn["parent_artifact_ids"] = parent_ids
            res = self.rt.ops.propose_aim_with_parents(
                session_id=sid,
                aim_id=aim_id,
                kind=str(data.get("kind") or "bulk_de"),
                question=str(data["question"]),
                estimand=str(data.get("estimand") or "log2FC"),
                claim_type=claim_type_raw,
                definition=defn,
                branch_id=branch_id,
                parent_artifact_ids=parent_ids,
            )
        except Exception as exc:
            return self._err(400, "AIM_PROPOSE_FAILED", str(exc))
        self.rt.push_studio_event(sid, "aim_proposed", res)
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_res = self._scrub_value(res, priv=priv, max_length=None, preserve_api_routes=True)
        return JSONResponse({"ok": True, "aim": scrubbed_res, "clinical_release_allowed": False})

    async def plans_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None or self.rt.executor is None:
            return ro_err or self._err(403, "READ_ONLY_STUDIO", "Studio is read-only")
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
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
            require_current(data)
            self.rt._validate_session_upload_params(sid, params)
            req = ExecutionRequest(
                session_id=sid,
                branch_id=str(data.get("branch_id") or f"{sid}:main"),
                aim_id=str(data["aim_id"]) if data.get("aim_id") else None,
                parent_run_id=str(data["parent_run_id"]) if data.get("parent_run_id") else None,
                step_name=str(data["step_name"]) if data.get("step_name") else None,
                execution_lane="tier1_curated",
                kernel_id=str(data["kernel_id"]),
                purpose=purpose,
                design_regime=str(data.get("design_regime", "two_arm_independent_counts")),
                operator_acknowledged_l1=acknowledged(data),
                parameters=params,
            )
            frozen = self.rt.executor.freeze_plan(req)
            require_current(frozen)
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
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_frozen = self._scrub_value(
            frozen, priv=priv, max_length=None, preserve_api_routes=True
        )
        return JSONResponse(
            {"ok": True, "plan": scrubbed_frozen, "clinical_release_allowed": False}
        )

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
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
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
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_res = self._scrub_value(res, priv=priv, max_length=None, preserve_api_routes=True)
        return JSONResponse(
            {"ok": True, "transition": scrubbed_res, "clinical_release_allowed": False}
        )

    async def runs_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None or self.rt.supervisor is None:
            return ro_err or self._err(403, "READ_ONLY_STUDIO", "Studio is read-only")
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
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
            require_current(data)
            self.rt._validate_session_upload_params(sid, params)
            if plan_id_val:
                self.rt._validate_frozen_plan_upload_params(sid, plan_id_val)
            req = ExecutionRequest(
                session_id=sid,
                branch_id=str(data.get("branch_id") or f"{sid}:main"),
                aim_id=str(data["aim_id"]) if data.get("aim_id") else None,
                parent_run_id=str(data["parent_run_id"]) if data.get("parent_run_id") else None,
                step_name=str(data["step_name"]) if data.get("step_name") else None,
                plan_id=plan_id_val,
                execution_lane="tier1_curated",
                kernel_id=str(data["kernel_id"]),
                purpose=purpose,
                design_regime=str(data.get("design_regime", "two_arm_independent_counts")),
                operator_acknowledged_l1=acknowledged(data),
                parameters=params,
            )
            job = self.rt.supervisor.submit(req, wait_sec=wait_sec)
            require_current(job.result.model_dump(mode="json") if job.result else None)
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

    def _scrub_value(
        self,
        obj: Any,
        *,
        priv: list[str],
        _priv_tokens: frozenset[str] | None = None,
        _str_cache: dict[str, str] | None = None,
        max_length: int | None = 400,
        preserve_api_routes: bool = False,
    ) -> Any:
        return _scrub_studio_value(
            obj,
            workspace=self.rt.workspace,
            priv=priv,
            _priv_tokens=_priv_tokens,
            _str_cache=_str_cache,
            max_length=max_length,
            preserve_api_routes=preserve_api_routes,
        )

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
        with self.rt.ledger.transaction() as conn:
            archived = retired_run(conn, sid, rid)
            withdrawn = ("run", rid) in compute_withdrawals(conn, sid)
        return Response(
            canonical_json_bytes(
                display_record(payload_out, archived=archived, withdrawn=withdrawn)
            ),
            media_type="application/json",
        )

    async def reviews_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
        if not isinstance(data, dict):
            return self._err(400, "INVALID_JSON", "Object payload expected")
        if _FORBIDDEN_EXPORT_HEADER_KEYS.intersection(data):
            return self._err(
                400, "HEADER_OVERRIDE_FORBIDDEN", "Review authority is derived from custody"
            )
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
        priv = self.rt.ledger.list_private_identifiers()
        scrubbed_report = self._scrub_value(
            report, priv=priv, max_length=None, preserve_api_routes=True
        )
        return JSONResponse(
            {"ok": True, "review": scrubbed_report, "clinical_release_allowed": False}
        )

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
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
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
        if want_fmt == "csv":
            csv_name = _sanitize_upload_filename(f"{path.stem}.csv")
            return Response(
                df_loaded.to_csv(index=False).encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{csv_name}"'},
            )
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

        is_de = is_de_result_columns(df_loaded.columns)
        if want_fmt == "volcano_columns":
            df_capped = df_loaded.iloc[:50_000]
            cols_out: dict[str, Any] = {
                "ok": True,
                "is_de_table": is_de,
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

        order_by = request.query_params.get("order_by")
        df_view = (
            sort_dataframe_naturally(df_loaded)
            if not (order_by and order_by in df_loaded.columns)
            else df_loaded.copy()
        )
        search = (request.query_params.get("search") or "").strip().lower()
        df_view = _filter_table_search(df_view, search)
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
            _ordered_json_bytes(
                {
                    "ok": True,
                    "is_de_table": is_de,
                    "columns": [str(c) for c in df_loaded.columns],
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
                    path,
                    limit=limit,
                    color_override=request.query_params.get("color_col"),
                    obsm_key_override=request.query_params.get("obsm_key"),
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
                        "obsm_key": emb["obsm_key"],
                        "available_obsm_keys": emb["available_obsm_keys"],
                        "available_color_cols": emb["available_color_cols"],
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
        available_colors = _available_categorical_cols(sliced, exclude={x_col, y_col})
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
                    "obsm_key": None,
                    "available_obsm_keys": [],
                    "available_color_cols": available_colors,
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

    def _parse_export_request(
        self, data: Any
    ) -> tuple[tuple[str, ExportFormat, ChartType], None] | tuple[None, JSONResponse]:
        if not isinstance(data, dict) or not data.get("artifact_id"):
            return None, self._err(400, "INVALID_JSON", "Object with artifact_id expected")
        if _FORBIDDEN_EXPORT_HEADER_KEYS & data.keys():
            return None, self._err(
                400,
                "HEADER_OVERRIDE_FORBIDDEN",
                "Caller cannot override server-derived epistemic header fields",
            )
        aid = str(data["artifact_id"])
        raw_fmt = data.get("format", "svg")
        if not isinstance(raw_fmt, str) or raw_fmt not in {"svg", "pdf", "png"}:
            return None, self._err(400, "BAD_FORMAT", "format must be svg, pdf, or png")
        fmt: ExportFormat = raw_fmt  # type: ignore[assignment]
        raw_chart = data.get("chart_type", "volcano")
        if not isinstance(raw_chart, str) or raw_chart not in _VALID_CHART_TYPES:
            return None, self._err(400, "BAD_CHART_TYPE", "Unsupported chart_type")
        chart_type: ChartType = raw_chart  # type: ignore[assignment]
        return (aid, fmt, chart_type), None

    async def export_figure(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        if (ro_err := self._require_writable()) is not None:
            return ro_err
        sid = request.path_params["session_id"]
        try:
            self._validate_session_id(sid)
        except PermissionError as exc:
            return self._err(400, "INVALID_REQUEST", str(exc))
        data, body_err = await self._read_bounded_json_body(request)
        if body_err is not None:
            return body_err
        parsed_req, parse_err = self._parse_export_request(data)
        if parse_err is not None or parsed_req is None:
            return parse_err or self._err(400, "INVALID_JSON", "Invalid export payload")
        aid, fmt, chart_type = parsed_req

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
            parents=((aid, "plot_source"),),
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
                yield f"event: connected\ndata: {canonical_json_str(ready)}\n\n".encode()
                while not await request.is_disconnected():
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=5.0)
                        if item.get("session_id") in {sid, "_workspace"}:
                            safe_item = sanitize_finite_value(item)
                            sse_json = canonical_json_str(safe_item)
                            yield f"event: studio\ndata: {sse_json}\n\n".encode()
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
        Route("/api/studio/vendor/plotly.js", h.vendor_plotly_js, methods=["GET"]),
        Route("/api/sessions", h.sessions_endpoint, methods=["GET", "POST"]),
        Route("/api/sessions/{session_id}", h.session_detail, methods=["GET"]),
        Route("/api/sessions/{session_id}/report", h.session_report, methods=["GET"]),
        Route("/api/sessions/{session_id}/figures/{artifact_id}", h.figure_asset, methods=["GET"]),
        Route(
            "/api/sessions/{session_id}/figures/{artifact_id}/plotly",
            h.figure_plotly_iframe,
            methods=["GET"],
        ),
        Route(
            "/api/sessions/{session_id}/figures/{artifact_id}/plotly-spec",
            h.figure_plotly_spec,
            methods=["GET"],
        ),
        Route(
            "/api/sessions/{session_id}/artifacts/{artifact_id}/text",
            h.artifact_text,
            methods=["GET"],
        ),
        Route("/api/sessions/{session_id}/package.zip", h.session_package, methods=["GET"]),
        Route("/api/sessions/{session_id}/branches", h.branches_endpoint, methods=["POST"]),
        Route(
            "/api/sessions/{session_id}/branches/{branch_id}/backtrack",
            h.branch_backtrack_endpoint,
            methods=["POST"],
        ),
        Route("/api/sessions/{session_id}/aims", h.aims_endpoint, methods=["POST"]),
        Route(
            "/api/sessions/{session_id}/aims/{aim_id}/transition",
            h.aim_transition_endpoint,
            methods=["POST"],
        ),
        Route("/api/sessions/{session_id}/plans", h.plans_endpoint, methods=["POST"]),
        Route("/api/sessions/{session_id}/runs", h.runs_endpoint, methods=["POST"]),
        Route("/api/sessions/{session_id}/runs/{run_id}", h.run_detail, methods=["GET"]),
        Route("/api/sessions/{session_id}/runs/{run_id}/code", h.run_code, methods=["GET"]),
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
