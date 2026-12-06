"""Privacy-safe structured MCP diagnostics: field/port/line only, zero host paths or PII."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from devharness.bio.critic import redact_pii_preserve_genes
from devharness.custody.canonical import FrozenContract, NonemptyText

_KNOWN_ROOT_SEG = r"(?:Users|home|tmp|var|private|opt|etc|srv|mnt|Volumes)"
_PATH_SPACE_CONT = (
    r"(?:(?:\s+[^\s,;\"'<>|/]+){1,4}/[^\s,;\"'<>|]+"
    r"|\s+[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,8})*"
)
_ABS_PATH_RE = re.compile(
    rf"file://[^\s,;\"'<>|]*{_PATH_SPACE_CONT}"
    rf"|(?<![A-Za-z0-9._/-])~(?:/[^\s,;\"'<>|]+{_PATH_SPACE_CONT})+"
    rf"|(?<![A-Za-z0-9._/-])/{_KNOWN_ROOT_SEG}(?:/[^\s,;\"'<>|]+{_PATH_SPACE_CONT})+"
    r"|(?<![A-Za-z0-9._/-])(?:/[A-Za-z0-9._-]+){2,}"
)
_ENC_QUOTE = r"(?:['\"]|%22|%27)"
_ENC_WS = r"(?:\s|%20)"
_ENC_DELIM = r"(?:[:=]|%(?:25)*3[ad])"
_QUOTED_SENSITIVE_RE = re.compile(
    rf"{_ENC_QUOTE}?\b(?:donor|patient|subject|specimen|sample|mrn)(?:[-_]id)?{_ENC_QUOTE}?"
    rf"{_ENC_WS}*{_ENC_DELIM}{_ENC_WS}*"
    r"(?:'[^'\n]{1,64}'|\"[^\"\n]{1,64}\""
    r"|%22(?:(?!%22)[^\n]){1,64}%22|%27(?:(?!%27)[^\n]){1,64}%27"
    r"|[#A-Za-z0-9_./:%-]{2,}|\d)"
    r"|\b(?:donor|patient|subject|specimen|sample|mrn)[-_]id"
    r"\s+(?:'[^'\n]{1,64}'|\"[^\"\n]{1,64}\"|[#A-Za-z0-9_./:-]{2,})"
    r"|\b(?:donor|patient|subject|specimen|sample|mrn)[-_](?!id\b)[A-Za-z0-9_.-]{2,}\b"
    r"|\b(?:mrn|patient)\s*[-_#]?\s*\d[A-Za-z0-9_.-]*\b"
    r"|\b(?:mrn|patient)\s+(?=[A-Za-z0-9_.-]*\d)[A-Za-z0-9_.-]{2,}\b",
    re.IGNORECASE,
)
_DOB_RE = re.compile(
    rf"{_ENC_QUOTE}?(?<![A-Za-z0-9-])dob{_ENC_QUOTE}?{_ENC_WS}*(?:"
    rf"{_ENC_DELIM}{_ENC_WS}*(?:'[^'\n]{{1,32}}'|\"[^\"\n]{{1,32}}\"|[A-Za-z0-9_./%-]{{2,}})"
    r"|[-_\s]\s*['\"]?(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})['\"]?"
    r")",
    re.IGNORECASE,
)
_TOKEN_SECRET_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}|#?token=[A-Za-z0-9._~+/=-]{6,})",
    re.IGNORECASE,
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


class PrivacySafeDiagnostic(FrozenContract):
    """Structured error/warning diagnostic guaranteed free of PII and host filesystem paths."""

    error_code: NonemptyText
    severity: Literal["error", "warning", "info"] = "error"
    field: str | None = None
    port: str | None = None
    line: int | None = None
    message: NonemptyText


def scrub_sensitive_text(
    text: str,
    *,
    workspace: Path | None = None,
    private_identifiers: Sequence[str] = (),
) -> str:
    """Scrub PII, private sample/donor identifiers, and host filesystem prefixes."""
    cleaned = _QUOTED_SENSITIVE_RE.sub("[REDACTED_UNIT]", text)
    cleaned = _DOB_RE.sub("[REDACTED_PII]", cleaned)
    cleaned = redact_pii_preserve_genes(cleaned, private_identifiers=private_identifiers)
    if workspace is not None:
        for ws_cand in sorted({str(workspace.resolve()), str(workspace)}, key=len, reverse=True):
            if ws_cand:
                cleaned = re.sub(
                    rf"(?:file://)?{re.escape(ws_cand)}(?:/[^\s,;\"'<>|]+{_PATH_SPACE_CONT})*",
                    "<WORKSPACE>",
                    cleaned,
                )
    cleaned = _TOKEN_SECRET_RE.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _SSN_RE.sub("[REDACTED_PII]", cleaned)
    cleaned = _DOB_RE.sub("[REDACTED_PII]", cleaned)
    cleaned = _QUOTED_SENSITIVE_RE.sub("[REDACTED_UNIT]", cleaned)
    cleaned = _ABS_PATH_RE.sub("[REDACTED_PATH]", cleaned)
    return cleaned[:400] if cleaned else "diagnostic_recorded"


def to_opaque_workspace_path(path: Path, workspace: Path) -> str:
    """Validate path stays inside workspace and return an opaque workspace-relative path."""
    ws = workspace.resolve()
    resolved = path.resolve()
    if resolved == ws:
        return "."
    try:
        rel = resolved.relative_to(ws)
    except ValueError as exc:
        raise PermissionError("Path escapes authorized workspace boundary") from exc
    return rel.as_posix()


def build_diagnostic(
    *,
    error_code: str,
    message: str,
    field: str | None = None,
    port: str | None = None,
    line: int | None = None,
    workspace: Path | None = None,
    private_identifiers: Sequence[str] = (),
) -> PrivacySafeDiagnostic:
    """Construct a redacted PrivacySafeDiagnostic packet."""
    return PrivacySafeDiagnostic(
        error_code=error_code,
        field=field,
        port=port,
        line=line,
        message=scrub_sensitive_text(
            message, workspace=workspace, private_identifiers=private_identifiers
        ),
    )
