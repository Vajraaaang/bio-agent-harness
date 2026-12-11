"""Privacy-safe structured MCP diagnostics: field/port/line only, zero host paths or PII."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

from devharness.bio.critic import redact_pii_preserve_genes
from devharness.custody.canonical import FrozenContract, NonemptyText

_INVISIBLE_OR_CTRL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    r"\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e"
    r"\u2060-\u2069\ufe00-\ufe0f\ufeff]"
)
_PCT_HEX_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_DUP_PCT_BEFORE_HEX_RE = re.compile(r"%+(?=%[0-9A-Fa-f]{2})")
_EXCESS_PCT25_RE = re.compile(r"%(?:25)+(?=[0-9A-Fa-f]{2})", re.IGNORECASE)

_KNOWN_ROOT_SEG = r"(?:Users|home|tmp|var|private|opt|etc|srv|mnt|Volumes)"
_PATH_STOPWORDS = (
    r"a|an|the|for|in|at|on|of|to|from|with|by|and|or|is|are|was|were|not|no|"
    r"has|have|had|did|does|can|cannot|failed|error|invalid|missing|"
    r"found|contains|unaffected|affected|while|when|where|during|"
    r"after|before|into|onto|as|but|than|that|this|which|using|via|"
    r"returned|raised|exited|because|since|should|must|will|would"
)
_PATH_SEG = r"[^\s,;:\"'<>|()\[\]{}/]+"
_PATH_NO_EXT_LOOKBEHIND = (
    r"(?<!\.[A-Za-z])"
    r"(?<!\.[A-Za-z0-9]{2})"
    r"(?<!\.[A-Za-z0-9]{3})"
    r"(?<!\.[A-Za-z0-9]{4})"
    r"(?<!\.[A-Za-z0-9]{5})"
    r"(?<!\.[A-Za-z0-9]{6})"
    r"(?<!\.[A-Za-z0-9]{7})"
    r"(?<!\.[A-Za-z0-9]{8})"
)
_PATH_SPACE_CONT = (
    rf"(?:(?:[ \t]+{_PATH_SEG}){{1,6}}/{_PATH_SEG}(?:/{_PATH_SEG})*)*"
    rf"(?:(?:[ \t]+[A-Za-z0-9._-]+){{1,6}}\.[A-Za-z0-9]{{1,8}}"
    rf"|{_PATH_NO_EXT_LOOKBEHIND}(?:[ \t]+(?!(?:{_PATH_STOPWORDS})\b)[A-Za-z0-9_-]{{2,}}){{1,6}})?"
)
_ABS_PATH_RE = re.compile(
    rf"(?<=\")(?:file://[^\r\n\"]*|~[A-Za-z0-9._-]*/[^\r\n\"]+|/{_KNOWN_ROOT_SEG}/[^\r\n\"]+)(?=\")"
    rf"|(?<=')(?:file://[^\r\n']*|~[A-Za-z0-9._-]*/[^\r\n']+|/{_KNOWN_ROOT_SEG}/[^\r\n']+)(?=')"
    rf"|file://(?:[^\s,;:\"'<>|()\[\]{{}}]+{_PATH_SPACE_CONT})?"
    rf"|(?<![A-Za-z0-9._/-])~[A-Za-z0-9._-]*(?:/{_PATH_SEG})+{_PATH_SPACE_CONT}"
    rf"|(?<![A-Za-z0-9._/-])/{_KNOWN_ROOT_SEG}(?:/{_PATH_SEG})+{_PATH_SPACE_CONT}"
    r"|(?<![A-Za-z0-9._/-])(?:/[A-Za-z0-9._-]+){2,}"
)
_SAFE_SCHEMA_SUFFIX = (
    r"(?!id\b|ids\b|count\b|counts\b|forensics\b|proportions?\b|columns?\b|cols?\b"
    r"|meta(?:data)?\b|tables?\b|sheet\b|sizes?\b|info\b|levels?\b|groups?\b"
    r"|summary\b|status\b|matrix\b|data\b|files?\b|paths?\b|list\b|names\b|labels\b)"
)
_KEY_SEP = r"(?:[-_+\s]|%(?:25)*(?:20|5f|2b))"
_ENC_QUOTE = r"(?:['\"]|%(?:25)*2[27])"
_ENC_WS = r"(?:\s|\+|%(?:25)*(?:20|2b))"
_ENC_DELIM = r"(?:[:=]|%(?:25)*3[ad])"
_SENSITIVE_UNIT_KEY = (
    rf"(?:donor|patient|subject|specimen|sample)(?:{_KEY_SEP}+ids?|s)?"
    rf"|mrn(?:{_KEY_SEP}+ids?|s)?"
    rf"|biological{_KEY_SEP}+unit{_KEY_SEP}+ids?"
)
_SENSITIVE_UNIT_ID_KEY = rf"(?:donor|patient|subject|specimen|sample|mrn){_KEY_SEP}+ids?"
_SENSITIVE_STRUCTURED_KEY = (
    rf"(?:{_SENSITIVE_UNIT_KEY}"
    rf"|(?:patient|donor|subject|specimen){_KEY_SEP}+names?"
    rf"|dobs?|date{_KEY_SEP}+of{_KEY_SEP}+birth|birth{_KEY_SEP}+date"
    rf"|ssn|social{_KEY_SEP}+security{_KEY_SEP}+number"
    rf"|emails?(?:{_KEY_SEP}+address)?"
    rf"|phones?(?:{_KEY_SEP}+number)?)"
)
_STRUCTURED_KEY_RE = re.compile(
    rf"(?:'{_SENSITIVE_STRUCTURED_KEY}'|\"{_SENSITIVE_STRUCTURED_KEY}\"|\b{_SENSITIVE_STRUCTURED_KEY}\b)"
    r"[ \t+]*[:=]",
    re.IGNORECASE,
)
_PII_TAG_KEY_RE = re.compile(
    r"(?:name|dob|birth|ssn|social|email|phone)",
    re.IGNORECASE,
)
_VALUE_EXPR = (
    r"(?:'(?:\\.|[^'\\])+'|\"(?:\\.|[^\"\\])+\""
    r"|\[[^\[\]]+\]"
    r"|\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}"
    r"|%(?:25)*22(?:(?!%(?:25)*22).)+%(?:25)*22"
    r"|%(?:25)*27(?:(?!%(?:25)*27).)+%(?:25)*27"
    r"|[#A-Za-z0-9_./:%+-]{2,}|\d)"
)
_QUOTED_SENSITIVE_RE = re.compile(
    rf"{_ENC_QUOTE}?\b(?:{_SENSITIVE_UNIT_KEY})\b{_ENC_QUOTE}?"
    rf"{_ENC_WS}*{_ENC_DELIM}{_ENC_WS}*(?:-\s+)?{_VALUE_EXPR}"
    rf"|\b(?:{_SENSITIVE_UNIT_ID_KEY})\b"
    r"(?:\s|\+)+(?:'(?:\\.|[^'\\])+'|\"(?:\\.|[^\"\\])+\"|[#A-Za-z0-9_./:+-]{2,})"
    rf"|\b(?:donor|patient|subject|specimen|mrn)[-_]{_SAFE_SCHEMA_SUFFIX}[A-Za-z0-9_.-]{{2,}}\b"
    rf"|\bsample[-_]{_SAFE_SCHEMA_SUFFIX}(?=[A-Za-z0-9_.-]*\d)[A-Za-z0-9_.-]{{2,}}\b"
    r"|\b(?:mrn|patient|subject|donor|specimen)\s*[-_+#]?\s*\d[A-Za-z0-9_.+-]*\b"
    r"|\b(?:mrn|patient|subject|donor|specimen)(?:\s|\+)+(?=[A-Za-z0-9_.+-]*\d)[A-Za-z0-9_.+-]{2,}\b",
    re.IGNORECASE | re.DOTALL,
)
_PATIENT_NAME_RE = re.compile(
    rf"{_ENC_QUOTE}?\b(?:patient|donor|subject|specimen){_KEY_SEP}+names?\b{_ENC_QUOTE}?"
    rf"{_ENC_WS}*{_ENC_DELIM}[ \t+]*"
    rf"(?:'(?:\\.|[^'\\])+'|\"(?:\\.|[^\"\\])+\""
    rf"|[A-Za-z][A-Za-z0-9'._+-]*"
    rf"(?:[ \t]+(?!(?:{_PATH_STOPWORDS})\b)[A-Za-z][A-Za-z0-9'._+-]*){{0,4}})",
    re.IGNORECASE,
)
_DOB_RE = re.compile(
    rf"{_ENC_QUOTE}?(?<![A-Za-z0-9-])(?:dobs?|date{_KEY_SEP}+of{_KEY_SEP}+birth|birth{_KEY_SEP}+date){_ENC_QUOTE}?{_ENC_WS}*(?:"
    rf"{_ENC_DELIM}{_ENC_WS}*(?:-\s+)?(?:'(?:\\.|[^'\\])+'|\"(?:\\.|[^\"\\])+\"|\[[^\[\]]+\]|[A-Za-z0-9_./%+-]{{2,}})"
    r"|[-_+\s]\s*['\"]?(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})['\"]?"
    r")",
    re.IGNORECASE | re.DOTALL,
)
_TOKEN_SECRET_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}|#?token=[A-Za-z0-9._~+/=-]{6,})",
    re.IGNORECASE,
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_SAFE_STUDIO_API_ROUTE_RE = re.compile(
    r"^(?:/api/(?:sessions/[A-Za-z0-9_-]{1,64}(?:/[A-Za-z0-9_.-]{1,128})*"
    r"|studio/[A-Za-z0-9_.-]{1,128}(?:/[A-Za-z0-9_.-]{1,128})*)"
    r"|/(?:inputs|outputs)(?:/[A-Za-z0-9_.-]{1,128})*)$"
)


def _scrub_abs_paths(text: str, *, preserve_api_routes: bool = False) -> str:
    if not preserve_api_routes:
        return _ABS_PATH_RE.sub("[REDACTED_PATH]", text)

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if ".." not in token and _SAFE_STUDIO_API_ROUTE_RE.fullmatch(token):
            return token
        return "[REDACTED_PATH]"

    return _ABS_PATH_RE.sub(_replace, text)


def strip_invisible_chars(text: str) -> str:
    """Strip invisible format/control characters (preserving tab, LF, CR)."""
    cleaned = _INVISIBLE_OR_CTRL_RE.sub("", text)
    if cleaned.isascii():
        return cleaned
    if any(
        unicodedata.category(ch) == "Cf"
        or (unicodedata.category(ch) == "Cc" and ch not in ("\t", "\n", "\r"))
        for ch in cleaned
    ):
        cleaned = "".join(
            ch
            for ch in cleaned
            if unicodedata.category(ch) != "Cf"
            and (unicodedata.category(ch) != "Cc" or ch in ("\t", "\n", "\r"))
        )
    return cleaned


def strip_invisible_and_nfkc(text: str) -> str:
    """Strip invisible format/control characters before and after NFKC normalization."""
    if text.isascii():
        return strip_invisible_chars(text)
    return strip_invisible_chars(unicodedata.normalize("NFKC", strip_invisible_chars(text)))


def _normalize_scrub_input(text: str) -> str:
    cleaned = strip_invisible_and_nfkc(text)
    if _PCT_HEX_RE.search(cleaned):
        decoded = cleaned
        for _ in range(16):
            collapsed = _DUP_PCT_BEFORE_HEX_RE.sub("", decoded)
            next_decoded = strip_invisible_and_nfkc(unquote(collapsed))
            if next_decoded == decoded:
                break
            decoded = next_decoded
        else:
            decoded = strip_invisible_and_nfkc(
                unquote(_EXCESS_PCT25_RE.sub("%", _DUP_PCT_BEFORE_HEX_RE.sub("", decoded)))
            )
        cleaned = decoded
    return cleaned


def _scan_quoted_end(text: str, start: int) -> int:
    quote = text[start]
    idx = start + 1
    n = len(text)
    while idx < n:
        ch = text[idx]
        if ch == "\\":
            idx += 2
            continue
        if ch == quote:
            return idx + 1
        idx += 1
    return n


def _scan_balanced_end(text: str, start: int) -> int:
    stack: list[str] = ["}" if text[start] == "{" else "]"]
    idx = start + 1
    n = len(text)
    while idx < n and stack:
        ch = text[idx]
        if ch in ('"', "'"):
            idx = _scan_quoted_end(text, idx)
            continue
        if ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]") and ch == stack[-1]:
            stack.pop()
        idx += 1
    return idx if not stack else n


def _scan_yaml_block_end(text: str, key_start: int, nl_start: int) -> int | None:
    line_start = text.rfind("\n", 0, key_start) + 1
    key_indent = 0
    while line_start + key_indent < key_start and text[line_start + key_indent] in (" ", "\t"):
        key_indent += 1
    idx = nl_start
    n = len(text)
    last_consumed: int | None = None
    while idx < n:
        if text[idx] == "\r":
            idx += 1
        if idx < n and text[idx] == "\n":
            idx += 1
        else:
            break
        line_indent = 0
        while idx < n and text[idx] in (" ", "\t"):
            line_indent += 1
            idx += 1
        line_end = text.find("\n", idx)
        if line_end == -1:
            line_end = n
        content = text[idx:line_end].rstrip("\r").strip()
        if not content:
            break
        is_yaml_item = content.startswith("-") and (len(content) == 1 or content[1] in (" ", "\t"))
        if line_indent > key_indent or (line_indent >= key_indent and is_yaml_item):
            last_consumed = line_end
            idx = line_end
        else:
            break
    return last_consumed


def _scrub_structured_sensitive(text: str) -> str:
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _STRUCTURED_KEY_RE.search(text, pos)
        if m is None:
            out.append(text[pos:])
            break
        key_text = m.group(0)
        tag = "[REDACTED_PII]" if _PII_TAG_KEY_RE.search(key_text) else "[REDACTED_UNIT]"
        j = m.end()
        while j < n and text[j] in (" ", "\t", "+"):
            j += 1
        end_pos: int | None = None
        if j < n and text[j] in ("\r", "\n"):
            end_pos = _scan_yaml_block_end(text, m.start(), j)
            if end_pos is None:
                k = j
                while k < n and text[k] in (" ", "\t", "\r", "\n"):
                    k += 1
                if k < n and text[k] in ("{", "["):
                    end_pos = _scan_balanced_end(text, k)
                elif k < n and text[k] in ('"', "'"):
                    end_pos = _scan_quoted_end(text, k)
        elif j < n and text[j] in ("{", "["):
            end_pos = _scan_balanced_end(text, j)
        elif j < n and text[j] in ('"', "'"):
            end_pos = _scan_quoted_end(text, j)

        if end_pos is not None:
            out.append(text[pos : m.start()])
            out.append(tag)
            pos = end_pos
        else:
            out.append(text[pos : m.end()])
            pos = m.end()
    return "".join(out)


@lru_cache(maxsize=512)
def _compile_private_id_pattern(raw_idents: tuple[str, ...]) -> re.Pattern[str] | None:
    idents = sorted(
        {cleaned for x in raw_idents if (cleaned := strip_invisible_and_nfkc(str(x).strip()))},
        key=len,
        reverse=True,
    )
    if not idents:
        return None
    alt = "|".join(re.escape(ident) for ident in idents)
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alt})(?![A-Za-z0-9])", re.IGNORECASE)


@lru_cache(maxsize=256)
def _compile_workspace_patterns(ws_candidates: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    patterns: list[re.Pattern[str]] = []
    for ws_cand in sorted(set(ws_candidates), key=len, reverse=True):
        ws_norm = ws_cand.rstrip("/")
        if ws_norm:
            patterns.append(
                re.compile(
                    rf"(?<![A-Za-z0-9._/-])(?:file://)?{re.escape(ws_norm)}"
                    rf"(?:/{_PATH_SEG}(?:/{_PATH_SEG})*{_PATH_SPACE_CONT}"
                    r"|/(?=$|[\s,;:\"'<>|)\]}])"
                    r"|(?=$|[\s,;:\"'<>|)\]}]))"
                )
            )
    return tuple(patterns)


class TextScrubber:
    """Pre-compiled PII, private-identifier, and workspace-path scrubber."""

    def __init__(
        self,
        *,
        workspace: Path | None = None,
        private_identifiers: Sequence[str] = (),
        max_length: int | None = 400,
        preserve_api_routes: bool = False,
    ) -> None:
        self._max_length = max_length
        self._preserve_api_routes = preserve_api_routes
        if workspace is not None:
            self._ws_patterns = _compile_workspace_patterns(
                (str(workspace.resolve()), str(workspace))
            )
        else:
            self._ws_patterns = ()
        self._priv_pattern = _compile_private_id_pattern(tuple(str(x) for x in private_identifiers))

    def scrub(self, text: str) -> str:
        """Scrub PII, private identifiers, and workspace/host filesystem prefixes."""
        if text == "":
            return ""
        cleaned = _normalize_scrub_input(text)
        if cleaned == "":
            return ""
        for ws_pat in self._ws_patterns:
            cleaned = ws_pat.sub("<WORKSPACE>", cleaned)
        cleaned = _scrub_abs_paths(cleaned, preserve_api_routes=self._preserve_api_routes)
        cleaned = _scrub_structured_sensitive(cleaned)
        cleaned = _PATIENT_NAME_RE.sub("[REDACTED_PII]", cleaned)
        cleaned = _QUOTED_SENSITIVE_RE.sub("[REDACTED_UNIT]", cleaned)
        cleaned = _DOB_RE.sub("[REDACTED_PII]", cleaned)
        if self._priv_pattern is not None:
            cleaned = self._priv_pattern.sub("[REDACTED_UNIT]", cleaned)
        cleaned = redact_pii_preserve_genes(cleaned)
        for ws_pat in self._ws_patterns:
            cleaned = ws_pat.sub("<WORKSPACE>", cleaned)
        cleaned = _TOKEN_SECRET_RE.sub("[REDACTED_SECRET]", cleaned)
        cleaned = _SSN_RE.sub("[REDACTED_PII]", cleaned)
        cleaned = _DOB_RE.sub("[REDACTED_PII]", cleaned)
        cleaned = _PATIENT_NAME_RE.sub("[REDACTED_PII]", cleaned)
        cleaned = _scrub_structured_sensitive(cleaned)
        cleaned = _QUOTED_SENSITIVE_RE.sub("[REDACTED_UNIT]", cleaned)
        if self._priv_pattern is not None:
            cleaned = self._priv_pattern.sub("[REDACTED_UNIT]", cleaned)
        cleaned = _scrub_abs_paths(cleaned, preserve_api_routes=self._preserve_api_routes)
        if self._max_length is not None:
            return cleaned[: self._max_length]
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
    max_length: int | None = 400,
    preserve_api_routes: bool = False,
) -> str:
    """Scrub PII, private sample/donor identifiers, and host filesystem prefixes."""
    if text == "":
        return ""
    return TextScrubber(
        workspace=workspace,
        private_identifiers=private_identifiers,
        max_length=max_length,
        preserve_api_routes=preserve_api_routes,
    ).scrub(text)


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
    scrubbed_msg = scrub_sensitive_text(
        message, workspace=workspace, private_identifiers=private_identifiers
    ).strip()
    return PrivacySafeDiagnostic(
        error_code=error_code,
        field=field,
        port=port,
        line=line,
        message=scrubbed_msg or "diagnostic_recorded",
    )
