"""Primary review controls for event cuts, anchoring and fail-closed barriers."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from .fixtures import ACTOR, CODEC, TOKEN, Double, build, ids, proposal, ready, rewrite
from .test_recovery import evidence


@pytest.mark.parametrize("issue", ["fact", "source", "worker", "abstain", "checkpoint"])
def test_contradiction(tmp_path: Path, issue: str) -> None:
    p = build()
    if issue in ("fact", "source", "worker"):
        src = p.add(
            "SourceRecord",
            attribution="unknown" if issue == "source" else "observed",
            actor_id=uid(89) if issue == "worker" else None,
        )
        check = p.add(
            "Evidence",
            verified_by=uid(99),
            source=src,
            fact="unknown" if issue == "fact" else "observed",
        )
        rewrite(p, "Verification", "checks", [check])
        code = "VERIFICATION_REQUIRED"
    else:
        if issue == "abstain":
            rewrite(p, "EligibilityDecision", "required_actions", ["abstain"])
        else:
            cut = p.body(p.body(p.branch)["checkpoint"])
            other = p.add("Checkpoint", **(cut | {"id": uid(880), "study_id": uid(777)}))
            rewrite(p, "Branch", "checkpoint", other)
        code = "INPUT_MISMATCH"
    store = ready(tmp_path / "db", p, Double())
    with pytest.raises(Refusal, match=code):
        store.publish(ACTOR, TOKEN, proposal(p))
    assert store.prefix().sequence == 0


@pytest.mark.parametrize("reason", ["FAILED", "SUPERSEDED", "CANCEL_REQUESTED", "ABSTAINED"])
def test_barrier(tmp_path: Path, reason: str) -> None:
    p = build()
    root = tmp_path / "db"
    policy = Double()
    store = ready(root, p, policy)
    before = store.prefix()
    store.fence(ACTOR, uid(70), 1, uid(60), reason, "SCOPE_FENCED")
    for s in (store, Store.open(root, CODEC, policy, retained=before)):
        with sqlite3.connect(s.database) as db:
            assert db.execute("SELECT state FROM tasks").fetchone() == ("STAGING",)
            assert db.execute("SELECT final FROM attempts").fetchone() == (None,)
            assert db.execute("SELECT attempt,reason,code FROM barriers").fetchone() == (
                uid(60),
                reason,
                "SCOPE_FENCED",
            )
        with pytest.raises(Refusal, match="SCOPE_FENCED"):
            s.publish(ACTOR, TOKEN, proposal(p))
        assert s.prefix().sequence == 0


@pytest.mark.parametrize(
    "fault", ["missing", "scope", "receipt", "publication", "revision", "swapped"]
)
def test_anchor_denial(tmp_path: Path, fault: str) -> None:
    class Deny(Double):
        def anchor_proof(self, request: Any) -> bytes | None:
            from .proof_fixture import supply

            return supply(request, fault)

    p = build()
    root = tmp_path / "db"
    policy = Deny()
    s = ready(root, p, policy)
    s.publish(ACTOR, TOKEN, proposal(p))
    before = s.prefix()
    with pytest.raises(Refusal, match="ANCHOR_REQUIRED"):
        s.anchor(ACTOR, *evidence(ids(p)["WitnessAppend"], policy), uid(501))
    assert Store.open(root, CODEC, policy, retained=before).prefix().ordinal == 0
    with sqlite3.connect(s.database) as db:
        assert db.execute("SELECT status FROM winners").fetchone() == ("COMMITTED_RESTRICTED",)


def test_anchor_recovery(tmp_path: Path) -> None:
    from hashlib import sha256

    from ..contracts.codec import canonical

    class Historical(Double):
        def anchor_proof(self, request: Any) -> bytes | None:
            pytest.fail("no new decisions during recovery")

    p = build()
    root = tmp_path / "db"
    policy = Double()
    s = ready(root, p, policy)
    s.publish(ACTOR, TOKEN, proposal(p))
    before = s.prefix()
    s.anchor(ACTOR, *evidence(ids(p)["WitnessAppend"], policy), uid(501))
    with sqlite3.connect(s.database) as db:
        db.execute("DELETE FROM guard_proofs WHERE action='anchor_prefix'")
    Store.open(root, CODEC, Historical(), retained=before)
    with sqlite3.connect(s.database) as db:
        assert db.execute(
            "SELECT guard FROM guard_proofs WHERE action='anchor_prefix'"
        ).fetchall() == [("anchor",)]
        pos, prev, raw = db.execute(
            "SELECT position,previous,body FROM history ORDER BY position DESC LIMIT 1"
        ).fetchone()
        data = json.loads(raw)
        groups = json.loads(data["data"]["proofs"])
        groups[0]["proofs"][0]["statement"]["receipt"] = "0" * 64
        data["data"]["proofs"] = canonical(groups).decode()
        raw = canonical(data)
        key = sha256(b"devharness.storage.entry/1\0" + bytes.fromhex(prev) + raw).hexdigest()
        trigger = db.execute(
            "SELECT sql FROM sqlite_master WHERE name='history_UPDATE'"
        ).fetchone()[0]
        db.execute("DROP TRIGGER history_UPDATE")
        db.execute("UPDATE history SET body=?,digest=? WHERE position=?", (raw, key, pos))
        db.execute("UPDATE metadata SET head=?", (key,))
        db.execute(trigger)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(root, CODEC, Historical(), retained=before)
