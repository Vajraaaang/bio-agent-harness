"""Re-signed timing controls for execution, publication, observation and replay."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from ..contracts.pipeline import check_graph
from .fixtures import ACTOR, CODEC, STEPS, TOKEN, Double, Pipeline, build, ids, proposal, ready
from .test_chronology import stage
from .test_lineage import reject


def instant(seconds: int) -> str:
    return f"2030-01-01T00:00:{seconds:02d}.000000Z"


class Timed(Pipeline):
    start = 0
    end = 0
    commit = 20

    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "Attempt":
            fields.update(started_at=instant(self.start), ended_at=instant(self.end))
        if kind_name == "Publication":
            fields["committed_at"] = instant(self.commit)
        if kind_name == "Receipt":
            fields["recorded_at"] = instant(self.commit)
        if kind_name == "Event":
            fields["created_at"] = instant(self.commit)
        return super().add(kind_name, **fields)


def finish(p: Pipeline) -> None:
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)


@pytest.mark.parametrize(
    ("role", "source_time", "valid"),
    [
        ("plan", 0, True),
        ("plan", 1, False),
        ("plan", 59, False),
        ("nested", 0, True),
        ("nested", 5, False),
        ("both", 5, False),
        ("output", 5, True),
        ("output", 20, True),
        ("output", 21, False),
        ("verification", 5, True),
        ("verification", 20, True),
        ("verification", 21, False),
        ("event", 20, True),
        ("event", 21, False),
    ],
)
def test_role_deadlines(tmp_path: Path, role: str, source_time: int, valid: bool) -> None:
    class Sources(Timed):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "Aim" and role in ("plan", "both", "nested"):
                requirement = self.requirement()
                if role == "nested":
                    parent = Pipeline.add(
                        self, "Aim", id=uid(857), study_id=uid(3), requirements=[requirement]
                    )
                    fields["parent_aims"] = [parent]
                else:
                    fields["requirements"] = [requirement]
            if (
                kind_name == "Artifact"
                and fields.get("producer_publication")
                and role in ("both", "output")
            ):
                parent = (
                    ids(self)["Aim"]
                    if role == "both"
                    else self.add(
                        "Aim", id=uid(843), study_id=uid(3), requirements=[self.requirement()]
                    )
                )
                edge = self.add("Dependency", role="EVIDENCE", parent=parent)
                fields["parents"] = sorted(fields["parents"] + [edge])
            if (kind_name, role) in (("Verification", "verification"), ("EventBody", "event")):
                source = self.add(
                    "SourceRecord", actor_id=uid(98), recorded_at=instant(source_time)
                )
                fields["checks" if role == "verification" else "evidence"] = [
                    self.add("Evidence", source=source, verified_by=uid(99))
                ]
            return super().add(kind_name, **fields)

        def requirement(self) -> str:
            source = self.add(
                "SourceRecord", source="user", actor_id=uid(97), recorded_at=instant(source_time)
            )
            return self.add("Requirement", id=uid(820), source="user", source_record=source)

    p = Sources(STEPS)
    finish(p)
    root = tmp_path / "db"
    policy = Double(now=instant(30))
    store = ready(root, p, policy)
    prior = store.prefix()
    if valid:
        store.publish(ACTOR, TOKEN, proposal(p))
        assert Store.open(root, CODEC, policy, retained=prior).prefix() == store.prefix()
    else:
        reject(
            store,
            p,
            policy,
            TOKEN,
            "VERIFICATION_REQUIRED" if role == "verification" else "PREFIX_DIVERGENCE",
        )


@pytest.mark.parametrize(
    ("case", "valid"),
    [
        ("equal", True),
        ("earlier", True),
        ("unrelated", True),
        ("before_creation", False),
        ("before_journal", False),
        ("at_journal", True),
        ("backdated", False),
        ("monotonic", False),
        ("during", False),
        ("late_admission", False),
        ("late_journal", False),
    ],
)
def test_execution_cut(tmp_path: Path, case: str, valid: bool) -> None:
    root = tmp_path / "db"
    policy = Double(
        now=instant(0 if case in ("equal", "late_journal", "before_journal", "at_journal") else 10)
    )

    def advance(point: str) -> None:
        if point == "locked_exposure" and case in ("late_journal", "before_journal", "at_journal"):
            policy.now = instant(10)

    s = Store.create(root, CODEC, policy, hook=advance)
    seed = build()
    recipient = seed.add("Recipient", principal_id=ACTOR, domain_id=uid(2))
    item = seed.add(
        "Exposure",
        id=uid(450),
        domain_id=uid(2),
        sequence=1,
        partition_ids=[uid(500)],
        recipient=recipient,
        status="potential",
        disclosure_kind="diagnostic",
        created_at=policy.now,
    )
    s.observe(ACTOR, json.dumps(seed.wires[item]).encode(), proposal(seed).records, uid(451))
    cut = s.prefix()
    with sqlite3.connect(s.database) as db:
        previous = {k: json.loads(v) for k, v in db.execute("SELECT digest,raw FROM envelopes")}

    unrelated = case in ("unrelated", "before_creation", "before_journal", "at_journal")

    class Dependent(Timed):
        start = 11 if case == "earlier" else 0
        end = 15 if case in ("during", "earlier") else 0
        commit = {"backdated": 0, "before_creation": 0, "before_journal": 5, "at_journal": 10}.get(
            case, 20
        )

        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "Artifact" and fields.get("id") == uid(100) and not unrelated:
                fields["parents"] = [self.add("Dependency", role="EXPOSURE", parent=item)]
            if kind_name == "RootAdmission" and case == "late_admission":
                source = self.add("SourceRecord", actor_id=uid(98), recorded_at=instant(5))
                fields["evidence"] = [self.add("Evidence", source=source, verified_by=uid(99))]
            if kind_name in ("Checkpoint", "EligibilityProof") and not unrelated:
                fields["event_prefix"] = cut.event
            if kind_name == "EligibilityDecision" and not unrelated:
                fields["evaluated_at_sequence"] = 1
            if kind_name == "Event":
                fields.update(previous_event_sha256=cut.event, domain_sequence=2)
            if kind_name == "WitnessAppend":
                fields["exposure_registry_digest"] = cut.exposure
            return super().add(kind_name, **fields)

    p = Dependent(STEPS)
    p.wires.update(previous)
    finish(p)
    policy.now = instant(30)
    stage(s, p, policy)
    if valid:
        s.publish(ACTOR, TOKEN, proposal(p))
        assert Store.open(root, CODEC, policy, retained=cut).prefix().sequence == 2
    else:
        reject(s, p, policy, TOKEN, "PREFIX_DIVERGENCE")


@pytest.mark.parametrize("seconds", [31536000, 31535999])
def test_approval_window(tmp_path: Path, seconds: int) -> None:
    class Window(Pipeline):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "ApprovalPolicy":
                fields["valid_seconds"] = seconds
            return super().add(kind_name, **fields)

    p = Window(STEPS)
    finish(p)
    policy = Double()
    root = tmp_path / "authority"
    store = ready(root, p, policy)
    prior = store.prefix()
    if seconds == 31536000:
        store.publish(ACTOR, TOKEN, proposal(p))
        assert Store.open(root, CODEC, policy, retained=prior).prefix().sequence == 1
    else:
        reject(store, p, policy, TOKEN, "SCOPE_CHANGED")
