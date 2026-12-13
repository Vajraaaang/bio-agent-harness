"""Cross-record dependency revisions and rejected commands."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from ..contracts.pipeline import check_graph
from .fixtures import (
    ACTOR,
    CODEC,
    STEPS,
    TOKEN,
    Double,
    Pipeline,
    binding,
    build,
    ids,
    proposal,
    ready,
)
from .test_lineage import reject
from .test_recovery import evidence


@pytest.mark.parametrize(
    "case",
    ["matching", "revision_two", "cohort", "wrong", "conflict", "nested", "artifact", "other_role"],
)
def test_revision(tmp_path: Path, case: str) -> None:
    class Clash(Pipeline):
        def add(self, kind_name: str, **fields: Any) -> str:
            if case == "revision_two" and kind_name == "Aim":
                fields["revision"] = 2
            if case == "nested" and kind_name == "Artifact" and fields["id"] == uid(100):
                target = self.add("Aim", id=uid(7), study_id=uid(3))
                fields["parents"] = [
                    self.add("Dependency", parent=target, role="ANNOTATION", revision=99)
                ]
            if case != "nested" and kind_name == "Artifact" and fields.get("producer_publication"):
                target = ids(self)["Cohort" if case == "cohort" else "Aim"]
                edges = [
                    self.add("Dependency", parent=target, role="EVIDENCE", revision=r)
                    for r in (
                        {"matching": [1], "revision_two": [2], "conflict": [1, 99]}.get(case, [99])
                    )
                ]
                if case == "other_role":
                    edges.append(self.add("Dependency", parent=target, role="CLAIM", revision=1))
                if case == "artifact":
                    edges = [self.add("Dependency", parent=self.root, role="EVIDENCE", revision=99)]
                fields["parents"] = sorted(fields["parents"] + edges)
            return super().add(kind_name, **fields)

    p = Clash(STEPS)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)
    policy = Double()
    root = tmp_path / "db"
    store = ready(root, p, policy)
    before = store.prefix()
    if case in ("matching", "revision_two"):
        store.publish(ACTOR, TOKEN, proposal(p))
        assert Store.open(root, CODEC, policy, retained=before).prefix() == store.prefix()
    else:
        reject(store, p, policy, TOKEN, "IDENTITY_CONFLICT")


@pytest.mark.parametrize(
    ("op", "code"),
    [
        ("bind", "WRONG_DOMAIN"),
        ("anchor", "INVALID_SCHEMA"),
        ("observe", "WRONG_DOMAIN"),
        ("takeover", "INVALID_SCHEMA"),
        ("advance", "INVALID_SCHEMA"),
        ("fence", "INVALID_SCHEMA"),
        ("publish", "INVALID_SCHEMA"),
    ],
)
def test_ingress_refusals(tmp_path: Path, op: str, code: str) -> None:
    p = build()
    root = tmp_path / "domain"
    policy = Double()
    store = ready(root, p, policy)
    store.publish(ACTOR, TOKEN, proposal(p))
    before = store.prefix()
    private = "PRIVATE-CANARY"
    receipt, _ = evidence(ids(p)["WitnessAppend"], policy)
    with pytest.raises(Refusal, match=code):
        if op == "bind":
            vector = CODEC.make("DependencyVersions", {"domain_id": uid(99), "entries": []})
            store.bind(ACTOR, replace(binding(p), versions=vector.raw))
        elif op == "anchor":
            store.anchor(ACTOR, receipt, private.encode(), uid(555))
        elif op == "observe":
            store.observe(ACTOR, receipt, (), uid(556))
        elif op == "takeover":
            store.takeover(ACTOR, True)
        elif op == "advance":
            store.advance(ACTOR, private, 1)
        elif op == "fence":
            store.fence(ACTOR, uid(70), 1, uid(60), "FAILED", private)
        else:
            store.publish(ACTOR, TOKEN, replace(proposal(p), commit=private))
    after = store.prefix()
    assert after.position == before.position + 1
    assert replace(after, position=before.position, journal=before.journal) == before
    with sqlite3.connect(store.database) as db:
        assert (
            private.encode()
            not in db.execute("SELECT body FROM history ORDER BY position DESC LIMIT 1").fetchone()[
                0
            ]
        )
        db.execute("delete from refusals")
    assert Store.open(root, CODEC, policy, retained=before).prefix() == after
    with sqlite3.connect(store.database) as db:
        (row,) = db.execute("select actor,operation,subject,code from refusals").fetchall()
        assert row[:2] == (ACTOR, op) and row[3] == code and len(bytes.fromhex(row[2])) == 32
        assert db.execute("select status from winners").fetchall() == [("COMMITTED_RESTRICTED",)]
