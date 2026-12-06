"""Allowlisted HTTPS-only public literature broker (disabled in private_offline mode)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

import httpx

from devharness.custody.canonical import parse_strict_json
from devharness.custody.policy import WorkspaceMode
from devharness.interfaces.mcp_diagnostics import scrub_sensitive_text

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


def _default_http_get(url: str, timeout: float) -> tuple[int, bytes]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in ALLOWED_LITERATURE_HOSTS:
        raise PermissionError(f"Blocked non-allowlisted literature URL: {parsed.netloc}")
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        resp = client.get(url, headers={"Accept": "application/json"})
        if len(resp.content) > MAX_LITERATURE_BYTES:
            raise RuntimeError(
                f"Literature response exceeds bounded {MAX_LITERATURE_BYTES} byte limit"
            )
        return int(resp.status_code), resp.content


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
    if not query or not query.strip():
        raise ValueError("Literature query must be non-empty")
    scrubbed_raw = scrub_sensitive_text(
        query, workspace=workspace, private_identifiers=private_identifiers
    )
    if scrubbed_raw == "diagnostic_recorded" and query.strip() != "diagnostic_recorded":
        raise ValueError("Literature query must be non-empty after PII scrubbing")
    scrubbed_query = (
        scrubbed_raw.replace("[REDACTED_PII]", "")
        .replace("[REDACTED_UNIT]", "")
        .replace("[REDACTED_PATH]", "")
        .replace("[REDACTED_SECRET]", "")
        .replace("<WORKSPACE>", "")
        .strip()
    )
    if not scrubbed_query:
        raise ValueError("Literature query must be non-empty after PII scrubbing")

    limit = max(1, min(int(max_results), 10))
    encoded = quote_plus(scrubbed_query)
    if provider == "europepmc":
        url = (
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
            f"?query={encoded}&format=json&resultType=lite&pageSize={limit}"
        )
    elif provider == "openalex":
        url = (
            f"https://api.openalex.org/works?search={encoded}"
            f"&select=id,title,doi,publication_year&per-page={limit}"
        )
    else:
        raise ValueError(f"Unsupported literature provider: {provider!r}")

    parsed_url = urlparse(url)
    if parsed_url.scheme != "https" or parsed_url.netloc.lower() not in ALLOWED_LITERATURE_HOSTS:
        raise PermissionError(f"Blocked non-allowlisted host: {parsed_url.netloc}")

    getter = http_get or _default_http_get
    status_code, body = getter(url, 10.0)
    if status_code != 200:
        raise RuntimeError(f"Literature provider returned HTTP {status_code}")

    if len(body) > MAX_LITERATURE_BYTES:
        raise RuntimeError(f"Literature response exceeds bounded {MAX_LITERATURE_BYTES} byte limit")
    payload = parse_strict_json(body)
    items: list[dict[str, str]] = []
    if provider == "europepmc" and isinstance(payload, dict):
        raw_list = payload.get("resultList", {}).get("result", [])
        for r in raw_list[:limit]:
            items.append(
                {
                    "title": str(r.get("title", ""))[:240],
                    "pmid": str(r.get("pmid", "")),
                    "doi": str(r.get("doi", "")),
                    "year": str(r.get("pubYear", "")),
                }
            )
    elif provider == "openalex" and isinstance(payload, dict):
        for r in payload.get("results", [])[:limit]:
            items.append(
                {
                    "title": str(r.get("title", ""))[:240],
                    "doi": str(r.get("doi", "")),
                    "year": str(r.get("publication_year", "")),
                }
            )

    return {
        "provider": provider,
        "query": scrubbed_query,
        "edge_use_policy": "claim_only",
        "results": items,
        "clinical_release_allowed": False,
    }
