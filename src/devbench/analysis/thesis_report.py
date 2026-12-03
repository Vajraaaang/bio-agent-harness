"""Reading views derived from sealed figure pairs and audited publication metadata."""

import json
from urllib.parse import quote

from jsonschema import Draft202012Validator

from devbench.mcp.schemas import REPORT_SECTIONS

from .checkpoints import digest

CITATION_NOTE = "Citation custody is recorded. Semantic entailment remains unverified."


def bind_report_sections(parameters, figures, dag):
    """Resolve explicitly grouped figures against both the manifest and run receipts."""
    requested = parameters.get("report_sections", [])
    if not Draft202012Validator(REPORT_SECTIONS).is_valid(requested):
        raise ValueError("Invalid report section or figure reference")
    if not requested:
        return []
    receipts = {
        (receipt["run_id"], pair["artifact"]["sha256"], pair["sidecar"]["sha256"])
        for receipt in dag.get("receipts", [])
        if receipt.get("status") == "completed"
        for pair in receipt.get("figure_artifacts", [])
    }
    pairs = {}
    for figure in figures:
        key = (figure.get("run_id"), figure["image_sha256"], figure["data_sha256"])
        if key in receipts:
            pairs[key] = figure if key not in pairs else None
    sections = []
    for section in requested:
        title = " ".join(section["title"].split())
        if not title:
            raise ValueError("A report section requires a title")
        bound = []
        for ref in section["figure_refs"]:
            figure = pairs.get((ref["run_id"], ref["image_sha256"], ref["data_sha256"]))
            if figure is None:
                raise ValueError(
                    "Report figure does not match a unique verified run pair"
                )
            bound.append(
                {
                    key: figure[key]
                    for key in (
                        "run_id",
                        "image",
                        "numeric_sidecar",
                        "image_sha256",
                        "data_sha256",
                    )
                }
            )
        sections.append({"title": title, "figures": bound})
    return sections


def _snapshot_members(snapshot, lookup):
    from devbench.mcp.literature import _SNAPSHOT
    from devbench.platform.plugin_jobs import digest as snapshot_digest

    from .thesis_literature import LiteratureQueryReceipt

    if not isinstance(snapshot, dict):
        return {}
    try:
        receipt = LiteratureQueryReceipt.model_validate(snapshot.get("query_receipt"))
    except (TypeError, ValueError):
        return {}
    if snapshot.get("snapshot_sha256") != receipt.snapshot_id:
        return {}
    source = snapshot.get("source_snapshot")
    if source is None and lookup is not None:
        source = lookup(receipt.snapshot_id)
    responses = snapshot.get("responses")
    if not (
        isinstance(source, dict)
        and source.get("format") == _SNAPSHOT
        and snapshot_digest(source) == receipt.snapshot_id
        and source.get("query_sha256") == receipt.query_sha256
        and responses
        and source.get("responses") == responses
        and digest(responses) == receipt.content_identity_sha256
        and isinstance(source.get("records"), list)
    ):
        return {}
    return {
        (row.get("doi"), row.get("pmid")): row
        for row in source["records"]
        if isinstance(row, dict)
    }


def _broker_publications(audit, lookup):
    from devbench.mcp.literature import _BEGIN, _END

    snapshots = audit.get("snapshots")
    if not isinstance(snapshots, list):
        return
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            continue
        members = _snapshot_members(snapshot, lookup)
        publications = snapshot.get("publications")
        if not isinstance(publications, list):
            continue
        for publication in publications:
            if not isinstance(publication, dict):
                continue
            member = members.get((publication.get("doi"), publication.get("pmid")))
            wrapped = publication.get("untrusted_literature_data")
            if not (
                member and isinstance(wrapped, list)
                and len(wrapped) == 3
                and wrapped == member.get("untrusted_literature_data")
                and wrapped[0] == _BEGIN
                and wrapped[2] == _END
                and isinstance(wrapped[1], dict)
            ):
                continue
            # Notice coverage and bibliographic custody are separate observations.
            yield (
                publication,
                wrapped[1],
                member.get("retraction_status") != "retracted"
                and publication.get("status") in {
                    "current",
                    "correction_reviewed",
                    "unknown",
                },
            )


def _adaptive_publications(audit):
    from .thesis_literature import LiteratureComparisonPlan

    comparison = audit.get("adaptive_comparison")
    if (
        not isinstance(comparison, dict)
        or comparison.get("status") != "supported_in_retrieved_corpus"
    ):
        return
    try:
        plan = LiteratureComparisonPlan.model_validate_json(
            json.dumps(comparison.get("plan"))
        )
    except (TypeError, ValueError):
        return
    if plan.sha256() != comparison.get("plan_sha256"):
        return
    corpus = {
        ref.operation_id: ref.receipt.model_dump(mode="json") for ref in plan.corpus
    }
    sources = comparison.get("sources")
    if not isinstance(sources, list):
        return
    for source in sources:
        if not isinstance(source, dict):
            continue
        publication = source.get("publication")
        receipt = source.get("query_receipt")
        if (
            isinstance(publication, dict)
            and isinstance(publication.get("identifiers"), dict)
            and receipt
            and receipt == corpus.get(source.get("operation_id"))
        ):
            yield (
                publication["identifiers"],
                publication,
                publication.get("retraction") != "retracted",
            )


def audited_references(audit, lookup=None):
    from itertools import chain

    from devbench.mcp.literature import _PMID, _doi, _text, publication_year

    if not isinstance(audit, dict):
        return []
    references, withheld = [], set()
    for ids, meta, eligible in chain(
        _broker_publications(audit, lookup), _adaptive_publications(audit)
    ):
        doi, pmid = _doi(ids.get("doi")), ids.get("pmid")
        if doi and (
            not doi.isascii() or any(p in {"", ".", ".."} for p in doi.split("/"))
        ):
            doi = None
        if not isinstance(pmid, str) or not _PMID.fullmatch(pmid):
            pmid = None
        if not (doi or pmid):
            continue
        if not eligible:
            withheld.update(value for value in (doi, pmid) if value)
            continue
        references.append(
            {
                "title": _text(meta.get("title")),
                "year": publication_year(meta),
                "doi": doi,
                "pmid": pmid,
                "url": "https://doi.org/" + quote(doi, safe="/")
                if doi
                else f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            }
        )
    return _distinct_references(references, withheld)


def _distinct_references(references, withheld):
    # A record resolving both IDs precedes single-ID duplicates from another query.
    references.sort(
        key=lambda r: (not (r["doi"] and r["pmid"]), not r["title"], not r["year"])
    )
    result, seen = [], {}
    for ref in references:
        ids = {value for value in (ref["doi"], ref["pmid"]) if value}
        if not ids.isdisjoint(withheld):
            withheld.update(ids)
            continue
        existing = next((seen[value] for value in ids if value in seen), None)
        if existing is None:
            existing = ref
            result.append(existing)
        else:
            for field in ("title", "year"):
                existing[field] = existing[field] or ref[field]
        seen.update(dict.fromkeys(ids, existing))
    return sorted(result, key=lambda r: (r["title"].casefold(), r["url"]))


def reference_lines(references):
    from .episode_synthesis import _text

    if not references:
        return
    yield ""
    yield "## References"
    yield ""
    for ref in references:
        identifiers = ", ".join(
            f"{key.upper()} {_text(ref[key])}" for key in ("doi", "pmid") if ref[key]
        )
        label = _text(ref["title"]) or identifiers
        year = f" ({ref['year']})" if ref["year"] else ""
        detail = f" · {identifiers}" if ref["title"] else ""
        yield f"- [{label}]({ref['url']}){year}{detail}"
    yield ""
    yield CITATION_NOTE
