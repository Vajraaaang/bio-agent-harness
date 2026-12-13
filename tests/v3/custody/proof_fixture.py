"""Synthetic external guard owner. The storage layer has no default success path."""

import json
from dataclasses import asdict
from hashlib import sha256

from devharness.custody.v3.proofs import AnchorEvaluation, Evaluation

from ..contracts.codec import canonical, digest, envelope
from ..contracts.make_vectors import uid
from ..contracts.schema import ROOT

TRANSITIONS = json.loads((ROOT / "contracts/v3/transitions.json").read_bytes())


def alter(statement: dict[str, object], machine: str, guard: str, fault: str) -> None:
    if guard == "anchor" and fault in ("receipt", "publication", "scope", "revision"):
        statement[fault] = "substitution"
    if machine == "Publication" and guard == "verified":
        if fault in ("scope", "entity", "action", "guard"):
            statement[fault] = uid(808)
        if fault == "decision":
            statement["decision"] = False
        if fault == "revision":
            statement["revision"] = 2
        if fault == "transaction":
            statement["commit"] = "0" * 64


def supply(request: Evaluation, fault: str = "", *, source: str | None = None) -> bytes | None:
    if fault == "missing":
        return None
    groups = []
    actions = [
        ("Task", "succeed", request.task),
        ("Publication", "commit", request.publication),
    ]
    if isinstance(request, AnchorEvaluation):
        actions = [("Publication", "anchor_prefix", request.publication)]
    for machine, action, entity in actions:
        edges = TRANSITIONS["machines"][machine]["edges"]
        edge = next(e for e in edges if e["action"] == action)
        rows: list[object] = []
        links = []
        for guard in edge["require"]:
            statement = dict(
                **asdict(request),
                action=action,
                entity=entity,
                guard=guard,
                decision=True,
                verified_by=uid(99),
                source="98a2b95aabc2734bb1c9ddfc512f84c48b63cb8b338befd72c3db38fbe633720",
            )
            if source and guard in ("verified", "anchor") and machine == "Publication":
                statement["source"] = source
            alter(statement, machine, guard, fault)
            raw = canonical(statement)
            artifact = envelope(
                "ObjectReference",
                dict(
                    content_sha256=sha256(raw).hexdigest(),
                    byte_length=len(raw),
                    media_type="application/json",
                    tree_manifest=None,
                    format_schema="28f87b5077bb95eb1e605d382156fd9dfdb1829ff4167fac5686cea9d33d7dfb",
                ),
            )
            evidence = envelope(
                "Evidence",
                dict(
                    source=statement["source"],
                    verified_by=uid(99),
                    fact="observed",
                    artifact=digest("ObjectReference", artifact),
                ),
            )
            links.append(dict(guard=guard, proof=digest("Evidence", evidence)))
            rows.append(dict(evidence=evidence, artifact=artifact, statement=statement))
        if machine == "Publication":
            if fault == "duplicate":
                links[1]["proof"] = links[0]["proof"]
            if fault == "reordered":
                links.reverse()
            if fault == "swapped":
                if len(rows) == 1:
                    links[0]["proof"] = "0" * 64
                else:
                    rows[0], rows[1] = rows[1], rows[0]
            if fault == "absent":
                rows.pop()
            if fault == "boolean":
                rows[0] = True
        transition = envelope(
            machine + "Transition",
            dict(
                entity_id=entity,
                revision=request.revision,
                before=edge["from"][0],
                after=edge["to"],
                action=action,
                evidence=links,
            ),
        )
        groups.append(dict(transition=transition, proofs=rows))
    return canonical(groups)
