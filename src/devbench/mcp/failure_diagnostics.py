"""Structured, bounded, privacy-safe failure classification and diagnostics."""

from __future__ import annotations

import math
import os
import re
import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_STDERR_CAPTURE_BYTES = 16 * 1024
MAX_STDERR_TAIL_CHARS = 2048
MAX_SUMMARY_CHARS = 480
MAX_REMEDIATION_CHARS = 480
MAX_EXCEPTION_CHARS = 128

_ALLOWED_CONTAINER_ROOTS = (
    "/inputs",
    "/outputs",
    "/input",
    "/output",
    "/tmp",
    "/usr",
    "/opt",
    "/lib",
    "/lib64",
    "/bin",
    "/etc",
)
_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
_URL_OR_ABS_PATH_RE = re.compile(
    r"https?://[^\s'\"<>]+|"
    r"(?<![A-Za-z0-9_>])/(?:[A-Za-z0-9._+@~-]+/)+[A-Za-z0-9._+@~-]+"
)
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PY_EXC_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Exit|Interrupt))"
    r"(?::\s*(.*))?$"
)
_PY_WARN_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.]*Warning)(?::\s*(.*))?$"
)
_R_ERR_RE = re.compile(r"^Error(?:\s+in\s+([^:]+))?:\s*(.*)$")
_ISO_FRAC_RE = re.compile(r"(\.\d{6})\d+")

_SIGNAL_NAMES = {
    129: "SIGHUP",
    130: "SIGINT",
    131: "SIGQUIT",
    132: "SIGILL",
    134: "SIGABRT",
    135: "SIGBUS",
    136: "SIGFPE",
    137: "SIGKILL",
    139: "SIGSEGV",
    141: "SIGPIPE",
    142: "SIGALRM",
    143: "SIGTERM",
    153: "SIGXFSZ",
}

FAILURE_KINDS = frozenset(
    {
        "oom_killed",
        "timeout",
        "resource_quota_exceeded",
        "signal_killed",
        "script_exception",
        "kernel_execution_failed",
        "output_contract_violation",
        "scientific_refusal",
        "runtime_error",
    }
)


def sanitize_text(
    text: str | None,
    *,
    workspace: Path | None = None,
    max_chars: int = MAX_STDERR_TAIL_CHARS,
    keep_tail: bool = True,
) -> str:
    """Remove control characters, redact host paths, and enforce a strict char bound."""
    if not text:
        return ""
    no_ansi = _ANSI_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = _CTRL_RE.sub("", no_ansi)
    ws = str(workspace).rstrip("/") if workspace is not None else ""
    home = (os.environ.get("HOME") or "").rstrip("/")

    def _redact_path(match: re.Match[str]) -> str:
        value = match.group(0)
        if value.startswith(("http://", "https://")):
            return value
        if ws and (value == ws or value.startswith(ws + "/")):
            rel = value[len(ws) :].lstrip("/")
            return f"<workspace>/{Path(rel).name}" if rel else "<workspace>"
        for prefix in _ALLOWED_CONTAINER_ROOTS:
            if value == prefix or value.startswith(prefix + "/"):
                return value
        leaf = Path(value).name
        if home and len(home) > 1 and (value == home or value.startswith(home + "/")):
            return f"<host>/{leaf}" if leaf else "<host>"
        return f"<host>/{leaf}" if leaf else "<host>"

    cleaned = _URL_OR_ABS_PATH_RE.sub(_redact_path, cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if keep_tail:
        body = cleaned[-(max_chars - 4) :].lstrip("\n")
        return "...\n" + body
    return cleaned[: max_chars - 3].rstrip() + "..."


def _parse_python_exception(lines: list[str]) -> tuple[str | None, str | None]:
    window = lines[-40:]
    for line in reversed(window):
        match = _PY_EXC_RE.match(line)
        if match:
            exc_type = match.group(1)[:MAX_EXCEPTION_CHARS]
            msg = (match.group(2) or "").strip()
            return exc_type, (f"{exc_type}: {msg}" if msg else exc_type)
    # Match a Warning only when raised as a fatal traceback exception (e.g. -Werror)
    # on the final line, so routine library warnings never mask real errors.
    if (
        window
        and any(
            line.startswith("Traceback (most recent call last):") for line in window
        )
        and (warn_match := _PY_WARN_RE.match(window[-1]))
    ):
        exc_type = warn_match.group(1)[:MAX_EXCEPTION_CHARS]
        msg = (warn_match.group(2) or "").strip()
        return exc_type, (f"{exc_type}: {msg}" if msg else exc_type)
    return None, None


def _parse_r_exception(lines: list[str]) -> tuple[str | None, str | None]:
    start = max(-1, len(lines) - 41)
    for idx in range(len(lines) - 1, start, -1):
        line = lines[idx]
        match = _R_ERR_RE.match(line)
        if not match:
            continue
        ctx = (match.group(1) or "").strip()
        msg = (match.group(2) or "").strip()
        if not msg and idx + 1 < len(lines) and lines[idx + 1] != "Execution halted":
            msg = lines[idx + 1]
        detail = f"Error in {ctx}: {msg}" if ctx and msg else line
        return "RError", detail
    return None, None


def extract_exception_summary(
    stderr_text: str, *, language: str | None = None
) -> tuple[str | None, str | None]:
    """Parse the primary Python or R exception type and diagnostic line from stderr."""
    lines = [line.strip() for line in stderr_text.splitlines() if line.strip()]
    if not lines:
        return None, None
    if language in (None, "python"):
        found = _parse_python_exception(lines)
        if found[0] is not None:
            return found
    if language in (None, "r"):
        found = _parse_r_exception(lines)
        if found[0] is not None:
            return found
    for line in reversed(lines[-10:]):
        if line not in {"Execution halted", "Calls:"}:
            return None, line
    return None, lines[-1]


def _set_optional_scalar_fields(
    doc: dict[str, Any],
    *,
    exit_code: int | None,
    oom_killed: bool | None,
    timed_out: bool | None,
    signal: str | None,
    memory_limit_mb: int | None,
    timeout_sec: int | None,
    elapsed_sec: float | None,
    exception_type: str | None,
    unit_key: str | None,
) -> None:
    if type(exit_code) is int and -255 <= exit_code <= 255:
        doc["exit_code"] = exit_code
    if isinstance(oom_killed, bool):
        doc["oom_killed"] = oom_killed
    if isinstance(timed_out, bool):
        doc["timed_out"] = timed_out
    if isinstance(signal, str) and signal.strip():
        doc["signal"] = signal.strip()[:32]
    if type(memory_limit_mb) is int and memory_limit_mb >= 1:
        doc["memory_limit_mb"] = memory_limit_mb
    if type(timeout_sec) is int and timeout_sec >= 1:
        doc["timeout_sec"] = timeout_sec
    if (
        isinstance(elapsed_sec, (int, float))
        and not isinstance(elapsed_sec, bool)
        and math.isfinite(elapsed_sec)
        and elapsed_sec >= 0
    ):
        doc["elapsed_sec"] = round(float(elapsed_sec), 3)
    if isinstance(exception_type, str) and exception_type.strip():
        doc["exception_type"] = exception_type.strip()[:MAX_EXCEPTION_CHARS]
    if isinstance(unit_key, str) and unit_key.strip():
        doc["unit_key"] = unit_key.strip()[:128]


def make_diagnostics(
    *,
    error_code: str,
    failure_kind: str,
    summary: str,
    remediation: str | None = None,
    exit_code: int | None = None,
    oom_killed: bool | None = None,
    timed_out: bool | None = None,
    signal: str | None = None,
    memory_limit_mb: int | None = None,
    timeout_sec: int | None = None,
    elapsed_sec: float | None = None,
    exception_type: str | None = None,
    unit_key: str | None = None,
    stderr_tail: str | None = None,
    expected_outputs: list[str] | None = None,
    observed_outputs: list[str] | None = None,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Construct a schema-valid, strictly bounded failure_diagnostics document."""
    kind = failure_kind if failure_kind in FAILURE_KINDS else "runtime_error"
    code = str(error_code or "").strip()[:128] or "runtime_error"
    clean_summary = (
        sanitize_text(
            summary,
            workspace=workspace,
            max_chars=MAX_SUMMARY_CHARS,
            keep_tail=False,
        )
        or f"Run failed with {code}."
    )
    doc: dict[str, Any] = {
        "error_code": code,
        "failure_kind": kind,
        "summary": clean_summary,
    }
    if remediation:
        clean_rem = sanitize_text(
            remediation,
            workspace=workspace,
            max_chars=MAX_REMEDIATION_CHARS,
            keep_tail=False,
        )
        if clean_rem:
            doc["remediation"] = clean_rem
    _set_optional_scalar_fields(
        doc,
        exit_code=exit_code,
        oom_killed=oom_killed,
        timed_out=timed_out,
        signal=signal,
        memory_limit_mb=memory_limit_mb,
        timeout_sec=timeout_sec,
        elapsed_sec=elapsed_sec,
        exception_type=exception_type,
        unit_key=unit_key,
    )
    if stderr_tail:
        clean_err = sanitize_text(
            stderr_tail,
            workspace=workspace,
            max_chars=MAX_STDERR_TAIL_CHARS,
            keep_tail=True,
        )
        if clean_err:
            doc["stderr_tail"] = clean_err
    if expected_outputs is not None:
        doc["expected_outputs"] = [
            leaf
            for x in sorted(str(item) for item in expected_outputs)
            if (leaf := Path(x).name[:160])
        ][:64]
    if observed_outputs is not None:
        doc["observed_outputs"] = [
            leaf
            for x in sorted(str(item) for item in observed_outputs)
            if (leaf := Path(x).name[:160])
        ][:64]
    return doc


def _classify_signal_kill(
    *,
    exit_code: int,
    is_tier2: bool,
    mem_label: str,
    common: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    if exit_code == 153:
        code = "resource_quota_exceeded"
        return code, make_diagnostics(
            error_code=code,
            failure_kind="resource_quota_exceeded",
            summary=(
                "Container process exceeded the per-file output size limit "
                "(SIGXFSZ, exit code 153)."
            ),
            remediation=(
                "Write compact summary or aggregate outputs within the 64 MiB "
                "per-file limit."
            ),
            exit_code=153,
            oom_killed=False,
            timed_out=False,
            signal="SIGXFSZ",
            **common,
        )
    signal_name = _SIGNAL_NAMES.get(exit_code, f"SIG{exit_code - 128}")
    code = "container_signal_killed" if is_tier2 else "kernel_execution_failed"
    summary = f"Container process terminated by {signal_name} (exit code {exit_code})."
    if exit_code == 137:
        remediation = (
            f"SIGKILL (exit code 137) without timeout often indicates a memory "
            f"limit kill ({mem_label}) inside a child process. Inspect peak memory "
            "usage or freeze a revised plan with higher resource_override.memory_mb."
        )
    else:
        remediation = (
            f"Inspect stderr_tail and native library inputs; the process crashed "
            f"with {signal_name}."
        )
    return code, make_diagnostics(
        error_code=code,
        failure_kind="signal_killed",
        summary=summary,
        remediation=remediation,
        exit_code=exit_code,
        oom_killed=False,
        timed_out=False,
        signal=signal_name,
        **common,
    )


def _classify_nonzero_exit(
    *,
    exit_code: int | None,
    clean_stderr: str,
    is_tier2: bool,
    language: str | None,
    mem_label: str,
    common: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    exc_type, detail_line = extract_exception_summary(clean_stderr, language=language)
    code = "script_execution_failed" if is_tier2 else "kernel_execution_failed"
    kind = "script_exception" if is_tier2 else "kernel_execution_failed"
    lang_label = (
        "R"
        if language == "r"
        else (language or "Exploratory").capitalize()
    )
    label = f"{lang_label} script" if is_tier2 else "Mounted kernel"
    if detail_line:
        summary = f"{label} exited with code {exit_code}: {detail_line}"
    elif exit_code is not None:
        summary = f"{label} exited with nonzero status {exit_code}."
    else:
        summary = f"{label} did not complete successfully."

    stderr_lower = clean_stderr.lower()
    if exc_type == "MemoryError" or "cannot allocate vector" in stderr_lower:
        remediation = (
            f"Process hit an out-of-memory error under the {mem_label} limit. "
            "Reduce peak memory usage or freeze a revised plan with a higher "
            "resource_override.memory_mb."
        )
    elif exc_type in {"ModuleNotFoundError", "ImportError"} or (
        "there is no package called" in stderr_lower
    ):
        remediation = (
            "Select a pinned base image with the required packages installed "
            "(via list_kernels_and_methods) or remove the missing import."
        )
    elif is_tier2:
        remediation = (
            "Inspect failure_diagnostics.stderr_tail, fix the script or input "
            "assumptions, and freeze a revised plan."
        )
    else:
        remediation = (
            "Inspect failure_diagnostics.stderr_tail and verify input formatting, "
            "parameters, and resource limits."
        )

    return code, make_diagnostics(
        error_code=code,
        failure_kind=kind,
        summary=summary,
        remediation=remediation,
        exit_code=exit_code,
        oom_killed=False,
        timed_out=False,
        exception_type=exc_type,
        **common,
    )


def _classify_start_failure(
    *,
    attach_exit_code: int | None,
    clean_stderr: str,
    common: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    _exc_type, detail_line = extract_exception_summary(clean_stderr)
    code = "runtime_prerequisite_missing"
    summary = (
        f"Container failed to start before execution: {detail_line}"
        if detail_line
        else "Container failed to start before execution."
    )
    ec = (
        attach_exit_code
        if type(attach_exit_code) is int
        and -255 <= attach_exit_code <= 255
        and attach_exit_code != 0
        else None
    )
    return code, make_diagnostics(
        error_code=code,
        failure_kind="runtime_error",
        summary=summary,
        remediation=(
            "Inspect failure_diagnostics.stderr_tail, container engine status, "
            "image availability, and resource/mount limits."
        ),
        exit_code=ec,
        oom_killed=False,
        timed_out=False,
        **common,
    )


def _container_never_started(
    info: dict[str, Any],
    *,
    exit_code: int | None,
    docker_error: str,
    attach_exit_code: int | None,
) -> bool:
    status_str = info.get("Status")
    started_at = info.get("StartedAt")
    if status_str == "created":
        return True
    if (
        isinstance(started_at, str)
        and started_at.startswith("0001-")
        and status_str != "exited"
    ):
        return True
    return exit_code == 0 and (
        bool(docker_error)
        or (type(attach_exit_code) is int and attach_exit_code != 0)
    )


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or raw.startswith("0001-"):
        return None
    normalized = _ISO_FRAC_RE.sub(r"\1", raw)
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _state_elapsed_sec(info: dict[str, Any]) -> float | None:
    started = _parse_iso_timestamp(info.get("StartedAt"))
    finished = _parse_iso_timestamp(info.get("FinishedAt"))
    if started is None or finished is None:
        return None
    delta = (finished - started).total_seconds()
    return delta if math.isfinite(delta) and delta >= 0.0 else None


def _combine_stderr_and_error(stderr_text: str, docker_error: str) -> str:
    err = stderr_text.strip()
    d_err = docker_error.strip()
    if err and d_err and d_err not in err:
        return f"{err}\n{d_err}"
    return err or d_err


def _classify_quota_kill(
    *,
    exit_code: int | None,
    docker_error: str,
    common: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    code = "resource_quota_exceeded"
    summary = (
        docker_error
        if docker_error
        else "Container process exceeded a configured resource quota."
    )
    return code, make_diagnostics(
        error_code=code,
        failure_kind="resource_quota_exceeded",
        summary=summary,
        remediation=(
            "Reduce scratch disk usage, thread/process count, or output size "
            "to stay within the container resource ceiling."
        ),
        exit_code=exit_code,
        oom_killed=False,
        timed_out=False,
        **common,
    )


def classify_container_failure(
    *,
    state: dict[str, Any] | None,
    stderr_text: str = "",
    memory_limit_mb: int | None = None,
    timeout_sec: int | None = None,
    elapsed_sec: float | None = None,
    lane: str = "tier2_exploratory",
    language: str | None = None,
    timed_out_by_host: bool = False,
    attach_exit_code: int | None = None,
    unit_key: str | None = None,
    workspace: Path | None = None,
) -> tuple[str, dict[str, Any]]:
    """Classify an isolated container failure into an accurate error code and report."""
    info = state if isinstance(state, dict) else {}
    raw_exit = info.get("ExitCode")
    exit_code = raw_exit if type(raw_exit) is int else None
    oom_killed = bool(info.get("OOMKilled"))
    quota_exceeded = bool(info.get("QuotaExceeded"))
    docker_error = str(info.get("Error") or "").strip()

    clean_stderr = sanitize_text(
        _combine_stderr_and_error(stderr_text, docker_error),
        workspace=workspace,
        max_chars=MAX_STDERR_TAIL_CHARS,
        keep_tail=True,
    )
    state_elapsed = _state_elapsed_sec(info)
    valid_host_elapsed = (
        float(elapsed_sec)
        if isinstance(elapsed_sec, (int, float))
        and not isinstance(elapsed_sec, bool)
        and math.isfinite(elapsed_sec)
        and elapsed_sec >= 0.0
        else None
    )
    effective_elapsed = (
        max(valid_host_elapsed, state_elapsed)
        if valid_host_elapsed is not None and state_elapsed is not None
        else (valid_host_elapsed if valid_host_elapsed is not None else state_elapsed)
    )
    timed_out = bool(
        timed_out_by_host
        or exit_code == 124
        or (
            exit_code == 137
            and not oom_killed
            and timeout_sec is not None
            and effective_elapsed is not None
            and effective_elapsed >= max(0.0, float(timeout_sec) - 1.5)
        )
    )
    is_tier2 = lane == "tier2_exploratory"
    mem_label = f"{memory_limit_mb} MiB" if memory_limit_mb else "configured"
    common: dict[str, Any] = {
        "memory_limit_mb": memory_limit_mb,
        "timeout_sec": timeout_sec,
        "elapsed_sec": effective_elapsed,
        "unit_key": unit_key,
        "stderr_tail": clean_stderr or None,
    }

    if oom_killed:
        code = "container_oom_killed"
        ec = exit_code if exit_code is not None else 137
        return code, make_diagnostics(
            error_code=code,
            failure_kind="oom_killed",
            summary=(
                f"Container exceeded its {mem_label} memory limit and was killed "
                f"(OOMKilled, exit code {ec})."
            ),
            remediation=(
                "Freeze a revised plan with a larger resource_override.memory_mb "
                "within container engine capacity, or reduce peak memory usage "
                "(for example, stream target datasets via h5py instead of eagerly "
                "loading full layers with AnnData)."
            ),
            exit_code=ec,
            oom_killed=True,
            timed_out=False,
            signal="SIGKILL",
            **common,
        )

    if timed_out:
        code = "container_timeout"
        limit_label = f"{timeout_sec}s" if timeout_sec else "configured"
        suffix = f" (exit code {exit_code})." if exit_code is not None else "."
        return code, make_diagnostics(
            error_code=code,
            failure_kind="timeout",
            summary=f"Container exceeded its {limit_label} execution timeout{suffix}",
            remediation=(
                "Optimize the computation or freeze a revised plan with a higher "
                "resource_override.timeout_sec."
            ),
            exit_code=exit_code,
            oom_killed=False,
            timed_out=True,
            signal="SIGKILL" if exit_code == 137 else None,
            **common,
        )

    if quota_exceeded:
        return _classify_quota_kill(
            exit_code=exit_code,
            docker_error=docker_error,
            common=common,
        )

    if _container_never_started(
        info,
        exit_code=exit_code,
        docker_error=docker_error,
        attach_exit_code=attach_exit_code,
    ):
        return _classify_start_failure(
            attach_exit_code=attach_exit_code,
            clean_stderr=clean_stderr,
            common=common,
        )

    if exit_code is not None and exit_code > 128:
        return _classify_signal_kill(
            exit_code=exit_code,
            is_tier2=is_tier2,
            mem_label=mem_label,
            common=common,
        )

    return _classify_nonzero_exit(
        exit_code=exit_code,
        clean_stderr=clean_stderr,
        is_tier2=is_tier2,
        language=language,
        mem_label=mem_label,
        common=common,
    )


class BoundedStreamCapture:
    """Drain a subprocess byte stream on a daemon thread, keeping only the tail."""

    def __init__(self, stream: Any, max_bytes: int = MAX_STDERR_CAPTURE_BYTES) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._drain, name="devbench-stderr-drain", daemon=True
        )
        self._thread.start()

    def _append_bounded(self, chunk: bytes) -> None:
        with self._lock:
            self._chunks.append(chunk)
            self._size += len(chunk)
            while self._size > self._max_bytes and self._chunks:
                dropped = self._chunks.popleft()
                self._size -= len(dropped)
                overflow = self._max_bytes - self._size
                if self._size < self._max_bytes and len(dropped) > overflow:
                    keep = dropped[-overflow:]
                    self._chunks.appendleft(keep)
                    self._size += len(keep)
                    break

    def _drain(self) -> None:
        read_chunk = getattr(self._stream, "read1", None)
        if not callable(read_chunk):
            read_chunk = self._stream.read
        try:
            while True:
                chunk = read_chunk(4096)
                if not chunk:
                    break
                self._append_bounded(chunk)
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._stream.close()
            except OSError:
                pass

    def finish(self, timeout: float = 2.0) -> str:
        self._thread.join(timeout=timeout)
        with self._lock:
            raw = b"".join(self._chunks)
        return raw[-self._max_bytes :].decode("utf-8", "replace")


def extract_diagnostics_from_stage(stage: Any) -> dict[str, Any] | None:
    """Return validated failure_diagnostics from a decoded stage_json dict, if any."""
    if not isinstance(stage, dict):
        return None
    diag = stage.get("failure_diagnostics")
    if not isinstance(diag, dict):
        return None
    if not (
        isinstance(diag.get("error_code"), str)
        and isinstance(diag.get("failure_kind"), str)
        and isinstance(diag.get("summary"), str)
    ):
        return None
    return diag


def _trim_output_lists(diag: dict[str, Any], within_budget: Callable[[], bool]) -> None:
    for field in ("observed_outputs", "expected_outputs"):
        items = diag.get(field)
        if not isinstance(items, list):
            continue
        while len(items) > 1 and not within_budget():
            items = items[: len(items) // 2]
            diag[field] = items
        if not within_budget():
            diag.pop(field, None)


def _trim_stderr_tail(diag: dict[str, Any], within_budget: Callable[[], bool]) -> None:
    stderr = diag.get("stderr_tail")
    if not isinstance(stderr, str) or not stderr:
        return
    for limit in (1024, 512, 256, 128):
        if within_budget():
            return
        if len(stderr) > limit:
            stderr = "...\n" + stderr[-(limit - 4) :].lstrip("\n")
            diag["stderr_tail"] = stderr
    if not within_budget():
        diag.pop("stderr_tail", None)


def fit_failure_diagnostics(
    data: dict[str, Any], within_budget: Callable[[], bool]
) -> bool:
    """Progressively trim non-essential failure_diagnostics fields to fit payload."""
    if within_budget():
        return True
    raw_diag = data.get("failure_diagnostics")
    if not isinstance(raw_diag, dict):
        return False
    diag = dict(raw_diag)
    data["failure_diagnostics"] = diag
    _trim_output_lists(diag, within_budget)
    _trim_stderr_tail(diag, within_budget)
    if not within_budget() and "remediation" in diag:
        diag.pop("remediation", None)
    summary = diag.get("summary")
    if isinstance(summary, str):
        for limit in (256, 128, 64):
            if within_budget():
                break
            if len(summary) > limit:
                summary = summary[: limit - 3].rstrip() + "..."
                diag["summary"] = summary
    return within_budget()


_FALLBACK_BLOCKED_MAP: dict[str, tuple[str, str, str]] = {
    "scientific_refusal": (
        "scientific_refusal",
        "Run refused by scientific eligibility, design, or output contract checks.",
        "Review input eligibility, experimental design, and required output formats.",
    ),
    "resource_quota_exceeded": (
        "resource_quota_exceeded",
        "Run exceeded a configured file size, memory, or output resource quota.",
        "Reduce input/output sizes or adjust resource_override within engine limits.",
    ),
    "runtime_prerequisite_missing": (
        "runtime_error",
        "Required container runtime, pinned image, or isolation prerequisite failed.",
        "Verify local container engine status and pinned image availability.",
    ),
    "plan_identity_mismatch": (
        "runtime_error",
        "Verified plan, input, or output identity did not match the frozen digest.",
        "Confirm inputs were not modified after registration and re-freeze the plan.",
    ),
    "input_scope_violation": (
        "runtime_error",
        "Run input or output path violated workspace isolation or scope rules.",
        "Use registered workspace-scoped inputs and regular output files only.",
    ),
    "awaiting_information": (
        "scientific_refusal",
        "Required input bindings or metadata columns were missing for execution.",
        "Provide the required input bindings and metadata columns, then re-freeze.",
    ),
}


def fallback_blocked_diagnostics(
    error_code: str,
    *,
    unit_key: str | None = None,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Construct bounded diagnostics for an unannotated OperationBlocked failure."""
    code = str(error_code or "").strip()[:128] or "runtime_error"
    kind, summary, remediation = _FALLBACK_BLOCKED_MAP.get(
        code,
        (
            "runtime_error",
            f"Run blocked with {code}.",
            "Inspect run status and input/plan requirements before retrying.",
        ),
    )
    return make_diagnostics(
        error_code=code,
        failure_kind=kind,
        summary=summary,
        remediation=remediation,
        unit_key=unit_key,
        workspace=workspace,
    )
