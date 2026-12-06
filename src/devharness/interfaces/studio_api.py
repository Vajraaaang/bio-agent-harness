"""Offline Companion Research Studio API: loopback/CSP/cookie auth, 413 uploads, Arrow & SSE."""

from __future__ import annotations

import asyncio
import hmac
import io
import json
import secrets
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pandas as pd
import pyarrow as pa
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.viz.exporter import ExportFormat, export_publication_figure
from devharness.bio.viz.plot_spec import EpistemicPlotHeader, PlotSpecV2
from devharness.custody.canonical import (
    canonical_json_bytes,
    parse_strict_json,
    sha256_bytes,
    sha256_file,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import evaluate_stopping, propose_aim
from devharness.custody.fs import canonical_workspace_path
from devharness.custody.handoff import HandoffCodes, loopback_origin
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import load_workspace_policy
from devharness.interfaces.mcp_diagnostics import scrub_sensitive_text
from devharness.runtime.executor import RuntimeExecutor
from devharness.runtime.supervisor import JobSupervisor

STATIC_DIR = Path(__file__).resolve().parent / "studio_static"
COOKIE_NAME = "dh_studio_session"
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB


class _PayloadTooLargeError(Exception):
    pass


class _LoopbackSecurityMiddleware(BaseHTTPMiddleware):
    """Enforce loopback Host/Origin/Sec-Fetch-Site and inject per-request nonce CSP."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        host_header = (request.headers.get("host") or "").split(":")[0].strip("[]").lower()
        if host_header not in {"127.0.0.1", "localhost", "::1"}:
            return JSONResponse({"ok": False, "error": "Loopback Host required"}, status_code=403)

        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin is not None and not loopback_origin(origin):
                return JSONResponse(
                    {"ok": False, "error": "Non-loopback Origin rejected"}, status_code=403
                )
            sec_fetch = (request.headers.get("sec-fetch-site") or "").lower()
            if sec_fetch and sec_fetch not in {"same-origin", "none"}:
                return JSONResponse(
                    {"ok": False, "error": "Cross-site request blocked"}, status_code=403
                )

        nonce = secrets.token_urlsafe(18)
        request.state.csp_nonce = nonce
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'nonce-{nonce}' 'strict-dynamic'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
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
    ) -> None:
        self.workspace = canonical_workspace_path(workspace)
        self.policy = load_workspace_policy(self.workspace)
        state_root = self.workspace / ".devharness-daemon"
        state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.uploads_dir = state_root / "studio_uploads"
        self.uploads_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.exports_dir = state_root / "studio_exports"
        self.exports_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        self.ledger = CustodyLedger(state_root / "devharness.sqlite3")
        self.dag = ExecutionDAG(state_root / "dag")
        self.executor = RuntimeExecutor(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            policy=self.policy,
        )
        self.supervisor = JobSupervisor(self.executor, max_workers=2)
        self.handoff_codes = HandoffCodes(ttl_seconds=handoff_ttl_seconds)
        self.session_ttl_seconds = float(session_ttl_seconds)
        self.max_upload_bytes = int(max_upload_bytes)
        self._sessions: dict[str, float] = {}
        self._local_events: list[asyncio.Queue[dict[str, Any]]] = []

    def subscribe_events(self) -> asyncio.Queue[dict[str, Any]]:
        """Register an async queue for SSE events."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)
        self._local_events.append(q)
        return q

    def unsubscribe_events(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove an SSE subscriber queue cleanly."""
        if q in self._local_events:
            self._local_events.remove(q)

    def issue_bootstrap_code(self, origin: str) -> str:
        """Issue a 30s single-use origin-bound bootstrap handoff code (never in URL #token)."""
        return self.handoff_codes.issue(origin)

    def create_session_cookie(self) -> str:
        """Mint an opaque HttpOnly session cookie token bound to server TTL."""
        token = secrets.token_urlsafe(32)
        self._sessions[token] = time.monotonic() + self.session_ttl_seconds
        return token

    def authenticate(self, request: Request) -> str | None:
        """Verify HttpOnly session cookie constantly and enforce TTL."""
        raw = request.cookies.get(COOKIE_NAME)
        if not raw:
            return None
        now = time.monotonic()
        matched: str | None = None
        for tok, exp in list(self._sessions.items()):
            if exp <= now:
                self._sessions.pop(tok, None)
                continue
            if hmac.compare_digest(raw, tok):
                matched = tok
        return matched

    def revoke_cookie(self, token: str | None) -> None:
        """Invalidate an active session cookie on /api/logout."""
        if not token:
            return
        for tok in list(self._sessions):
            if hmac.compare_digest(token, tok):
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
        for q in list(self._local_events):
            try:
                q.put_nowait(evt)
            except asyncio.QueueFull:
                continue


class _StudioHandlers:
    """Clean modular Starlette route handlers bound to a StudioRuntime."""

    def __init__(self, runtime: StudioRuntime, static_dir: Path) -> None:
        self.rt = runtime
        self.static_dir = static_dir

    def _err(self, status: int, code: str, message: str) -> JSONResponse:
        return JSONResponse(
            {
                "ok": False,
                "error_code": code,
                "error": scrub_sensitive_text(message, workspace=self.rt.workspace),
                "clinical_release_allowed": False,
            },
            status_code=status,
        )

    def _require_auth(self, request: Request) -> Response | None:
        if self.rt.authenticate(request) is None:
            return self._err(401, "UNAUTHORIZED", "Valid studio session cookie required")
        return None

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

    async def health(self, _request: Request) -> Response:
        return JSONResponse(
            {
                "ok": True,
                "status": "healthy",
                "workspace_mode": self.rt.policy.workspace_mode,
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
            host = request.headers.get("host") or request.url.netloc
            origin = f"{request.url.scheme or 'http'}://{host}"

        if not self.rt.handoff_codes.consume(origin, data["code"]):
            return self._err(401, "INVALID_HANDOFF", "Invalid or expired bootstrap code")

        cookie_tok = self.rt.create_session_cookie()
        resp = JSONResponse(
            {
                "ok": True,
                "authenticated": True,
                "workspace_mode": self.rt.policy.workspace_mode,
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
                        "updated_at FROM sessions ORDER BY created_at DESC"
                    ).fetchall()
                ]
            return JSONResponse({"ok": True, "sessions": rows, "clinical_release_allowed": False})
        data = parse_strict_json(await request.body())
        if not isinstance(data, dict) or not data.get("session_id"):
            return self._err(400, "MISSING_SESSION_ID", "session_id required")
        sid = str(data["session_id"])
        created = self.rt.ledger.create_session(
            session_id=sid,
            title=str(data.get("title") or sid),
            workspace_mode=self.rt.policy.workspace_mode,
        )
        self.rt.push_studio_event(sid, "session_created", created)
        return JSONResponse({"ok": True, "session": created, "clinical_release_allowed": False})

    async def session_detail(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        with self.rt.ledger.transaction() as conn:
            srow = conn.execute(
                "SELECT session_id, title, workspace_mode, revision FROM sessions "
                "WHERE session_id = ?",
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
                    "count_1_verified, source_lane FROM artifacts WHERE session_id = ?",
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
                "stopping": stop,
                "clinical_release_allowed": False,
            }
        )

    async def aims_endpoint(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        data = parse_strict_json(await request.body())
        if not isinstance(data, dict):
            return self._err(400, "INVALID_JSON", "Object payload expected")
        res = propose_aim(
            self.rt.ledger,
            session_id=sid,
            aim_id=str(data["aim_id"]),
            kind=str(data.get("kind") or "de"),
            question=str(data["question"]),
            estimand=str(data.get("estimand") or "log2FC"),
            claim_type=str(data.get("claim_type") or "differential_expression"),
            definition={},
        )
        self.rt.push_studio_event(sid, "aim_proposed", res)
        return JSONResponse({"ok": True, "aim": res, "clinical_release_allowed": False})

    async def upload_artifact(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        content_len = request.headers.get("content-length")
        if content_len and int(content_len) > self.rt.max_upload_bytes:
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

        raw_name = Path(request.headers.get("x-filename") or "upload.parquet").name
        dest = (self.rt.uploads_dir / f"{uuid.uuid4().hex[:8]}_{raw_name}").resolve()
        dest.write_bytes(b"".join(chunks))
        return self._register_uploaded_file(sid, dest, raw_name, total)

    def _register_uploaded_file(
        self, sid: str, dest: Path, raw_name: str, total_bytes: int
    ) -> JSONResponse:
        aid = f"art_{uuid.uuid4().hex[:12]}"
        rel = dest.relative_to(self.rt.workspace).as_posix()
        digest = sha256_bytes(dest.read_bytes())
        if raw_name.lower().endswith((".h5ad", ".csv", ".tsv", ".parquet")):
            insp = inspect_expression_artifact(dest)
            meas_class: str = insp.measurement_class
            c1 = insp.count_1_verified
            fmt = insp.format
            meta: dict[str, Any] = {
                "n_obs": insp.n_obs,
                "n_vars": insp.n_vars,
                "selected_layer": insp.selected_layer,
            }
        else:
            meas_class = "derived_result"
            c1 = False
            fmt = raw_name.rsplit(".", 1)[-1] if "." in raw_name else "bin"
            meta = {"bytes": total_bytes}
        priv = "private" if self.rt.policy.workspace_mode == "private_offline" else "public"
        self.rt.ledger.register_artifact(
            artifact_id=aid,
            session_id=sid,
            relative_path=rel,
            sha256=digest,
            fmt=fmt,
            measurement_class=meas_class,
            count_1_verified=c1,
            tainted_noncount=not c1,
            privacy_class=priv,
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

    async def table_stream(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        aid = request.path_params["artifact_id"]
        with self.rt.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT relative_path FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                (sid, aid),
            ).fetchone()
        if row is None:
            return self._err(404, "NOT_FOUND", "Unknown artifact")
        path = (self.rt.workspace / str(row["relative_path"])).resolve()
        low = path.name.lower()
        if low.endswith((".parquet", ".pq")):
            table = pq.read_table(path)
        elif low.endswith(".csv"):
            table = pa.Table.from_pandas(pd.read_csv(path))
        elif low.endswith(".tsv"):
            table = pa.Table.from_pandas(pd.read_csv(path, sep="\t"))
        else:
            return self._err(400, "UNSUPPORTED_TABLE", "Artifact is not tabular")

        want_fmt = request.query_params.get("format", "")
        want_arrow = want_fmt == "arrow" or "application/vnd.apache.arrow.stream" in (
            request.headers.get("accept") or ""
        )
        if want_arrow:
            buf = io.BytesIO()
            with pa_ipc.new_stream(buf, table.schema) as writer:
                writer.write_table(table)
            return Response(buf.getvalue(), media_type="application/vnd.apache.arrow.stream")

        if want_fmt == "volcano_columns":
            capped = table.slice(0, 50_000)
            cols_out: dict[str, Any] = {
                "ok": True,
                "total_rows": table.num_rows,
                "returned_rows": capped.num_rows,
                "clinical_release_allowed": False,
            }
            for cname in ("feature_id", "effect", "p_value", "q_value"):
                if cname in capped.column_names:
                    cols_out[cname] = capped[cname].to_pylist()
            return Response(canonical_json_bytes(cols_out), media_type="application/json")

        df_view = table.to_pandas()
        search = (request.query_params.get("search") or "").strip().lower()
        if search and "feature_id" in df_view.columns:
            df_view = df_view[df_view["feature_id"].astype(str).str.lower().str.contains(search)]
        order_by = request.query_params.get("order_by")
        if order_by and order_by in df_view.columns:
            desc = request.query_params.get("desc", "false").lower() == "true"
            df_view = df_view.sort_values(by=order_by, ascending=not desc, na_position="last")

        offset = max(0, int(request.query_params.get("offset", "0")))
        limit = max(1, min(200, int(request.query_params.get("limit", "100"))))
        sliced_rows = (
            df_view.iloc[offset : offset + limit]
            .replace({float("nan"): None})
            .to_dict(orient="records")
        )
        return Response(
            canonical_json_bytes(
                {
                    "ok": True,
                    "total_rows": table.num_rows,
                    "matched_rows": int(len(df_view)),
                    "offset": offset,
                    "limit": limit,
                    "rows": sliced_rows,
                    "clinical_release_allowed": False,
                }
            ),
            media_type="application/json",
        )

    async def export_figure(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
        data = parse_strict_json(await request.body())
        if not isinstance(data, dict):
            return self._err(400, "INVALID_JSON", "Object expected")
        aid = str(data["artifact_id"])
        fmt: ExportFormat = data.get("format", "svg")
        if fmt not in {"svg", "pdf", "png"}:
            return self._err(400, "BAD_FORMAT", "format must be svg, pdf, or png")
        with self.rt.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT relative_path FROM artifacts WHERE session_id = ? AND artifact_id = ?",
                (sid, aid),
            ).fetchone()
        if row is None:
            return self._err(404, "NOT_FOUND", "Unknown artifact")
        src = (self.rt.workspace / str(row["relative_path"])).resolve()
        spec = PlotSpecV2(
            plot_id=f"plt-{uuid.uuid4().hex[:10]}",
            chart_type=data.get("chart_type", "volcano"),
            title=str(data.get("title") or "Studio Export"),
            data_artifact_sha256=sha256_file(src),
            x_field=str(data.get("x_field") or "effect"),
            y_field=str(data.get("y_field") or "q_value"),
            feature_field=str(data.get("feature_field") or "feature_id"),
            epistemic_header=EpistemicPlotHeader(
                evidence_level=data.get("evidence_level", "L2"),
                epistemic_status=data.get("epistemic_status", "confirmatory"),
                biological_unit_count=int(data.get("biological_unit_count", 6)),
                observation_count=int(data.get("observation_count", 10)),
                tested_universe_size=int(data.get("tested_universe_size", 10)),
            ),
        )
        out_path = self.rt.exports_dir / f"{spec.plot_id}.{fmt}"
        exp = export_publication_figure(spec, output_path=out_path, fmt=fmt, data=src, dpi=300)
        self.rt.push_studio_event(sid, "figure_exported", {"plot_id": spec.plot_id, "format": fmt})
        return JSONResponse(
            {
                "ok": True,
                "plot_id": spec.plot_id,
                "output_path": out_path.relative_to(self.rt.workspace).as_posix(),
                "figure_sha256": exp["figure_sha256"],
                "clinical_release_allowed": False,
            }
        )

    async def sse_events(self, request: Request) -> Response:
        if (err := self._require_auth(request)) is not None:
            return err
        sid = request.path_params["session_id"]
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
        Route("/api/sessions/{session_id}/aims", h.aims_endpoint, methods=["POST"]),
        Route("/api/sessions/{session_id}/upload", h.upload_artifact, methods=["POST"]),
        Route("/api/sessions/{session_id}/table/{artifact_id}", h.table_stream, methods=["GET"]),
        Route("/api/sessions/{session_id}/export", h.export_figure, methods=["POST"]),
        Route("/api/sessions/{session_id}/events", h.sse_events, methods=["GET"]),
    ]
    assets_dir = static_dir / "assets"
    if assets_dir.exists():
        routes.append(Mount("/assets", app=StaticFiles(directory=str(assets_dir)), name="assets"))

    app = Starlette(routes=routes)
    app.add_middleware(_LoopbackSecurityMiddleware)
    return app


def serve_studio(
    *,
    workspace: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> None:
    """Launch Companion Research Studio strictly bound to loopback interface."""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Companion Research Studio can ONLY bind loopback addresses")
    runtime = StudioRuntime(workspace=workspace)
    origin = f"http://{host}:{port}"
    code = runtime.issue_bootstrap_code(origin)
    sys.stdout.write(
        json.dumps(
            {
                "studio_url": origin,
                "bootstrap_code": code,
                "workspace_mode": runtime.policy.workspace_mode,
                "clinical_release_allowed": False,
            }
        )
        + "\n"
    )
    sys.stdout.flush()
    app = create_studio_app(runtime)
    uvicorn.run(app, host=host, port=port, log_level="warning")
