"""Privacy-safe structured MCP diagnostics: field/port/line only, zero host paths or PII."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

from devharness.bio.critic import redact_pii_preserve_genes
from devharness.custody.canonical import FrozenContract, NonemptyText

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")
_PCT_HEX_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_DUP_PCT_BEFORE_HEX_RE = re.compile(r"%+(?=%[0-9A-Fa-f]{2})")
_EXCESS_PCT25_RE = re.compile(r"%(?:25)+(?=[0-9A-Fa-f]{2})", re.IGNORECASE)

_KNOWN_ROOT_SEG = r"(?:Users|home|tmp|var|private|opt|etc|srv|mnt|Volumes)"
_PATH_SPACE_CONT = (
    r"(?:(?:\s+[^\s,;\"'<>|/]+){1,6}/[^\s,;\"'<>|]+"
    r"|(?:\s+[A-Za-z0-9._-]+){1,6}\.[A-Za-z0-9]{1,8})*"
)
_ABS_PATH_RE = re.compile(
    rf"file://[^\s,;\"'<>|]*{_PATH_SPACE_CONT}"
    rf"|(?<![A-Za-z0-9._/-])~[A-Za-z0-9._-]*(?:/[^\s,;\"'<>|]+{_PATH_SPACE_CONT})+"
    rf"|(?<![A-Za-z0-9._/-])/{_KNOWN_ROOT_SEG}(?:/[^\s,;\"'<>|]+{_PATH_SPACE_CONT})+"
    r"|(?<![A-Za-z0-9._/-])(?:/[A-Za-z0-9._-]+){2,}"
)
_SAFE_SCHEMA_SUFFIX = (
    r"(?!id\b|ids\b|count\b|counts\b|forensics\b|proportions?\b|columns?\b|cols?\b"
    r"|meta(?:data)?\b|tables?\b|sheet\b|sizes?\b|info\b|levels?\b|groups?\b"
    r"|summary\b|status\b|matrix\b|data\b|files?\b|paths?\b|list\b|names\b|labels\b)"
)
_ENC_QUOTE = r"(?:['\"]|%(?:25)*2[27])"
_ENC_WS = r"(?:\s|%(?:25)*20)"
_ENC_DELIM = r"(?:[:=]|%(?:25)*3[ad])"
_VALUE_EXPR = (
    r"(?:'[^']+'|\"[^\"]+\""
    r"|\[[^\[\]]+\]"
    r"|\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}"
    r"|%(?:25)*22(?:(?!%(?:25)*22).)+%(?:25)*22"
    r"|%(?:25)*27(?:(?!%(?:25)*27).)+%(?:25)*27"
    r"|[#A-Za-z0-9_./:%-]{2,}|\d)"
)
_QUOTED_SENSITIVE_RE = re.compile(
    rf"{_ENC_QUOTE}?\b(?:donor|patient|subject|specimen|sample|mrn)(?:[-_\s]+id)?{_ENC_QUOTE}?"
    rf"{_ENC_WS}*{_ENC_DELIM}{_ENC_WS}*{_VALUE_EXPR}"
    r"|\b(?:donor|patient|subject|specimen|sample|mrn)[-_\s]+id"
    r"\s+(?:'[^']+'|\"[^\"]+\"|[#A-Za-z0-9_./:-]{2,})"
    rf"|\b(?:donor|patient|subject|specimen|mrn)[-_]{_SAFE_SCHEMA_SUFFIX}[A-Za-z0-9_.-]{{2,}}\b"
    rf"|\bsample[-_]{_SAFE_SCHEMA_SUFFIX}(?=[A-Za-z0-9_.-]*\d)[A-Za-z0-9_.-]{{2,}}\b"
    r"|\b(?:mrn|patient|subject|donor|specimen)\s*[-_#]?\s*\d[A-Za-z0-9_.-]*\b"
    r"|\b(?:mrn|patient|subject|donor|specimen)\s+(?=[A-Za-z0-9_.-]*\d)[A-Za-z0-9_.-]{2,}\b",
    re.IGNORECASE | re.DOTALL,
)
_DOB_RE = re.compile(
    rf"{_ENC_QUOTE}?(?<![A-Za-z0-9-])(?:dob|date[-_\s]+of[-_\s]+birth){_ENC_QUOTE}?{_ENC_WS}*(?:"
    rf"{_ENC_DELIM}{_ENC_WS}*(?:'[^']+'|\"[^\"]+\"|\[[^\[\]]+\]|[A-Za-z0-9_./%-]{{2,}})"
    r"|[-_\s]\s*['\"]?(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})['\"]?"
    r")",
    re.IGNORECASE | re.DOTALL,
)
_TOKEN_SECRET_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}|#?token=[A-Za-z0-9._~+/=-]{6,})",
    re.IGNORECASE,
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def _normalize_scrub_input(text: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", text))
    if _PCT_HEX_RE.search(cleaned):
        decoded = cleaned
        for _ in range(16):
            collapsed = _DUP_PCT_BEFORE_HEX_RE.sub("", decoded)
            next_decoded = unquote(collapsed)
            next_decoded = _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", next_decoded))
            if next_decoded == decoded:
                break
            decoded = next_decoded
        else:
            decoded = unquote(_EXCESS_PCT25_RE.sub("%", _DUP_PCT_BEFORE_HEX_RE.sub("", decoded)))
            decoded = _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", decoded))
        cleaned = decoded
    return cleaned


def _redact_private_identifiers(text: str, private_identifiers: Sequence[str]) -> str:
    cleaned = text
    for ident in sorted(
        {
            _ZERO_WIDTH_RE.sub("", unicodedata.normalize("NFKC", str(x).strip()))
            for x in private_identifiers
            if str(x).strip()
        },
        key=len,
        reverse=True,
    ):
        if ident:
            cleaned = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])",
                "[REDACTED_UNIT]",
                cleaned,
                flags=re.IGNORECASE,
            )
    return cleaned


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
    cleaned = _normalize_scrub_input(text)
    cleaned = _QUOTED_SENSITIVE_RE.sub("[REDACTED_UNIT]", cleaned)
    cleaned = _DOB_RE.sub("[REDACTED_PII]", cleaned)
    cleaned = _redact_private_identifiers(cleaned, private_identifiers)
    cleaned = redact_pii_preserve_genes(cleaned)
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
    cleaned = _redact_private_identifiers(cleaned, private_identifiers)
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
