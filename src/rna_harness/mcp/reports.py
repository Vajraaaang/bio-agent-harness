"""Bind immutable claim evidence to a single optimistic ledger revision."""

import json
import sqlite3
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator

from ..ledger import Ledger, invalidated
from ..models import (
    Artifact,
    Digest,
    Governance,
    Model,
    Mutation,
    Revision,
    Text,
    canonical,
    parse,
    require,
)
from .reads import Body, Tool, artifact_info


class Fact(Tool):
    expected_rev: Revision
    idempotency_key: Text

    @field_validator("expected_rev", mode="before")
    @classmethod
    def revision(cls, value: object) -> object:
        require(type(value) is int, "INVALID_REVISION")
        return value

    def commit(self, ledger: Ledger, change: Governance | Artifact) -> int:
        return ledger.commit(
            Mutation(
                actor="agent",
                expected_rev=self.expected_rev,
                idempotency_key=self.idempotency_key,
                change=change,
            )
        )


class Citation(Model):
    run_id: Text
    artifact: Digest | None = None
    claim: Literal["verified", "confirmatory", "abstention"] = "verified"


def _evidence(ledger: Ledger, db: sqlite3.Connection, citation: Citation) -> Body:
    # Keep scientific imports off the cold handshake path.
    from ..guardrails.results import validate_claim

    row = db.execute("SELECT * FROM runs WHERE run_id=?", (citation.run_id,)).fetchone()
    require(row, "UNKNOWN_RUN")
    digest = citation.artifact or row["output_digest"]
    validate_claim(dict(row), run_id=citation.run_id, artifact=digest, claim=citation.claim)
    since = row["created_at_seq"]
    result = {
        key: row[key]
        for key in (
            "run_id",
            "lane",
            "method",
            "evidence_tier",
            "status",
            "metadata_rev",
            "branch",
            "spec_digest",
            "output_digest",
            "isolation",
            "freeze_id",
            "created_at_seq",
            "completed_at_seq",
            "failure_reason",
        )
    }
    result["claim"] = citation.claim
    result["provenance"] = json.loads(row["env_provenance_json"])
    result["usage"] = json.loads(row["usage_json"])
    if row["freeze_id"]:
        freeze = db.execute(
            """SELECT created_at_seq,spec_json FROM governance_records
              WHERE kind='freeze' AND status='active' AND branch=? AND record_id=? AND created_at_seq<?""",
            (row["branch"], row["freeze_id"], since),
        ).fetchone()
        require(freeze, "INVALID_FREEZE")
        since = freeze["created_at_seq"]
        result["freeze"] = json.loads(freeze["spec_json"])
        require(result["freeze"].get("spec_digest") == row["spec_digest"], "INVALID_FREEZE")
    require(not invalidated(db, citation.run_id, since, governed=True), "INVALID_UPSTREAM")
    if digest:
        info = dict(artifact_info(db, digest))
        ledger.objects.verify(digest, info["byte_size"])
        info["metadata"] = json.loads(info.pop("metadata_json"))
        result["artifact"] = info
    return result


class SubmitReport(Fact):
    """Register report text and checked citations. The report ID is its immutable CAS digest."""

    text: Text
    citations: Annotated[list[Citation], Field(min_length=1)]

    def execute(self, ledger: Ledger) -> Body:
        request = sha256(canonical(self.model_dump()).encode()).hexdigest()
        with ledger.read() as db:
            prior = db.execute(
                """SELECT seq,kind,payload_json FROM events WHERE idempotency_key=?""",
                (self.idempotency_key,),
            ).fetchone()
            if prior:
                stored = json.loads(prior["payload_json"])
                require(
                    prior["kind"] == "Artifact"
                    and stored["kind"] == "report"
                    and stored["metadata"].get("request_digest") == request,
                    "KEY_CONFLICT",
                )
                return {"seq": prior["seq"], "report_id": stored["digest"]}
            study = dict(
                db.execute(
                    "SELECT study_id,objective,head_seq,head_hash,metadata_rev FROM study_meta"
                ).fetchone()
            )
            require(study["head_seq"] == self.expected_rev, "STALE_REVISION")
            appendix = {
                **study,
                "clinical_release_allowed": False,
                "citations": [_evidence(ledger, db, c) for c in self.citations],
                "adverse_runs": [
                    dict(r)
                    for r in db.execute("""SELECT run_id,lane,status,failure_reason,
                    withdrawn_at_seq FROM runs WHERE status IN ('withdrawn','failed','needs_reconciliation')
                    ORDER BY created_at_seq,run_id""")
                ],
                "unresolved_escalations": [
                    dict(r)
                    for r in db.execute("""SELECT record_id,branch,requested_at_rev,
                    spec_json FROM governance_records WHERE kind='escalation' AND status='pending'
                    ORDER BY created_at_seq,record_id""")
                ],
            }
        raw = canonical(
            {"text": self.text, "clinical_release_allowed": False, "appendix": appendix}
        ).encode()
        digest = sha256(raw).hexdigest()
        ledger.objects.install(BytesIO(raw), digest, len(raw))
        # commit compares the snapshot revision under BEGIN IMMEDIATE. No
        # worker or correction can slip between validation and registration.
        seq = self.commit(
            ledger,
            Artifact(
                digest=digest,
                byte_size=len(raw),
                kind="report",
                media_type="application/json",
                metadata={"request_digest": request},
            ),
        )
        return {"seq": seq, "report_id": digest}


def export_report(ledger: Ledger, digest: str, out: Path) -> Body:
    """Preserve the historical appendix, but refuse to export superseded evidence."""
    with ledger.read() as db:
        info = artifact_info(db, digest)
        require(info["kind"] == "report", "INVALID_REPORT")
        event = db.execute(
            """SELECT prev_hash,payload_json FROM events
            WHERE seq=? AND kind='Artifact' AND actor='agent'""",
            (info["created_at_seq"],),
        ).fetchone()
        require(event and json.loads(event["payload_json"])["digest"] == digest, "INVALID_REPORT")
        with ledger.objects.open(digest, info["byte_size"]) as source:
            raw = source.read()
        report = parse(raw)
        appendix = report["appendix"]
        require(
            report["clinical_release_allowed"] is False
            and appendix["clinical_release_allowed"] is False
            and appendix["head_hash"] == event["prev_hash"]
            and appendix["head_seq"] + 1 == info["created_at_seq"]
            and appendix["citations"],
            "INVALID_REPORT",
        )
        for item in appendix["citations"]:
            citation = Citation(
                run_id=item["run_id"], artifact=item["output_digest"], claim=item["claim"]
            )
            require(_evidence(ledger, db, citation) == item, "EVIDENCE_CHANGED")
    with out.open("xb") as dest:
        dest.write(raw)
    return {"report_id": digest, "byte_size": len(raw)}
