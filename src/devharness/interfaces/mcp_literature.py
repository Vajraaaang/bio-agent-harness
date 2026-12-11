"""Allowlisted HTTPS-only public literature broker (disabled in private_offline mode)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, unquote, unquote_plus, urlparse

import httpx

from devharness.custody.canonical import parse_strict_json
from devharness.custody.policy import WorkspaceMode
from devharness.interfaces.mcp_diagnostics import scrub_sensitive_text

_INVISIBLE_OR_CTRL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    r"\u00ad\u034f\u061c\u180e\u200b-\u200f\u202a-\u202e"
    r"\u2060-\u2069\ufe00-\ufe0f\ufeff]"
)
_WS_RUN_RE = re.compile(r"\s+")

ALLOWED_LITERATURE_HOSTS: frozenset[str] = frozenset(
    {
        "api.openalex.org",
        "eutils.ncbi.nlm.nih.gov",
        "www.ebi.ac.uk",
        "api.crossref.org",
    }
)

HttpGetter = Callable[[str, float], tuple[int, bytes]]


MAX_LITERATURE_BYTES = 524_288
DEFAULT_LITERATURE_TIMEOUT_SEC = 20.0
_ORIG_HTTPX_CLIENT_GET = httpx.Client.get


def _build_provider_url(provider: str, encoded_query: str, limit: int) -> str:
    if provider == "europepmc":
        return (
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
            f"?query={encoded_query}&format=json&resultType=lite&pageSize={limit}"
        )
    if provider == "openalex":
        return (
            f"https://api.openalex.org/works?search={encoded_query}"
            f"&select=id,title,doi,publication_year,authorships,primary_location"
            f"&per-page={limit}"
        )
    raise ValueError(f"Unsupported literature provider: {provider!r}")


def _format_openalex_authors(authorships: Any) -> str:
    if not isinstance(authorships, list):
        return ""
    names: list[str] = []
    for entry in authorships:
        if not isinstance(entry, dict):
            continue
        author = entry.get("author")
        if isinstance(author, dict) and author.get("display_name"):
            names.append(str(author["display_name"]).strip())
        if len(names) >= 5:
            break
    if not names:
        return ""
    suffix = " et al." if len(authorships) > 5 else ""
    return (", ".join(names) + suffix)[:200]


def _parse_literature_results(provider: str, payload: Any, limit: int) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if not isinstance(payload, dict):
        return items
    if provider == "europepmc":
        raw_rl = payload.get("resultList")
        raw_list = raw_rl.get("result") if isinstance(raw_rl, dict) else None
        if not isinstance(raw_list, list):
            raw_list = []
        for r in raw_list[:limit]:
            if not isinstance(r, dict):
                continue
            pmid = str(r.get("pmid") or "").strip()
            doi = str(r.get("doi") or "").strip()
            url = (
                f"https://doi.org/{doi}"
                if doi
                else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")
            )
            pub_year = r.get("pubYear")
            items.append(
                {
                    "title": str(r.get("title") or "")[:240],
                    "authors": str(r.get("authorString") or "")[:200],
                    "journal": str(r.get("journalTitle") or "")[:120],
                    "pmid": pmid,
                    "doi": doi,
                    "year": "" if pub_year is None else str(pub_year),
                    "url": url,
                }
            )
    elif provider == "openalex":
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raw_results = []
        for r in raw_results[:limit]:
            if not isinstance(r, dict):
                continue
            raw_doi = str(r.get("doi") or "").strip()
            doi_clean = raw_doi.replace("https://doi.org/", "").replace("http://doi.org/", "")
            primary_loc = r.get("primary_location")
            source = primary_loc.get("source") if isinstance(primary_loc, dict) else None
            journal = (
                str(source.get("display_name") or "")[:120] if isinstance(source, dict) else ""
            )
            url = (
                raw_doi
                if raw_doi.startswith("https://")
                else (f"https://doi.org/{doi_clean}" if doi_clean else str(r.get("id") or ""))
            )
            pub_year = r.get("publication_year")
            items.append(
                {
                    "title": str(r.get("title") or "")[:240],
                    "authors": _format_openalex_authors(r.get("authorships")),
                    "journal": journal,
                    "doi": raw_doi,
                    "year": "" if pub_year is None else str(pub_year),
                    "url": url,
                }
            )
    return items


def _default_http_get(url: str, timeout: float) -> tuple[int, bytes]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in ALLOWED_LITERATURE_HOSTS:
        raise PermissionError(f"Blocked non-allowlisted literature URL: {parsed.netloc}")
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        if httpx.Client.get is not _ORIG_HTTPX_CLIENT_GET:
            resp = client.get(url, headers={"Accept": "application/json"})
            if len(resp.content) > MAX_LITERATURE_BYTES:
                raise RuntimeError(
                    f"Literature response exceeds bounded {MAX_LITERATURE_BYTES} byte limit"
                )
            return int(resp.status_code), resp.content
        with client.stream("GET", url, headers={"Accept": "application/json"}) as resp:
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > MAX_LITERATURE_BYTES:
                    raise RuntimeError(
                        f"Literature response exceeds bounded {MAX_LITERATURE_BYTES} byte limit"
                    )
                chunks.append(chunk)
            return int(resp.status_code), b"".join(chunks)


def _strip_invisible_chars(text: str) -> str:
    cleaned = _INVISIBLE_OR_CTRL_RE.sub("", text)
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


def _strip_invisible_and_nfkc(text: str) -> str:
    return _strip_invisible_chars(unicodedata.normalize("NFKC", _strip_invisible_chars(text)))


def _decode_fixed_point(text: str, decoder: Callable[[str], str]) -> str:
    decoded = _strip_invisible_and_nfkc(text)
    if "%%" in decoded:
        raise ValueError("Literature query contains malformed percent-encoding")
    for _ in range(16):
        next_decoded = _strip_invisible_and_nfkc(decoder(decoded))
        if "%%" in next_decoded:
            raise ValueError("Literature query contains malformed percent-encoding")
        if next_decoded == decoded:
            break
        decoded = next_decoded
    else:
        if _strip_invisible_and_nfkc(decoder(decoded)) != decoded:
            raise ValueError("Literature query contains excessive URL-encoding nesting")
    return decoded


def _normalize_and_scrub_query(
    query: str,
    *,
    workspace: Path | None,
    private_identifiers: Sequence[str],
) -> str:
    if not query or not query.strip():
        raise ValueError("Literature query must be non-empty")
    decoded_raw = _decode_fixed_point(query, unquote)
    if not decoded_raw.strip():
        raise ValueError("Literature query must be non-empty")
    scrubbed_pass1 = scrub_sensitive_text(
        decoded_raw, workspace=workspace, private_identifiers=private_identifiers
    )
    decoded_plus = _decode_fixed_point(scrubbed_pass1, unquote_plus)
    scrubbed_raw = scrub_sensitive_text(
        decoded_plus, workspace=workspace, private_identifiers=private_identifiers
    )
    if not scrubbed_raw.strip():
        raise ValueError("Literature query must be non-empty after PII scrubbing")
    for ident in sorted(
        {_strip_invisible_and_nfkc(str(x).strip()) for x in private_identifiers if str(x).strip()},
        key=len,
        reverse=True,
    ):
        if ident:
            scrubbed_raw = re.sub(
                rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])",
                "[REDACTED_UNIT]",
                scrubbed_raw,
                flags=re.IGNORECASE,
            )
    scrubbed_query = _WS_RUN_RE.sub(
        " ",
        scrubbed_raw.replace("[REDACTED_PII]", "")
        .replace("[REDACTED_UNIT]", "")
        .replace("[REDACTED_PATH]", "")
        .replace("[REDACTED_SECRET]", "")
        .replace("<WORKSPACE>", ""),
    ).strip()
    if not scrubbed_query or not any(ch.isalnum() for ch in scrubbed_query):
        raise ValueError("Literature query must be non-empty after PII scrubbing")
    return scrubbed_query


def search_public_literature(
    *,
    query: str,
    workspace_mode: WorkspaceMode,
    provider: str = "europepmc",
    max_results: int = 5,
    workspace: Path | None = None,
    private_identifiers: Sequence[str] = (),
    http_get: HttpGetter | None = None,
) -> dict[str, Any]:
    """Query an allowlisted public literature API after failing closed in private_offline."""
    if workspace_mode != "public_only":
        raise PermissionError(
            "Literature broker is disabled in 'private_offline' workspaces to prevent egress"
        )
    scrubbed_query = _normalize_and_scrub_query(
        query, workspace=workspace, private_identifiers=private_identifiers
    )

    limit = max(1, min(int(max_results), 10))
    encoded = quote_plus(scrubbed_query)
    effective_provider = provider
    fallback_from: str | None = None
    url = _build_provider_url(effective_provider, encoded, limit)
    parsed_url = urlparse(url)
    if parsed_url.scheme != "https" or parsed_url.netloc.lower() not in ALLOWED_LITERATURE_HOSTS:
        raise PermissionError(f"Blocked non-allowlisted host: {parsed_url.netloc}")

    getter = http_get or _default_http_get
    try:
        status_code, body = getter(url, DEFAULT_LITERATURE_TIMEOUT_SEC)
    except (httpx.TimeoutException, httpx.TransportError, TimeoutError):
        if effective_provider != "europepmc":
            raise
        fallback_from = effective_provider
        effective_provider = "openalex"
        fb_url = _build_provider_url(effective_provider, encoded, limit)
        fb_parsed = urlparse(fb_url)
        if fb_parsed.scheme != "https" or fb_parsed.netloc.lower() not in ALLOWED_LITERATURE_HOSTS:
            raise PermissionError(f"Blocked non-allowlisted host: {fb_parsed.netloc}") from None
        status_code, body = getter(fb_url, DEFAULT_LITERATURE_TIMEOUT_SEC)

    if status_code != 200:
        raise RuntimeError(f"Literature provider returned HTTP {status_code}")

    if len(body) > MAX_LITERATURE_BYTES:
        raise RuntimeError(f"Literature response exceeds bounded {MAX_LITERATURE_BYTES} byte limit")
    payload = parse_strict_json(body)
    items = _parse_literature_results(effective_provider, payload, limit)

    out: dict[str, Any] = {
        "provider": effective_provider,
        "query": scrubbed_query,
        "edge_use_policy": "claim_only",
        "results": items,
        "clinical_release_allowed": False,
    }
    if fallback_from is not None:
        out["fallback_from"] = fallback_from
    return out
