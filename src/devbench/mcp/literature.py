"""Operator-enabled literature metadata lookup and content-addressed offline replay."""

from __future__ import annotations

import hashlib
import http.client
import json
import queue
import re
import socket
import ssl
import threading
import unicodedata
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, urlencode

import certifi

from devbench.engine.dispatch_deadline import check_deadline, remaining
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import LITERATURE_PROVIDERS as PROVIDERS
from devbench.platform.plugin_jobs import canonical, digest

from ._sources import PRIVATE, QUOTA, SCOPE, clinical
from .intake import verify_artifact_file

_ENDPOINTS = {
    "europe_pmc": ("www.ebi.ac.uk", "/europepmc/webservices/rest/search"),
    "pubmed_search": ("eutils.ncbi.nlm.nih.gov", "/entrez/eutils/esearch.fcgi"),
    "pubmed_summary": ("eutils.ncbi.nlm.nih.gov", "/entrez/eutils/esummary.fcgi"),
    "crossref": ("api.crossref.org", "/works"),
    "biorxiv": ("api.biorxiv.org", "/details/biorxiv"),
    "medrxiv": ("api.biorxiv.org", "/details/medrxiv"),
}
_SNAPSHOT = "devbench.mcp-literature/3"
_SCOPE = "retrieved_material_at_sealing_revision"
_RESOLVERS = threading.BoundedSemaphore(4)
_SHA = re.compile(r"[0-9a-f]{64}")
_BEGIN = "BEGIN_UNTRUSTED_LITERATURE_DATA"
_END = "END_UNTRUSTED_LITERATURE_DATA"
_MAX_BYTES = 512 * 1024
_PII = re.compile(
    r"(?:@|[/\\]|https?:|file:|\b[0-9a-f]{24,}\b|"
    r"(?<![a-z])(?:private|confidential|secret|ssn)(?![a-z])|"
    r"\b\d{3}[- ]\d{2}[- ]\d{4}\b|\b(?:subject|sample|donor|case|mrn|patient)"
    r"[-_ :#]*[A-Z]*\d+\b)",
    re.I,
)
_DOI = re.compile(r"10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I)
_PMID = re.compile(r"[1-9][0-9]{0,9}")
_SNAPSHOT_TABLE = """CREATE TABLE IF NOT EXISTS mcp_literature_snapshots(
    session_id TEXT NOT NULL,sha256 TEXT NOT NULL,payload TEXT NOT NULL,
    PRIMARY KEY(session_id,sha256))"""


def _outbound_query(value):
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise OperationBlocked(PRIVATE)
    query = " ".join(unicodedata.normalize("NFKC", value).split())
    if not query or len(query) > 500:
        raise ValueError("Invalid literature query")
    # Only the registry separator in a DOI is exempt from the path rule.
    # Scan the suffix too: it may contain a donor ID, hash or filesystem path.
    scrubbed = re.sub(
        r"(?<![a-z0-9])10[.]\d{4,9}/(?=[-._;()a-z0-9])", " ", query, flags=re.I
    )
    if (
        clinical(query)
        or _PII.search(scrubbed)
        or re.search(r"(?<![a-f0-9])[a-f0-9]{24,}(?![a-f0-9])", scrubbed, re.I)
        or re.search(
            r"(?:^|\s)(?:~|[.]{1,2})(?:$|\s)|\b(?:holdout|embargoed)\b", scrubbed, re.I
        )
        or re.search(
            r"\b\d+(?:[,\t ]+\d+){3,}\b|"
            r"(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b",
            scrubbed,
        )
    ):
        raise OperationBlocked(PRIVATE)
    return query


def _workspace_private(db):
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='devbench_private_content'"
        ).fetchone()
        and db.execute("SELECT 1 FROM devbench_private_content LIMIT 1").fetchone()
    ):
        return True
    return bool(
        db.execute("""SELECT 1 FROM scientific_access_sources s,
            json_each(s.payload,'$.tags') t
            WHERE t.value='private' LIMIT 1""").fetchone()
        or db.execute(
            "SELECT 1 FROM investigation_metadata WHERE privacy_floor "
            "NOT IN ('public','synthetic') LIMIT 1"
        ).fetchone()
        or db.execute("SELECT 1 FROM mcp_private_digests LIMIT 1").fetchone()
        or db.execute(
            "SELECT 1 FROM mcp_sessions WHERE classification "
            "NOT IN ('public','synthetic') LIMIT 1"
        ).fetchone()
    )


def _legacy_private(legacy):
    from devbench.platform.plugin_jobs import JobStore

    # Retain the legacy writer fence across the outbound request so a simultaneous
    # older Studio cannot taint the workspace after this visibility decision.
    for row in legacy.execute("SELECT * FROM plugin_plans"):
        check_deadline()
        plan = JobStore._plan(row)
        if JobStore.protected_inputs(legacy, plan):
            return True
    return False


def _evidence(ctx, db, args, protected):
    if args["phase"] != "post_evidence":
        return
    from .receipts import verified_receipt

    binding = args.get("evidence_binding")
    if not binding:
        raise OperationBlocked("awaiting_information")
    sid, rid = args["session_id"], binding["run_id"]
    if protected:
        receipt = verified_receipt(ctx, sid, rid, db, local_offline=True)
    else:
        receipt = verified_receipt(ctx, sid, rid, db)
    actual = digest(receipt)
    if receipt.get("status") in {"failed", "cancelled"}:
        raise OperationBlocked("awaiting_information")
    if actual != binding["receipt_sha256"]:
        raise OperationBlocked("plan_identity_mismatch")


def _addresses(host):
    """Only a fixed provider hostname crosses this bounded DNS-only thread."""
    if not _RESOLVERS.acquire(blocking=False):
        raise OperationBlocked(QUOTA)
    replies = queue.Queue(maxsize=1)

    def lookup():
        try:
            replies.put(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except OSError:
            replies.put(())
        finally:
            _RESOLVERS.release()

    threading.Thread(target=lookup, daemon=True, name="literature-provider-dns").start()
    try:
        result = replies.get(timeout=remaining(1.25))
    except queue.Empty:
        raise OperationBlocked(QUOTA) from None
    check_deadline()
    return result


def _connect_socket(address, *unused):
    host, port = address
    if port != 443 or not any(host == origin for origin, _ in _ENDPOINTS.values()):
        raise OperationBlocked(SCOPE)
    for family, kind, protocol, _, endpoint in _addresses(host):
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining(1.25))
            sock.connect(endpoint)
            sock.settimeout(
                remaining(1.25)
            )  # TLS handshake still binds the original host.
            return sock
        except OSError:
            sock.close()
        except BaseException:
            sock.close()
            raise
    raise OperationBlocked("runtime_prerequisite_missing")


def _response_bytes(response, sock, budget):
    if response.status != 200:
        raise OperationBlocked("runtime_prerequisite_missing")
    expected = getattr(response, "length", None)
    if expected is not None and expected > budget:
        raise OperationBlocked(QUOTA)
    data = bytearray()
    # For Connection: close, read1 can release the underlying socket as soon
    # as it returns the last advertised byte. Never touch that closed descriptor.
    while expected is None or len(data) < expected:
        sock.settimeout(remaining(1.25))
        chunk = response.read1(min(32768, budget - len(data) + 1))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > budget:
            raise OperationBlocked(QUOTA)
    if expected is not None and len(data) != expected:
        raise OperationBlocked("runtime_prerequisite_missing")
    check_deadline()
    return data


@contextmanager
def _response_deadline(sock):
    # A peer can trickle a header line without triggering a per-recv timeout.
    # This watchdog can only interrupt the already established TLS socket.
    def interrupt():
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)

    alarm = threading.Timer(remaining(1.25), interrupt)
    alarm.daemon = True
    alarm.start()
    try:
        yield
    finally:
        alarm.cancel()


def _get_json(route, params=None, *, suffix="", budget=_MAX_BYTES):
    # Origin and path prefix come exclusively from the daemon. HTTPSConnection
    # never follows Location or reads proxy, cookie or netrc credentials.
    host, path = _ENDPOINTS[route]
    if suffix and route not in {"biorxiv", "medrxiv", "crossref"}:
        raise ValueError("Unexpected provider route")
    target = path + suffix + ("?" + urlencode(params) if params else "")
    check_deadline()
    connection = http.client.HTTPSConnection(
        host,
        timeout=remaining(1.25),
        context=ssl.create_default_context(cafile=certifi.where()),
    )
    connection._create_connection = _connect_socket
    try:
        connection.connect()
        sock = connection.sock
        with _response_deadline(sock):
            sock.settimeout(remaining(1.25))
            connection.request("GET", target, headers={"Accept": "application/json"})
            sock.settimeout(remaining(1.25))
            data = _response_bytes(connection.getresponse(), sock, budget)
        return json.loads(data), (bytes(data), datetime.now(UTC).isoformat())
    except (OSError, ValueError, http.client.HTTPException):
        raise OperationBlocked("runtime_prerequisite_missing") from None
    finally:
        connection.close()


def _provider_rows(value, limit):
    if not isinstance(value, list) or any(not isinstance(v, dict) for v in value):
        raise ValueError("Invalid provider metadata rows")
    return value[:limit]


def _europe_pmc(query, limit):
    document, origin = _get_json(
        "europe_pmc",
        {"query": query, "pageSize": limit, "format": "json", "resultType": "lite"},
    )
    return _provider_rows(document["resultList"]["result"], limit), [origin]


def _pubmed(query, limit):
    small = 32 * 1024
    page, search_sha = _get_json(
        "pubmed_search",
        {
            "db": "pubmed",
            "term": query,
            "retmode": "json",
            "retstart": 0,
            "retmax": limit,
        },
        budget=small,
    )
    result = page["esearchresult"]
    ids = result["idlist"]
    if (
        result.get("errorlist")
        or result.get("error")
        or not isinstance(ids, list)
        or len(ids) > limit
        or any(not isinstance(i, str) or not _PMID.fullmatch(i) for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid PubMed search identities")
    if not ids:
        return [], [search_sha]
    document, summary_sha = _get_json(
        "pubmed_summary",
        {"db": "pubmed", "id": ",".join(ids), "retmode": "json"},
        budget=_MAX_BYTES - small,
    )
    summary = document["result"]
    if set(summary.get("uids", ())) != set(ids):
        raise ValueError("PubMed summary identities changed")
    return [_pubmed_record(summary[pmid], pmid) for pmid in ids], [
        search_sha,
        summary_sha,
    ]


def _pubmed_record(raw, pmid):
    if raw.get("uid") != pmid or raw.get("error"):
        raise ValueError("Unexpected PubMed metadata identity")
    doi = next(
        (
            item["value"]
            for item in raw.get("articleids", ())
            if item.get("idtype") == "doi"
        ),
        None,
    )
    return {
        "pmid": pmid,
        "doi": doi,
        "title": raw.get("title"),
        "pubdate": raw.get("pubdate"),
        "pubType": raw.get("pubtype"),
        "commentscorrections": raw.get("commentscorrections", []),
    }


def _doi(value):
    if isinstance(value, str) and len(value) <= 256 and _DOI.fullmatch(value.strip()):
        return value.strip().lower()
    return None


def _notice(kind, target, notice, source):
    # Crossref's updated-by is inbound. An update-to row is on the
    # notice and refers to the original work, including Retraction Watch updates.
    kinds = {
        "retraction": "retracted",
        "withdrawal": "retracted",
        "correction": "correction_unreviewed",
        "erratum": "correction_unreviewed",
        "corrigendum": "correction_unreviewed",
        "partial_retraction": "correction_unreviewed",
        "expression_of_concern": "correction_unreviewed",
        "clarification": "correction_unreviewed",
        "addendum": "correction_unreviewed",
    }
    status = kinds.get(str(kind).casefold().replace("-", "_").replace(" ", "_"))
    if status and _doi(target):
        return {
            "status": status,
            "target": "doi:" + _doi(target),
            "notice_doi": _doi(notice),
            "source": "retraction-watch"
            if str(source).casefold() == "retraction-watch"
            else "crossref",
        }
    return None


def _crossref_record(row, *, exact=False):
    doi = _doi(row["DOI"])
    if not doi:
        raise ValueError("Missing Crossref work identity")
    notices = []
    for field in ("updated-by", "update-to"):
        for item in row.get(field) or []:
            target, notice = (
                (doi, item.get("DOI"))
                if field == "updated-by"
                else (item.get("DOI"), doi)
            )
            fact = _notice(item["type"], target, notice, item.get("source"))
            if fact:
                notices.append(fact)
    relations = {
        "is-retracted-by": ("retraction", True),
        "is-corrected-by": ("correction", True),
        "retracts": ("retraction", False),
        "corrects": ("correction", False),
        "is-retraction-of": ("retraction", False),
        "is-correction-of": ("correction", False),
    }
    for relation, items in (row.get("relation") or {}).items():
        if relation not in relations:
            continue
        kind, inbound = relations[relation]
        for item in items:
            other = item.get("id")
            fact = _notice(
                kind, doi if inbound else other, other if inbound else doi, None
            )
            if fact:
                notices.append(fact)
    titles = row.get("title") or []
    retracted = any(
        n["status"] == "retracted" and n["target"] == "doi:" + doi for n in notices
    )
    published = next(
        (
            row[key]
            for key in ("published", "published-print", "published-online", "issued")
            if isinstance(row.get(key), dict)
        ),
        row.get("published"),
    )
    return {
        "doi": doi,
        "title": titles[0] if titles else "",
        "published": published,
        "notices": notices,
        "retraction_status": "retracted"
        if retracted
        else "not_flagged"
        if exact
        else "unknown",
    }


def _exact_crossref(doi):
    _outbound_query(doi)
    data, capture = _get_json("crossref", suffix="/" + quote(doi, safe="/"))
    if data.get("status") != "ok" or _doi(data["message"]["DOI"]) != doi:
        raise ValueError("Unexpected Crossref work identity")
    return _crossref_record(data["message"], exact=True), capture


def _crossref(query, limit):
    if doi := _doi(query):
        row, capture = _exact_crossref(doi)
        return [{**row, "_crossref_exact": True}], [capture]
    data, origin = _get_json(
        "crossref",
        {
            "query.bibliographic": query,
            "rows": limit,
            "select": "DOI,title,published,issued,relation,updated-by,update-to",
        },
    )
    if data.get("status") != "ok":
        raise ValueError("Invalid Crossref response")
    rows = _provider_rows(data["message"]["items"], limit)
    return [_crossref_record(row) for row in rows], [origin]


def _biorxiv_selector(query):
    # bioRxiv details accepts a DOI or date interval. Never interpret a free-text
    # request as an arbitrary URL, and never substitute another search provider.
    doi = re.fullmatch(r"(10[.]\d{4,9})/([a-z0-9][a-z0-9._()-]{0,180})", query, re.I)
    if doi:
        return "/" + quote(doi[1], safe=".") + "/" + quote(
            doi[2], safe=""
        ) + "/na/json", query.lower()
    dates = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?:[.][.](\d{4}-\d\d-\d\d))?", query)
    if query.casefold() == "recent":
        end = datetime.now(UTC).date()
        begin = end - timedelta(days=1)
    elif dates:
        try:
            begin = date.fromisoformat(dates[1])
            end = date.fromisoformat(dates[2] or dates[1])
        except ValueError:
            raise OperationBlocked("invalid_request") from None
    else:
        raise OperationBlocked("invalid_request")
    if not timedelta(0) <= end - begin <= timedelta(days=7):
        raise OperationBlocked("invalid_request")
    return f"/{begin}/{end}/0/json", None


def _preprints(query, limit, provider):
    selector, doi = _biorxiv_selector(query)
    data, origin = _get_json(provider, suffix=selector)
    records = _provider_rows(data["collection"], limit)
    for record in records:
        if (
            (record.get("server") or "").casefold() != provider
            or doi
            and (record.get("doi") or "").casefold() != doi
        ):
            raise ValueError("Unexpected bioRxiv metadata identity")
    return records, [origin]


def _metadata(provider, query, limit):
    functions = {
        "pubmed": _pubmed,
        "europe_pmc": _europe_pmc,
        "crossref": _crossref,
        "biorxiv": lambda q, n: _preprints(q, n, "biorxiv"),
        "medrxiv": lambda q, n: _preprints(q, n, "medrxiv"),
    }
    if provider not in functions:
        raise OperationBlocked("runtime_prerequisite_missing")
    if type(limit) is not int or not 1 <= limit <= 25:
        raise OperationBlocked("invalid_request")
    try:
        rows, roots = functions[provider](query, limit)
        return [{**row, "provider": provider} for row in rows], roots
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OperationBlocked("runtime_prerequisite_missing") from None


def _text(value):
    if not isinstance(value, str):
        return ""
    cleaned = " ".join(value.split())[:512]
    return cleaned.replace(_BEGIN, "[delimiter]").replace(_END, "[delimiter]")


def publication_year(row):
    """Read only a source publication date, never an acquisition timestamp."""
    if not isinstance(row, dict):
        return None
    keys = ("year", "pubYear", "pubdate", "firstPublicationDate", "publication_date")
    if row.get("provider") in {"biorxiv", "medrxiv"}:
        keys += ("date",)
    for key in keys:
        value = row.get(key)
        if isinstance(value, bool) or value is None:
            continue
        match = re.fullmatch(r"([1-9][0-9]{3})(?:[-/ ].*)?", str(value).strip())
        if match:
            return int(match[1])
    for key in ("published", "published-print", "published-online", "issued"):
        published = row.get(key)
        parts = published.get("date-parts") if isinstance(published, dict) else None
        if (
            isinstance(parts, list)
            and parts
            and isinstance(parts[0], list)
            and parts[0]
        ):
            year = parts[0][0]
            if type(year) is int and 1000 <= year <= 9999:
                return year
    return None


def _status(row):
    if str(row.get("isRetracted", "")).lower() in {"true", "y", "1"}:
        return "retracted"
    if "retracted publication" in str(row.get("pubType", "")).lower():
        return "retracted"
    if row.get("retraction_status") in {"unknown", "not_flagged", "retracted"}:
        return row["retraction_status"]
    if str(row.get("isRetracted", "")).lower() in {"false", "n", "0"}:
        return "not_flagged"
    return "unknown"


def _aliases(row):
    return [key + ":" + row[key] for key in ("doi", "pmid") if row.get(key)]


def _pubmed_notices(row, current, pmid):
    facts = []
    for change in row.get("commentscorrections") or ():
        relation = change.get("reftype")
        affected = str(change.get("pmid") or "")
        if relation not in {
            "RetractionOf",
            "RetractionIn",
            "ErratumFor",
            "ErratumIn",
        } or not _PMID.fullmatch(affected):
            continue
        original, notice_pmid = (
            (current[0], affected)
            if relation.endswith("In")
            else ("pmid:" + affected, pmid or None)
        )
        facts.append(
            {
                "target": original,
                "notice_pmid": notice_pmid,
                "notice_doi": None,
                "source": row.get("provider", "pinned_snapshot"),
                "status": "retracted"
                if relation.startswith("Retraction")
                else "correction_unreviewed",
            }
        )
    return facts


def _record_notices(row, doi, pmid):
    """Project observations without granting review authority to source metadata."""
    current = ["doi:" + doi] if doi else ["pmid:" + pmid]
    facts = _pubmed_notices(row, current, pmid)
    for notice in row.get("notices") or ():
        target = notice.get("target", "")
        if not isinstance(target, str):
            continue
        scheme, _, value = target.partition(":")
        if scheme == "doi" and _doi(value):
            target = "doi:" + value.lower()
        elif scheme != "pmid" or not _PMID.fullmatch(value):
            continue
        if notice.get("status") in {"retracted", "correction_unreviewed"}:
            facts.append(
                {
                    "status": notice["status"],
                    "target": target,
                    "notice_doi": _doi(notice.get("notice_doi")),
                    "source": notice["source"]
                    if notice.get("source") in {"crossref", "retraction-watch"}
                    else "pinned_snapshot",
                }
            )
    if _status(row) == "retracted":
        state = "retracted"
    elif row.get("correction_status") in {
        "corrected",
        "correction",
        "correction_unreviewed",
        "correction_reviewed",
    }:
        state = "correction_unreviewed"
    else:
        state = None
    if state and not any(
        item["status"] == state and item["target"] in current for item in facts
    ):
        facts.append(
            {
                "target": current[0],
                "status": state,
                "notice_doi": None,
                "source": row.get("provider", "pinned_snapshot"),
            }
        )
    return list({digest(n): n for n in facts}.values())


def _normalize(row, now, *, replay):
    if not isinstance(row, dict):
        raise ValueError("Invalid bibliographic record")
    pmid = str(
        row.get("pmid") or (row.get("id") if row.get("source") == "MED" else "") or ""
    )
    doi = str(row.get("doi") or "").strip().lower()
    if not _PMID.fullmatch(pmid):
        pmid = ""
    if not _DOI.fullmatch(doi) or len(doi) > 256:
        doi = ""
    if not (pmid or doi):
        return None
    title = _text(row.get("title", ""))
    year = publication_year(row)
    wrapped = row.get("untrusted_literature_data")
    if (not title or not year) and isinstance(wrapped, list):
        if len(wrapped) == 3 and isinstance(wrapped[1], dict):
            title = title or _text(wrapped[1].get("title", ""))
            year = year or publication_year(wrapped[1])
    timestamp = (row.get("retrieved_at_utc") or now) if replay else now
    stamp = datetime.fromisoformat(timestamp)
    if stamp.tzinfo is None:
        raise ValueError("Literature timestamps require a time zone")
    return {
        "provider": row.get("provider")
        if row.get("provider") in PROVIDERS
        else "pinned_snapshot",
        "pmid": pmid or None,
        "doi": doi or None,
        "retrieved_at_utc": stamp.astimezone(UTC).isoformat(),
        "retrieval_timestamp_origin": (
            "supplied_snapshot"
            if row.get("retrieved_at_utc")
            else "first_local_acquisition"
        )
        if replay
        else "daemon_provider_retrieval",
        "retraction_status": _status(row),
        "notices": _record_notices(row, doi, pmid),
        "untrusted_literature_data": [
            _BEGIN,
            {"title": title, **({"year": year} if year else {})},
            _END,
        ],
    }


def _registered_snapshot(ctx, db, sid, sha, protected):
    record_row = db.execute(
        "SELECT artifact_id FROM mcp_artifacts WHERE session_id=? AND sha256=?",
        (sid, sha),
    ).fetchone()
    if not record_row:
        raise OperationBlocked(SCOPE)
    record = ctx.artifact(sid, record_row[0], sha, db)
    if record["ref"]["format"] != "json" or record["ref"]["kind"] not in {
        "reference",
        "table",
        "metadata",
    }:
        raise OperationBlocked(SCOPE)
    if not protected:
        ctx.check_source(db, sid, sha)
    with verify_artifact_file(ctx, record, allow_private=protected) as stream:
        raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise OperationBlocked(QUOTA)
        document = json.loads(raw)
    return document, raw


def _snapshot_scope(ctx, db, sid, sha, origin, private):
    roots = origin.get("sha256s") if isinstance(origin, dict) else None
    if (
        not isinstance(roots, list)
        or not 1 <= len(roots) <= 32
        or any(not isinstance(root, str) or not _SHA.fullmatch(root) for root in roots)
    ):
        raise OperationBlocked(SCOPE)
    # The context walks the same transitive artifact roots as the scheduler.
    digests = [sha, *roots]
    ctx.check_embargo(digests, db=db)
    if ctx.protected(digests=digests, db=db) and not private:
        raise OperationBlocked(PRIVATE)
    if origin.get("kind") == "registered_input":
        row = db.execute(
            "SELECT artifact_id FROM mcp_artifacts WHERE session_id=? AND sha256=?",
            (sid, roots[0]),
        ).fetchone()
        if not row:
            raise OperationBlocked(SCOPE)
        ctx.artifact(sid, row[0], roots[0], db)
        if not private:
            ctx.check_source(db, sid, roots[0])
    elif (
        origin.get("kind") != "provider_response"
        or origin.get("provider") not in PROVIDERS
    ):
        raise OperationBlocked(SCOPE)


def _cached(ctx, db, args, sha, private, limit):
    sid = args["session_id"]
    row = db.execute(
        "SELECT payload FROM mcp_literature_snapshots WHERE session_id=? AND sha256=?",
        (sid, sha),
    ).fetchone()
    if row is None:
        return None
    doc = json.loads(row[0])
    if digest(doc) != sha:
        raise OperationBlocked("plan_identity_mismatch")
    # Older cache records retain no input lineage. Keep their bytes for custody
    # but require reacquisition from the original registered artifact/provider.
    if doc.get("format") not in {_SNAPSHOT, "devbench.mcp-literature/2"}:
        raise OperationBlocked(SCOPE)
    _snapshot_scope(ctx, db, sid, sha, doc.get("origin"), private)
    if (
        doc["query_sha256"] != digest(args["query"])
        or args["phase"] != doc["phase"]
        or args.get("evidence_binding") != doc["evidence_binding"]
    ):
        raise OperationBlocked("plan_identity_mismatch")
    if private:
        return []
    if doc.get("format") == _SNAPSHOT:
        from devbench.analysis.thesis_literature import verify_broker_query

        _verified_bodies(db, sid, doc)
        verify_broker_query(db, sid, sha, doc, _frozen(db, sid, sha))
    receipt = (
        {"query_receipt": _frozen(db, sid, sha)["reference"]["receipt"]}
        if doc.get("format") == _SNAPSHOT
        else {}
    )
    return [
        {**row, **receipt, "snapshot_sha256": sha}
        for row in _provider_rows(doc["records"], limit)
    ]


def _first_acquisition(db, sha):
    db.execute("""CREATE TABLE IF NOT EXISTS mcp_literature_acquisitions(
        source_sha256 TEXT PRIMARY KEY, acquired_at_utc TEXT NOT NULL)""")
    db.execute(
        "INSERT OR IGNORE INTO mcp_literature_acquisitions VALUES (?,?)",
        (sha, datetime.now(UTC).isoformat()),
    )
    return db.execute(
        "SELECT acquired_at_utc FROM mcp_literature_acquisitions WHERE source_sha256=?",
        (sha,),
    ).fetchone()[0]


def _import(ctx, db, args, sha, private, limit):
    sid = args["session_id"]
    origin = {"kind": "registered_input", "sha256s": [sha]}
    document, body = _registered_snapshot(ctx, db, sid, sha, private)
    if isinstance(document, dict) and str(document.get("format", "")).startswith(
        "devbench.mcp-literature/"
    ):
        # A cache envelope must come from this session's verified cache row.
        raise OperationBlocked(SCOPE)
    _snapshot_scope(ctx, db, sid, sha, origin, private)
    rows = document.get("records") if isinstance(document, dict) else document
    records = []
    for row in _provider_rows(rows, limit):
        if (
            "DOI" in row
            or row.get("doi")
            and any(k in row for k in ("updated-by", "update-to", "relation"))
        ):
            record = _crossref_record({**row, "DOI": row.get("DOI") or row.get("doi")})
            row = {**row, **record}
        records.append({**row, "provider": "pinned_snapshot"})
    now = _first_acquisition(db, sha)
    return records, origin, now, [(body, now)]


def _online(ctx, db, sid, query, limit):
    provider = ctx.config.get("literature_provider")
    if ctx.offline_only or provider not in PROVIDERS:
        raise OperationBlocked("runtime_prerequisite_missing")
    for row in db.execute(
        "SELECT sha256 FROM mcp_artifacts WHERE session_id=?", (sid,)
    ):
        check_deadline()
        ctx.check_source(db, sid, row[0])
    check_deadline()
    return _metadata(provider, _query_scope(ctx, db, query), limit)


def _query_scope(ctx, db, query):
    safe = _outbound_query(query)
    identities = {
        digest(query),
        hashlib.sha256(query.encode()).hexdigest(),
        digest(safe),
        hashlib.sha256(safe.encode()).hexdigest(),
    }
    ctx.check_embargo(identities, db=db)
    if ctx.broker.has_private_content(db, identities):
        raise OperationBlocked(PRIVATE)
    return safe


def query_literature(ctx, args, db):
    """Return metadata-shaped, delimited records; persist exact local replay bytes."""
    sid = args["session_id"]
    sha = args.get("offline_snapshot_sha256")
    with ctx.jobs._write() as legacy:
        private = (
            ctx.protected(sid, db=db)
            or _workspace_private(db)
            or _legacy_private(legacy)
        )
        return _pinned_query(ctx, db, args, sid, sha, private)


def _store_bodies(db, sid, captures):
    db.execute("""CREATE TABLE IF NOT EXISTS mcp_literature_bodies (
        session_id TEXT NOT NULL, sha256 TEXT NOT NULL, body BLOB NOT NULL,
        PRIMARY KEY(session_id,sha256), CHECK(length(body)<=524288))""")
    for action in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS mcp_literature_bodies_no_{action}
            BEFORE {action} ON mcp_literature_bodies BEGIN
            SELECT RAISE(ABORT,'retained literature response is immutable'); END""")
    responses = []
    for body, stamp in captures:
        sha = hashlib.sha256(body).hexdigest()
        db.execute(
            "INSERT OR IGNORE INTO mcp_literature_bodies VALUES (?,?,?)",
            (sid, sha, body),
        )
        responses.append(
            {"content_sha256": sha, "size_bytes": len(body), "retrieved_at": stamp}
        )
    return responses


def _verified_bodies(db, sid, snapshot):
    from devbench.analysis.thesis_literature import _retrievals

    responses = _retrievals(snapshot)
    if [r["content_sha256"] for r in responses] != snapshot["origin"]["sha256s"]:
        raise OperationBlocked("plan_identity_mismatch")
    for row in responses:
        check_deadline()
        body = db.execute(
            "SELECT body FROM mcp_literature_bodies WHERE session_id=? "
            "AND sha256=? AND length(body)=?",
            (sid, row["content_sha256"], row["size_bytes"]),
        ).fetchone()
        if body is None or hashlib.sha256(body[0]).hexdigest() != row["content_sha256"]:
            raise OperationBlocked("plan_identity_mismatch")
    return responses


def _frozen(db, sid, corpus):
    from devbench.engine.scientific_authority import _row

    row = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id=?",
        (sid, "broker-literature-receipt-" + corpus),
    ).fetchone()
    if row is None:
        raise OperationBlocked("literature_query_receipt_unverified")
    return _row(row)["record"]["state"]


def _basis_id(phase, corpus):
    return (
        "basis:literature:" if phase == "post_evidence" else "basis:literature_framing:"
    ) + corpus


def _index_literature(ctx, db, sid, snapshot, corpus, frozen):
    from devbench.engine.epistemic_graph import add_edge
    from devbench.platform.adaptive_workflow import AdaptiveWorkflow

    basis = _basis_id(snapshot["phase"], corpus)
    AdaptiveWorkflow(ctx.authority.ledger, sid).record_basis(
        basis, "review_basis", frozen["plan_sha256"] or corpus, connection=db
    )
    ctx.authority._append_execution_record(
        db,
        sid,
        {
            "kind": "execution_event",
            "record_id": "broker-literature-receipt-" + corpus,
            "event": "literature_query_frozen",
            "state": frozen,
            "state_sha256": digest(frozen),
        },
    )
    artifact = "literature-" + corpus
    add_edge(db, sid, "basis", basis, "artifact", artifact, "claim")
    if (binding := snapshot["evidence_binding"]) and db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='mcp_frozen_plans'"
    ).fetchone():
        aim = db.execute(
            """SELECT json_extract(p.plan_json,'$.aim_id')
            FROM scientific_daemon_runs r JOIN mcp_frozen_plans p USING(plan_id)
            WHERE r.session_id=p.session_id AND r.session_id=? AND r.run_id=?""",
            (sid, binding["run_id"]),
        ).fetchone()
        if aim and aim[0]:
            add_edge(db, sid, "artifact", artifact, "aim", aim[0], "claim")
    for row in snapshot["records"]:
        for alias in _aliases(row):
            add_edge(
                db, sid, "basis", "literature:" + alias, "artifact", artifact, "claim"
            )
    # A notice can arrive independently, before or after a DOI/PMID alias link.
    # Resolve all affected corpus bases; a numerical fit is never a seed.
    _invalidate_literature(ctx, db, sid)


def _invalidate_literature(ctx, db, sid):
    from devbench.engine.epistemic_graph import propagate_invalidation

    for snap in literature_audit(db, sid)["snapshots"]:
        notices = [n for pub in snap["publications"] for n in pub["notices"]]
        for blocker in snap["blockers"]:
            proof = {"basis": snap["basis_id"], "notices": notices, "reason": blocker}
            marker = "broker-literature-invalidation-" + digest(proof)
            if db.execute(
                "SELECT 1 FROM scientific_records WHERE lineage_id=? AND record_id=?",
                (sid, marker),
            ).fetchone():
                continue
            ctx.authority._append_execution_record(
                db,
                sid,
                {
                    "kind": "execution_event",
                    "event": "literature_notice_observed",
                    "record_id": marker,
                    "state": proof,
                    "state_sha256": digest(proof),
                },
            )
            propagate_invalidation(
                db, sid, [("basis", snap["basis_id"], "claim")], blocker
            )


def _merge_records(rows):
    # A second row for one article may supply a missing alias or a new notice.
    merged = []
    rank = {"unknown": 0, "not_flagged": 1, "retracted": 2}
    for row in rows:
        matches = [old for old in merged if set(_aliases(old)) & set(_aliases(row))]
        for old in matches:
            for key in ("doi", "pmid"):
                if old[key] and row[key] and old[key] != row[key]:
                    raise OperationBlocked("plan_identity_mismatch")
                row[key] = row[key] or old[key]
            row["notices"] = list(
                {digest(n): n for n in old["notices"] + row["notices"]}.values()
            )
            row["retraction_status"] = max(
                (old["retraction_status"], row["retraction_status"]),
                key=rank.__getitem__,
            )
            begin, meta, end = row["untrusted_literature_data"]
            prior = old["untrusted_literature_data"][1]
            row["untrusted_literature_data"] = [
                begin,
                {**prior, **{k: v for k, v in meta.items() if v}},
                end,
            ]
            merged.remove(old)
        merged.append(row)
    return merged


def _crosscheck_dois(ctx, db, raw, captures):
    checks = {}
    for row in raw:
        doi = _doi(row.get("doi"))
        if not doi or (
            row.get("provider") == "crossref" and row.get("_crossref_exact")
        ):
            continue
        if doi not in checks:
            _query_scope(ctx, db, doi)
            try:
                checks[doi], body = _exact_crossref(doi)
            except (ValueError, KeyError, TypeError, AttributeError):
                raise OperationBlocked("runtime_prerequisite_missing") from None
            captures.append(body)
        audited = checks[doi]
        if not publication_year(row) and audited.get("published"):
            row["published"] = audited["published"]
        if _status(row) != "retracted":
            row["retraction_status"] = audited["retraction_status"]
        row["notices"] = [*row.get("notices", []), *audited["notices"]]


def _pinned_query(ctx, db, args, sid, sha, private):
    if private and not (sha and ctx.offline_only):
        raise OperationBlocked(PRIVATE)
    _evidence(ctx, db, args, private)
    db.execute(_SNAPSHOT_TABLE)
    limit = args.get("max_results", 10)
    if sha:
        cached = _cached(ctx, db, args, sha, private, limit)
        if cached is not None:
            return cached
        raw, origin, now, captures = _import(ctx, db, args, sha, private, limit)
    else:
        raw, captures = _online(ctx, db, sid, args["query"], limit)
        origin = {
            "kind": "provider_response",
            "provider": ctx.config["literature_provider"],
        }
        if args["phase"] == "post_evidence":
            _crosscheck_dois(ctx, db, raw, captures)
        now = datetime.now(UTC).isoformat()
    if private:
        return []
    records = _merge_records(
        [
            result
            for row in raw[:limit]
            if (result := _normalize(row, now, replay=bool(sha))) is not None
        ]
    )
    responses = _store_bodies(db, sid, captures)
    origin["sha256s"] = [r["content_sha256"] for r in responses]
    snapshot = {
        "format": _SNAPSHOT,
        "origin": origin,
        "phase": args["phase"],
        "query_sha256": digest(args["query"]),
        "max_results": limit,
        "evidence_binding": args.get("evidence_binding"),
        "responses": responses,
        "records": records,
    }
    corpus = digest(snapshot)
    _snapshot_scope(ctx, db, sid, corpus, origin, private)
    cursor = db.execute(
        "INSERT OR IGNORE INTO mcp_literature_snapshots VALUES (?,?,?)",
        (sid, corpus, canonical(snapshot).decode()),
    )
    if cursor.rowcount:
        from devbench.analysis.thesis_literature import freeze_broker_query

        frozen = freeze_broker_query(ctx.authority, db, sid, corpus, snapshot)
        _index_literature(ctx, db, sid, snapshot, corpus, frozen)
    return _cached(ctx, db, args, corpus, private, limit)


def _retained_corpora(db, sid, statuses_only):
    from devbench.analysis.evidence_access import EvidenceBroker
    from devbench.analysis.thesis_literature import verify_broker_query

    from .context import check_embargo, guarded_digest

    for sha, payload in db.execute(
        "SELECT sha256,payload FROM mcp_literature_snapshots "
        "WHERE session_id=? ORDER BY sha256",
        (sid,),
    ):
        check_deadline()
        doc = json.loads(payload)
        if digest(doc) != sha:
            raise OperationBlocked("plan_identity_mismatch")
        if doc.get("format") != _SNAPSHOT:
            # Old caches have no response body. Retain evidence of any
            # adverse notice but never certify a legacy receipt as comparable.
            yield sha, doc, None
            continue
        roots = [sha, *doc["origin"]["sha256s"]]
        check_embargo(db, roots)
        if not statuses_only and (
            guarded_digest(db, sid, roots)
            or EvidenceBroker.has_private_content(db, roots)
        ):
            raise OperationBlocked(PRIVATE)
        _verified_bodies(db, sid, doc)
        frozen = _frozen(db, sid, sha)
        verify_broker_query(db, sid, sha, doc, frozen)
        yield sha, doc, frozen


def _identity_index(corpora):
    """Group observed publication IDs across providers, including later alias links."""
    groups = {}
    notices = {}
    for _, document, _ in corpora:
        for row in document["records"]:
            aliases = _aliases(row)
            if not aliases:
                continue
            union = set(aliases)
            for alias in aliases:
                union.update(groups.get(alias, ()))
            if len(union) != len({a.partition(":")[0] for a in union}):
                raise OperationBlocked("plan_identity_mismatch")
            for alias in union:
                groups[alias] = union
            observations = row.get("notices") or _record_notices(
                row, row.get("doi"), row.get("pmid")
            )
            for notice in observations:
                notices.setdefault(notice["target"], {})[digest(notice)] = notice
    return groups, notices


def _correction_review(db, sid, run, corpus, notices):
    """A registered bundle or provider cannot declare its own correction reviewed."""
    hold = "literature-correction-" + digest(
        [corpus, sorted(digest(n) for n in notices)]
    )
    if not run:
        return hold, False
    record = db.execute(
        """SELECT h.body,r.plan_id,r.plan_sha256 FROM mcp_holds h
        JOIN scientific_daemon_runs r ON r.session_id=h.session_id
        WHERE h.session_id=? AND h.hold_id=? AND h.status='waived' AND r.run_id=?""",
        (sid, hold, run),
    ).fetchone()
    if record:
        subject = json.loads(record[0])
        if (
            subject.get("kind"),
            subject.get("plan_id"),
            subject.get("plan_sha256"),
        ) == ("waiver", record[1], record[2]):
            approvals = db.execute(
                """SELECT rationale FROM scientific_plan_approvals WHERE session_id=?
                AND plan_id=? AND plan_sha256=?
                AND surface IN ('cli','studio','codex_native')""",
                (sid, record[1], record[2]),
            )
            for (rationale,) in approvals:
                if (
                    rationale
                    and hold in rationale
                    and digest(rationale) == subject.get("rationale_sha256")
                ):
                    return hold, True
    return hold, False


def _publications(db, sid, corpus, doc, frozen, groups, notices):
    from devbench.analysis.thesis_literature import broker_publication_view

    binding = doc.get("evidence_binding") or {}
    publications, blockers, statuses = [], set(), []
    for row in doc["records"]:
        aliases = _aliases(row)
        if not aliases:
            if not frozen and row.get("retraction_status") == "retracted":
                statuses.append("retracted")
                blockers.add("literature_corpus_source_retracted")
            continue
        aliases = sorted(groups[aliases[0]])
        facts = {
            key: fact
            for alias in aliases
            for key, fact in notices.get(alias, {}).items()
        }
        hold, reviewed = (None, False)
        corrections = [
            n for n in facts.values() if n["status"] == "correction_unreviewed"
        ]
        if corrections:
            hold, reviewed = _correction_review(
                db, sid, binding.get("run_id"), corpus, corrections
            )
        status, reason = broker_publication_view(
            row, aliases, list(facts.values()), reviewed
        )
        if not frozen and not reason:
            status = "unknown"
        statuses.append(status)
        if reason:
            blockers.add(reason)
        publications.append(
            {
                "doi": row.get("doi"),
                "pmid": row.get("pmid"),
                "status": status,
                "notices": [facts[k] for k in sorted(facts)],
                "correction_review_hold_id": hold,
                "untrusted_literature_data": row.get("untrusted_literature_data"),
            }
        )
    return publications, blockers, statuses


def literature_audit(db, sid, *, run_id=None, statuses_only=False, package=False):
    """Verify frozen comparisons against all subsequently observed notices."""

    audit = {
        "snapshots": [],
        "blockers": [],
        "statuses": [],
        "scope": _SCOPE,
        "semantic_entailment_verified": False,
    }
    anchored = db.execute(
        "SELECT 1 FROM scientific_records WHERE lineage_id=? "
        "AND record_id LIKE 'broker-literature-receipt-%' LIMIT 1",
        (sid,),
    ).fetchone()
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='mcp_literature_snapshots'"
    ).fetchone():
        if anchored:
            raise OperationBlocked("plan_identity_mismatch")
        return audit
    if (
        not db.execute(
            "SELECT 1 FROM mcp_literature_snapshots WHERE session_id=? LIMIT 1", (sid,)
        ).fetchone()
        and not anchored
    ):
        return audit
    if not statuses_only and _workspace_private(db):
        raise OperationBlocked(PRIVATE)
    missing = db.execute(
        """SELECT 1 FROM scientific_records r
        LEFT JOIN mcp_literature_snapshots s ON s.session_id=r.lineage_id
        AND 'broker-literature-receipt-'||s.sha256=r.record_id
        WHERE r.lineage_id=? AND r.record_id LIKE 'broker-literature-receipt-%'
        AND s.sha256 IS NULL LIMIT 1""",
        (sid,),
    ).fetchone()
    if missing:
        raise OperationBlocked("plan_identity_mismatch")
    corpora = list(_retained_corpora(db, sid, statuses_only))
    groups, notices = _identity_index(corpora)
    for corpus, doc, frozen in corpora:
        binding = doc.get("evidence_binding") or {}
        if run_id and binding.get("run_id") != run_id:
            continue
        post = doc.get("phase") == "post_evidence" or bool(binding)
        publications, blockers, statuses = _publications(
            db, sid, corpus, doc, frozen, groups, notices
        )
        if post:
            audit["statuses"].extend(statuses or ["unknown"])
            audit["blockers"].extend(blockers)
        if frozen is not None and not statuses_only:
            audit["snapshots"].append(
                {
                    "snapshot_sha256": corpus,
                    **({"source_snapshot": doc} if package else {}),
                    "phase": doc["phase"],
                    "basis_id": _basis_id(doc["phase"], corpus),
                    "evidence_binding": doc["evidence_binding"],
                    "comparison_plan": frozen["plan"],
                    "plan_sha256": frozen["plan_sha256"],
                    "query_receipt": frozen["reference"]["receipt"],
                    "responses": doc["responses"],
                    "publications": publications,
                    "blockers": sorted(blockers),
                    "scope": _SCOPE,
                    "semantic_entailment_verified": False,
                }
            )
    audit["blockers"] = sorted(set(audit["blockers"]))
    return audit
