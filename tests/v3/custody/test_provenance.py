"""Independent re-signed root variants and correctly rehashed malformed journals."""

import json
import sqlite3
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.codec import canonical
from ..contracts.make_vectors import uid
from ..contracts.pipeline import check_graph
from .fixtures import ACTOR, CODEC, STEPS, TOKEN, Double, Pipeline, binding, proposal, ready
from .test_recovery import contradictory_history


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "self",
        "missing",
        "budget",
        "admission",
        "versions",
        "extra",
        "uncommitted",
        "cut_versions",
        "claimed_prior",
    ],
)
def test_signed_roots(tmp_path: Path, case: str) -> None:
    class Variant(Pipeline):
        def add(self, kind_name: str, **changes: Any) -> str:
            if (
                kind_name == "Artifact"
                and changes.get("id") == uid(100)
                and case in ("self", "missing")
            ):
                changes["producer_publication"] = uid(40 if case == "self" else 999)
            if kind_name == "RootAdmission":
                if case == "admission":
                    changes["artifacts"] = [self.artifact(9, None, [])]
                if case == "versions":
                    changes["dependency_versions"] = self.add(
                        "DependencyVersions", domain_id=uid(2), entries=[]
                    )
            if kind_name == "Checkpoint":
                if case == "cut_versions":
                    changes["dependency_versions"] = self.add(
                        "DependencyVersions", domain_id=uid(2), entries=[]
                    )
                if case == "uncommitted":
                    event_body = self.add("EventBody", entity=self.versions)
                    command = self.add("Command", verb="record", payload=event_body)
                    changes["event_prefix"] = self.add(
                        "Event",
                        previous_event_sha256=self.prefix,
                        command_sha256=command,
                        payload=event_body,
                    )
                if case == "claimed_prior":
                    # Issue an eligibility proof over an alternate source branch even
                    # though this authority has no prior events or admissions.
                    original = super().add("Checkpoint", **(changes | {"id": uid(865)}))
                    branch = self.add("Branch", id=uid(864), study_id=uid(3), checkpoint=original)
                    auth = self.add(
                        "Authorization", approvals=[], witness=self.add("Genesis", kind="witness")
                    )
                    use = self.add(
                        "CanUse",
                        artifact=self.root,
                        target_branch=branch,
                        authorization_context=auth,
                    )
                    changes["source_branch_id"] = uid(864)
                    changes["eligibility_evaluation"] = self.add(
                        "EligibilityProof",
                        requests=[use],
                        decisions=[self.add("EligibilityDecision", evaluated_at_sequence=0)],
                        event_prefix=self.prefix,
                    )
                if case == "budget":
                    changes["event_prefix"] = self.add("Genesis", kind="budget")
                if case == "extra":
                    changes["retained_artifacts"] = sorted([self.root, self.artifact(9, None, [])])
            if case == "claimed_prior" and kind_name == "Branch" and changes.get("id") == uid(4):
                changes["parent_branch_id"] = uid(864)
            return super().add(kind_name, **changes)

    p = Variant(STEPS)
    p.sign()
    invocation = p.resolve(0)
    p.publish(invocation, 0)
    p.anchor_fixture(invocation)
    check_graph(p.wires, p.raw)
    root = tmp_path / "authority"
    policy = Double()
    store = ready(root, p, policy)
    before = store.prefix()
    if case == "valid":
        assert store.publish(ACTOR, TOKEN, proposal(p)) == proposal(p).commit
        assert Store.open(root, CODEC, policy, retained=before).prefix().sequence == 1
        return
    code = (
        "PREFIX_DIVERGENCE"
        if case in ("budget", "uncommitted", "claimed_prior")
        else "INPUT_MISMATCH"
    )
    with pytest.raises(Refusal, match=code):
        store.publish(ACTOR, TOKEN, proposal(p))
    with sqlite3.connect(store.database) as db:
        for table in ("events", "winners", "outbox", "results", "outputs", "commands", "receipts"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    contradictory_history(store, p, policy, code)


def corrupt(db: sqlite3.Connection, case: str, missing: bool) -> None:
    pos, previous, raw = db.execute(
        "SELECT position,previous,body FROM history ORDER BY position DESC LIMIT 1"
    ).fetchone()
    entry = json.loads(raw)
    data = entry["data"]
    if case == "hold":
        data["expiry"] = ""
        db.execute("UPDATE holds SET expiry=''")
        table = "holds"
    elif case in ("short_hold", "missing_attempt"):
        assert data["attempt_id"] == uid(60)
        if case == "short_hold":
            data["expiry"] = entry["time"]
            db.execute("UPDATE holds SET expiry=?", (entry["time"],))
        else:
            data["attempt_id"] = uid(999)
        table = "holds"
    elif case == "epoch":
        data["epoch"] = True
        table = "coordinator"
    elif case == "advance":
        data["revision"] = True
        table = "versions"
    elif case == "fence":
        data["code"] = "invalid"
        db.execute("UPDATE barriers SET code='invalid'")
        table = "barriers"
    elif case == "refuse":
        data["subject"] = "bad"
        db.execute("UPDATE refusals SET subject='bad'")
        table = "refusals"
    else:
        table = "tasks"
        if case == "domain":
            data["DependencyVersions"]["domain_id"] = uid(999)
        elif case == "vector":
            data["vector"] = "0" * 64
        elif case == "lease":
            data["Lease"]["epoch"] = True
        elif case == "invocation":
            data["invocation"] = "x"
        elif case == "extra":
            data["extra"] = True
        db.execute("UPDATE tasks SET binding=?", (canonical(data),))
    if missing:
        db.execute(f"DELETE FROM {table}")
    raw = canonical(entry)
    new = sha256(b"devharness.storage.entry/1\0" + bytes.fromhex(previous) + raw).hexdigest()
    ddl = db.execute("SELECT sql FROM sqlite_master WHERE name='history_UPDATE'").fetchone()[0]
    db.execute("DROP TRIGGER history_UPDATE")
    db.execute("UPDATE history SET body=?,digest=? WHERE position=?", (raw, new, pos))
    db.execute("UPDATE metadata SET head=?", (new,))
    db.execute(ddl)


@pytest.mark.parametrize("route", ["open", "collect"])
@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize(
    "case",
    [
        "hold",
        "short_hold",
        "missing_attempt",
        "epoch",
        "advance",
        "fence",
        "refuse",
        "domain",
        "vector",
        "lease",
        "invocation",
        "extra",
    ],
)
def test_control_replay(tmp_path: Path, route: str, missing: bool, case: str) -> None:
    from .fixtures import build

    root = tmp_path / "authority"
    policy = Double()
    store = Store.create(root, CODEC, policy)
    before = store.prefix()
    digest = sha256(b"held").hexdigest()
    if case in ("short_hold", "missing_attempt"):
        store.bind(ACTOR, binding(build()))
        before = store.prefix()
        store.stage(BytesIO(b"held"), digest, 4, retain_until=policy.now, attempt_id=uid(60))
    else:
        store.stage(BytesIO(b"held"), digest, 4, retain_until="2031-01-01T00:00:00.000000Z")
    if case == "epoch":
        store.takeover(ACTOR, 1)
    elif case not in ("hold", "short_hold", "missing_attempt"):
        store.bind(ACTOR, binding(build()))
        if case == "advance":
            store.advance(ACTOR, uid(8), 1)
        if case == "fence":
            store.fence(ACTOR, uid(70), 1, uid(60), "FAILED", "SCOPE_FENCED")
        if case == "refuse":
            with pytest.raises(Refusal):
                store.takeover(ACTOR, 2)
    with sqlite3.connect(store.database) as db:
        corrupt(db, case, missing)
        projection = list(db.iterdump())
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        if route == "open":
            Store.open(root, CODEC, policy, retained=before)
        else:
            store.collect(before)
    assert (store.objects.path / digest).read_bytes() == b"held"
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT quarantine FROM metadata").fetchone()[0]

        def facts(lines: list[str]) -> list[str]:
            return [line for line in lines if not line.startswith('INSERT INTO "metadata"')]

        assert facts(projection) == facts(list(db.iterdump()))


def test_control_ingress_and_valid_hold(tmp_path: Path) -> None:
    from dataclasses import replace

    from .fixtures import build

    root = tmp_path / "authority"
    policy = Double()
    store = Store.create(root, CODEC, policy)
    initial = store.prefix()
    key = sha256(b"held").hexdigest()
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        store.stage(BytesIO(b"held"), key, 4, retain_until="")
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        store.takeover(ACTOR, True)
    original = binding(build())
    foreign = CODEC.make("DependencyVersions", {"domain_id": uid(999), "entries": []})
    with pytest.raises(Refusal, match="WRONG_DOMAIN"):
        store.bind(ACTOR, replace(original, versions=foreign.raw))
    rejected = store.prefix()
    assert replace(rejected, position=initial.position, journal=initial.journal) == initial
    assert rejected.position == initial.position + 2
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT operation,code FROM refusals ORDER BY position").fetchall() == [
            ("takeover", "INVALID_SCHEMA"),
            ("bind", "WRONG_DOMAIN"),
        ]
    store.stage(BytesIO(b"held"), key, 4, retain_until="2031-01-01T00:00:00.000000Z")
    recovered = Store.open(root, CODEC, policy, retained=initial)
    assert recovered.collect(initial) == 0
    assert (store.objects.path / key).read_bytes() == b"held"
