"""Workspace daemon serving the local research protocol and Companion Workbench."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import time
from contextlib import AsyncExitStack, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from devbench.analysis.checkpoints import atomic_json
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp.approval import load_policy
from devbench.mcp.elicitation import INTERACTIVE_SESSION
from devbench.mcp.shim import MCP_INPUT_BYTES, StreamableTransport, serve_socket
from devbench.platform.plugin_jobs import directory
from devbench.platform.plugin_workflows import Plugin
from devbench.platform.workbench_ui import (
    _remove_studio_liveness,
    decode_json,
    make_daemon_workbench,
    make_server,
)

from . import auth, ipc
from .handoff import HandoffCodes
from .supervisor import Supervisor

_FRAME_BYTES = ipc.MAX_FRAME
_POOL_SETTINGS = {
    "cpu_slots",
    "gpu_slots",
    "memory_budget_mb",
    "max_concurrent_runs",
    "grace_sec",
    "deadlines",
}


class _Activity:
    """Count HTTP requests (including SSE) and attached Unix sessions."""

    def __init__(self):
        self._lock = threading.Lock()
        self.clients = 0
        self.mutations = 0
        self.had_jobs = False
        self.last_busy = time.monotonic()
        self.accepting = True

    def client(self, delta):
        with self._lock:
            if delta > 0 and not self.accepting:
                raise OperationBlocked("daemon_stopping")
            self.clients += delta
            self.last_busy = time.monotonic()

    def mutation(self, delta):
        with self._lock:
            if delta > 0 and not self.accepting:
                raise OperationBlocked("daemon_stopping")
            self.mutations += delta

    @contextmanager
    def control(self, op):
        mutating = op not in {"status", "run_status", "stop"}
        if mutating:
            self.mutation(1)
        try:
            yield
        finally:
            if mutating:
                self.mutation(-1)

    def idle_for(self, jobs):
        with self._lock:
            now = time.monotonic()
            # Begin a full idle interval when the final asynchronous job exits,
            # including one that finished between two inventory samples.
            if jobs or self.had_jobs or self.clients:
                self.last_busy = now
            self.had_jobs = bool(jobs)
            return now - self.last_busy

    def retire(self, stop_work_if_idle, *, idle_timeout=None):
        with self._lock:
            if not self.accepting:
                return True
            if self.mutations:
                return False
            if idle_timeout is not None and (
                self.clients or time.monotonic() - self.last_busy < idle_timeout
            ):
                return False
            if not stop_work_if_idle():
                self.last_busy = time.monotonic()
                return False
            self.accepting = False
            return True


async def _reply(writer, message):
    data = json.dumps(message, separators=(",", ":"), allow_nan=False).encode()
    if len(data) + 1 > _FRAME_BYTES:
        raise ValueError("IPC response too large")
    writer.write(data + b"\n")
    await writer.drain()


async def _serve_mcp(server, reader, writer):
    await serve_socket(server, reader, writer, _FRAME_BYTES)


def _keys(fields, required, optional=()):
    if set(required) - fields.keys() or fields.keys() - {*required, *optional}:
        raise ValueError("Unexpected IPC request fields")


def _session_interactive(fields):
    _keys(fields, (), ("interactive_url_elicitation",))
    value = fields.get("interactive_url_elicitation", False)
    if type(value) is not bool:
        raise ValueError("Invalid session mode")
    return value


class _Daemon:
    def __init__(self, workspace, config, socket_path):
        self.workspace = workspace
        self.config = config.copy()
        self.socket_path = socket_path
        settings = {k: v for k, v in config.items() if k in _POOL_SETTINGS}
        self.supervisor = Supervisor(
            workspace,
            offline_only=config["offline_only"],
            allow_external_input_files=config.get("allow_external_input_files", False),
            policy_sha256=load_policy(
                workspace, cli_enabled=config.get("auto_approve_tier2_public")
            ),
            **settings,
        )
        self.activity = _Activity()
        self.stop = asyncio.Event()
        self.drain_requested = False
        self.attaching = asyncio.Lock()
        self.clients = set()
        self.app = None
        self.http = None
        self.url = None
        self.mcp = None
        self.streamable = None
        self.marker_inode = None
        self.http_thread = None
        self.metadata = {}

    def _workbench(self, root):
        return make_daemon_workbench(
            self.workspace,
            root,
            offline_only=self.config["offline_only"],
            mounted_image_id=self.config.get("mounted_image_id"),
            allow_data_execution=self.config.get("allow_data_execution", False),
        )

    def _mark_studio(self):
        marker = self.workspace / "studio-server.json"
        atomic_json(
            marker,
            {
                "url": self.url + "/",
                "pid": os.getpid(),
                "workspace": str(self.workspace),
                "offline_only": self.app.offline_only,
                "started_at": datetime.now(UTC).isoformat(),
            },
        )
        self.marker_inode = marker.stat().st_ino

    def _live_studio_origin(self):
        if (
            self.stop.is_set()
            or self.http_thread is None
            or not self.http_thread.is_alive()
            or self.app.offline_only is not True
            or getattr(self.app, "awaiting_input_root", False)
        ):
            return None
        # The open listener and app belong to this daemon generation. No URL
        # or offline declaration from an MCP tool, marker file, or client is used.
        host, port = self.http.socket.getsockname()[:2]
        return self.url if self.url == f"http://{host}:{port}" else None

    async def _enable_mcp(self, root):
        plugin = await asyncio.to_thread(
            Plugin,
            self.workspace,
            root,
            self.config.get("mounted_image_id"),
            allow_external_files=self.config.get("allow_external_input_files", False),
        )
        from devbench.mcp.context import ControlPlane
        from devbench.mcp.server import build_server

        control = await asyncio.to_thread(
            ControlPlane, plugin, self.supervisor, self.config, self.url
        )
        server = build_server(
            control, live_origin=self._live_studio_origin, codes=self.http.handoff_codes
        )
        if self.streamable is not None:
            await self.streamable.start(server)
        self.mcp = server

    async def _attach(self, fields):
        _keys(fields, ("input_root",))
        root = directory(Path(fields["input_root"]))
        if root.is_relative_to(self.workspace) or self.workspace.is_relative_to(root):
            raise ValueError("Input root intersects workspace")
        async with self.attaching:
            current = self.config["input_root"]
            if current is not None and root != Path(current):
                raise OperationBlocked("daemon_input_root_mismatch")
            if current is None:
                app = await asyncio.to_thread(self._workbench, root)
                try:
                    await self._enable_mcp(root)
                except BaseException:
                    app.close()
                    raise
                self.app.close()
                self.app = app
                self.http.RequestHandlerClass._default_app = app
                self.config["input_root"] = str(root)
            if self.metadata.get("input_root") != str(root):
                # Retry publication if the previous attachment got as far as
                # binding the service but failed to persist the discovery record.
                self._mark_studio()
                self._publish()
            return self.metadata

    def _publish(self):
        self.metadata = ipc.publish_daemon(
            self.workspace,
            self.socket_path,
            self.url + "/",
            {**self.config, "approval_policy_sha256": self.supervisor.policy_sha256},
        )

    def _active_jobs(self):
        return self.app.active_count() + self.supervisor.active_count()

    def _stop_work_if_idle(self):
        # Fence submissions to both executors while the HTTP/IPC admission
        # barrier is held. A busy executor leaves both available for work.
        return self.app.stop_if_idle(self.supervisor.stop_if_idle)

    async def _control(self, op, fields):
        supervisor = self.supervisor
        if op == "status":
            _keys(fields, ())
            return {
                **self.metadata,
                "active_jobs": await asyncio.to_thread(self._active_jobs),
                "attached_clients": max(0, self.activity.clients - 1),
            }
        if op == "stop":
            _keys(fields, ())
            if not await asyncio.to_thread(
                self.activity.retire, self._stop_work_if_idle
            ):
                raise OperationBlocked("daemon_busy")
            return {"status": "stopping"}
        if op == "attach_input":
            return await self._attach(fields)
        if op in {"cancel_run", "cancel", "run_status"}:
            _keys(fields, ("run_id",))
            method = supervisor.status if op == "run_status" else supervisor.cancel_run
            return await asyncio.to_thread(method, fields["run_id"])
        if op == "submit":
            _keys(
                fields,
                ("session_id", "plan_id", "plan_sha256"),
                ("profile", "pool", "memory_mb", "resume_from_run_id"),
            )
            return await asyncio.to_thread(supervisor.submit, **fields)
        if op in {"approve", "gate1_subject", "gate1_review", "native_confirmation"}:
            required = ("session_id", "plan_id", "plan_sha256", "actor_id")
            if op == "gate1_review":
                required += ("subject_sha256", "status")
            _keys(fields, required, ("rationale",))
            return await asyncio.to_thread(self._approve, op, fields)
        raise ValueError("Unknown IPC operation")

    def _approve(self, op, fields):
        from devbench.engine.scientific_authority import verify_frozen_plan
        from devbench.mcp.approval import (
            gate1_subject,
            issue_native_confirmation,
            protected_scope,
            record_gate1,
        )
        from devbench.platform.plugin_jobs import digest

        jobs = self.supervisor.jobs
        identity = {
            key: fields[key] for key in ("session_id", "plan_id", "plan_sha256")
        }
        offline = self.config["offline_only"]
        if op == "native_confirmation":
            return {
                "token": issue_native_confirmation(jobs, identity, fields["actor_id"])
            }
        if op == "gate1_review":
            return record_gate1(
                jobs,
                identity,
                reviewer=fields["actor_id"],
                subject_sha256=fields["subject_sha256"],
                status=fields["status"],
                rationale=fields.get("rationale", ""),
                offline=offline,
            )
        if op == "gate1_subject":
            with jobs.frozen_policy(*identity.values()) as (plan, protected):
                verify_frozen_plan(plan, **identity)
                if not offline and (
                    protected
                    or jobs.authority.daemon_read(lambda db: protected_scope(db, plan))
                ):
                    raise OperationBlocked("private_data_local_studio_only")
                subject = gate1_subject(plan)
                return {"subject": subject, "subject_sha256": digest(subject)}
        return jobs.approve(
            fields["session_id"],
            fields["plan_id"],
            fields["plan_sha256"],
            actor_id=fields["actor_id"],
            surface="cli",
            auth_method="local_os_user",
            rationale=fields.get("rationale", ""),
            require_public=not offline,
            offline_approval=offline,
        )

    async def handle(self, reader, writer):
        self.clients.add(asyncio.current_task())
        attached = False
        negotiated = False
        try:
            self.activity.client(1)
            attached = True
            frame = await asyncio.wait_for(reader.readline(), timeout=10)
            if not frame.endswith(b"\n"):
                raise ValueError("Incomplete IPC frame")
            fields = decode_json(frame, max_bytes=_FRAME_BYTES)
            op = fields.pop("op")
            if self.stop.is_set():
                raise OperationBlocked("daemon_stopping")
            if op == "mcp":
                interactive = _session_interactive(fields)
                if self.mcp is None:
                    raise OperationBlocked("daemon_input_root_required")
                await _reply(writer, {"ok": True, "result": {}})
                negotiated = True
                token = INTERACTIVE_SESSION.set(interactive)
                try:
                    await _serve_mcp(self.mcp, reader, writer)
                finally:
                    INTERACTIVE_SESSION.reset(token)
            else:
                with self.activity.control(op):
                    result = await self._control(op, fields)
                try:
                    await _reply(writer, {"ok": True, "result": result})
                finally:
                    if op == "stop":
                        self.stop.set()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as error:
            code = (
                error.state
                if isinstance(error, OperationBlocked)
                else "invalid_request"
            )
            if not negotiated:
                with suppress(ConnectionError, OSError):
                    await _reply(writer, {"ok": False, "error": code})
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            if attached:
                self.activity.client(-1)
            self.clients.discard(asyncio.current_task())

    async def _wait(self):
        timeout = self.config["idle_timeout_sec"]
        interval = min(1, max(0.1, timeout / 4)) if timeout else 1
        while not self.stop.is_set():
            jobs = await asyncio.to_thread(self._active_jobs)
            idle = self.activity.idle_for(jobs)
            if self.drain_requested or (timeout > 0 and idle >= timeout):
                if await asyncio.to_thread(
                    self.activity.retire,
                    self._stop_work_if_idle,
                    idle_timeout=None if self.drain_requested else timeout,
                ):
                    self.stop.set()
                    break
            with suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), timeout=interval)

    async def _disconnect(self):
        pending = list(self.clients)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    def _request_drain(self):
        self.drain_requested = True

    async def run(self, listener, token):
        async with AsyncExitStack() as stack:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self._request_drain)
                stack.callback(loop.remove_signal_handler, sig)
            root = Path(raw) if (raw := self.config.get("input_root")) else None
            self.app = await asyncio.to_thread(self._workbench, root)
            stack.callback(lambda: self.app.close())
            await asyncio.to_thread(self.supervisor.start)
            stack.push_async_callback(asyncio.to_thread, self.supervisor.close)

            def handle_http(handler):
                self.streamable.handle(handler)

            enabled = self.config.get("enable_streamable_http", False)
            self.http = make_server(
                self.app,
                port=self.config["http_port"],
                daemon_token=token,
                streamable_http=handle_http if enabled else None,
                on_client=self.activity.client,
                on_mutation=self.activity.mutation,
            )
            self.http.handoff_codes = HandoffCodes()
            stack.callback(self.http.server_close)
            self.url = f"http://127.0.0.1:{self.http.server_port}"
            if enabled:
                with auth.state_directory(self.workspace) as directory:
                    auth.write_file(
                        directory, "mcp.token", self.http.mcp_token.encode("ascii")
                    )
                self.streamable = StreamableTransport(self.url)
                stack.push_async_callback(self.streamable.close)
            if root is not None:
                await self._enable_mcp(root)
                self._mark_studio()
            stack.callback(
                lambda: _remove_studio_liveness(
                    self.workspace / "studio-server.json", self.marker_inode
                )
            )
            self.http_thread = threading.Thread(
                target=self.http.serve_forever,
                kwargs={"poll_interval": 0.1},
                name="devbench-workbench-http",
                daemon=True,
            )
            self.http_thread.start()
            stack.push_async_callback(asyncio.to_thread, self.http.shutdown)
            server = await asyncio.start_unix_server(
                self.handle,
                sock=listener.dup(),
                limit=MCP_INPUT_BYTES,
                cleanup_socket=False,
            )
            async with server:
                try:
                    self._publish()
                    self.activity.client(0)
                    await self._wait()
                finally:
                    # Python 3.13 waits for connected transports on server exit.
                    # An idle shim must not prevent an approved explicit stop.
                    server.close()
                    server.close_clients()
                    await self._disconnect()


def serve(workspace: Path, config: dict, lock_fd: int) -> None:
    """Run on the detached child with the same flock held by its bootstrapper."""
    with ipc.daemon_listener(workspace, lock_fd) as (listener, path, token):
        asyncio.run(_Daemon(workspace, config, path).run(listener, token))
