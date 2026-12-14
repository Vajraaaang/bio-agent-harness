"""Synthetic host, byte oracle and independent T00 proposal builder."""

import json
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

from devharness.custody.v3.authority.trust import Signer, Trust
from devharness.custody.v3.checkpoints.model import Admit, Asset, Edge, Extend
from devharness.custody.v3.codec import canonical
from devharness.custody.v3.graph import Graph, Proposal
from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port, Principal
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.publication.fixture import run
from devharness.runtime.scheduling.model import Job, Ticket
from devharness.runtime.scheduling.service import Scheduler
from devharness.runtime.workflows.template import Template

from ..contracts.make_vectors import Corpus, uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR, CODEC, STEPS, Double, Pipeline, ids, proposal
from ..custody.test_recovery import evidence
from ..t02.test_paths import Policy, V, key


class Scenario(Pipeline):
    job: Job | None = None
    now = STAMP
    index = 0
    cut: Prefix
    nodes: list[str]

    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "RetryPolicy":
            fields.update(mode="transient_only", max_attempts=3, backoff_factor=2)
        if kind_name == "ResourceProfile":
            fields.setdefault("wall_seconds", 120)
        if kind_name == "ResourceBudget":
            fields.update(max_cpu_seconds=2400, max_wall_seconds=2400, max_parallel_tasks=2)
        if kind_name == "Usage":
            fields.update(agent_turns=0, model_tokens=0)
        if self.job:
            self.fill_attempt(kind_name, fields, self.job)
        return super().add(kind_name, **fields)

    def fill_attempt(self, name: str, f: dict[str, Any], j: Job) -> None:
        a = j.attempt
        assert a
        i = self.index
        if name == "Attempt":
            f.update(
                id=a.id,
                task_id=j.id,
                worker_id=a.worker,
                started_at=a.start,
                ended_at=self.now,
                lease_token_digest=a.token,
                lease_expires_at=a.expiry,
                attempt_number=a.number,
                coordinator_epoch=a.epoch,
                task_generation=a.number,
            )
        if name == "Publication":
            f.update(task_id=j.id, committed_at=self.now)
        if name == "Task":
            f.update(generation=a.number, reservation_id=a.reservation)
        if name == "DagNode":
            f.update(
                previous=self.cut.execution,
                parents=self.nodes,
                objects=[self.body(self.outputs[-1])["object"]],
            )
        if name == "Command":
            f.update(expected_revision=i + 1, idempotency_key=uid(403 + 10 * i))
        if name in ("AnchorIntent", "Outbound", "Receipt"):
            f["id"] = uid({"AnchorIntent": 401, "Outbound": 402, "Receipt": 404}[name] + 10 * i)
        if name == "Receipt":
            f.update(recorded_at=self.now)
        if name == "Outbound":
            f.update(idempotency_key=uid(401 + 10 * i))
        if name == "Event":
            f.update(
                event_id=uid(405 + 10 * i),
                created_at=self.now,
                domain_sequence=self.cut.sequence + 1,
                previous_event_sha256=self.cut.event,
            )
        if name == "WitnessAppend":
            f.update(
                intent_id=uid(401 + 10 * i),
                domain_sequence=self.cut.ordinal + 1,
                expected_previous_digest=self.cut.witness,
            )


class Lab:
    confirmed = True

    def __init__(
        self,
        path: Path,
        *,
        scenario: type[Scenario] = Scenario,
        retained: Prefix | None = None,
        now: str = STAMP,
        hook: Callable[[str], None] = lambda _: None,
    ):
        p = self.p = scenario(STEPS)
        p.sign()
        principal = p.add("Principal", id=ACTOR, role="coordinator", domain_id=uid(2))
        auth = p.add(
            "Authorization",
            principal=principal,
            approvals=sorted(p.approvals),
            policy=p.body(p.plan)["approval_policy"],
            witness=p.witness,
        )
        self.policy = Double(now=now)
        _, witness = evidence("0" * 64, self.policy)
        pins = [
            Signer(actor, role, canonical(p.wires[k]), STAMP, "2031-01-01T00:00:00.000000Z")
            for role, (actor, k) in p.signers.items()
        ]
        pins.append(Signer(uid(888), "witness", witness, STAMP, "2031-01-01T00:00:00.000000Z"))
        self.active = True
        self.root = path / "db"
        self.port = Port(
            self.root,
            Principal(ACTOR, uid(2), "public_only", "coordinator"),
            Trust(CODEC, tuple(pins), lambda _: self.active),
            self.policy.clock,
            self.policy.authorize,
            self.policy,
        )
        self.store = s = (
            Store.create(self.root, CODEC, self.port)
            if retained is None
            else Store.open(self.root, CODEC, self.port, retained=retained, hook=hook)
        )
        self.c = Coordinator(s, Policy())
        if retained is None:
            s.register_version(ACTOR, uid(8), 1)
            self.c.execute(
                ACTOR,
                uid(389),
                0,
                Admit(
                    branch=p.branch,
                    admission=ids(p)["RootAdmission"],
                    roots=(Asset(key=p.root, versions=V),),
                ),
            )
            for k, v in p.raw.items():
                s.stage(BytesIO(v), k, len(v), retain_until="2031-01-01T00:00:00.000000Z")
        g = Graph(
            CODEC,
            s.objects,
            {p.plan: "FrozenPlan", p.branch: "Branch", auth: "Authorization"},
            tuple(canonical(w) for w in p.wires.values()),
            lambda _: None,
        )
        self.spec = Template(
            plan=p.plan,
            branch=p.branch,
            authorization=auth,
            records=tuple(sorted(r.raw.decode() for r in g.records.values())),
        )
        self.service = Scheduler(self.c, self, epoch=s.epoch())

    def confirm(self, kind: str, job: Job, subject: str) -> bool:
        return self.confirmed and subject == key(kind)

    def start(self, task: str) -> Ticket:
        self.service.queue(task)
        ticket = self.service.lease(task, uid(89))
        data = self.service.dispatch(ticket)
        self.service.stage(ticket, run(data))
        return ticket

    def request(self, t: Ticket, i: int, *, swap: bool = False) -> Proposal:
        j = self.service.status(t.task)
        assert j.invocation
        p = self.p
        p.index = i
        p.now = self.policy.now
        p.cut = self.store.prefix()
        p.nodes = sorted(self.nodes_for(j))
        p.job = j
        for record in j.invocation.records:
            r = CODEC.decode(record.encode())
            p.wires[r.digest] = json.loads(record)
        inv = p.body(j.invocation.key)
        if swap:
            inv = inv | dict(
                resolved_input_artifacts=[p.root], resolved_input_objects=[p.body(p.root)["object"]]
            )
        p.publish(inv, i)
        p.anchor_fixture(inv)
        return proposal(p)

    def nodes_for(self, j: Job) -> set[str]:
        assert j.invocation
        nodes = set[str]()
        for parent in j.invocation.parents:
            winner = self.store.winner(self.store.envelope(parent).payload["task_id"], 1)
            assert winner
            nodes.add(winner[2])
        return nodes

    def anchor(self, req: Proposal, i: int) -> None:
        corpus = Corpus()
        signed = corpus.sign("witness", "WitnessReceipt", dict(append_digest=req.append))
        self.store.anchor(
            ACTOR,
            canonical(corpus.records["witness"]["envelope"]),
            canonical(corpus.records["witness_key"]["envelope"]),
            uid(6600 + i),
        )
        assert self.store.prefix().witness == signed
        p = self.p
        asset = p.outputs[-1]
        parents = tuple(Edge(**p.body(k)) for k in p.body(asset)["parents"])
        self.c.execute(
            ACTOR,
            uid(700 + i),
            self.c.revision,
            Extend(
                branch=p.branch,
                asset=Asset(
                    key=asset, node=self.store.prefix().execution, versions=V, parents=parents
                ),
            ),
        )
