"""A disposable T01 domain with T02 eligibility and a separate T03 witness."""

from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from devharness.bio.estimands.design.blind import BlindSnapshot, compile_blind
from devharness.bio.estimands.design.opened import Consumed
from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.checkpoints.model import Admit, Asset
from devharness.custody.v3.codec import Record, canonical, parse
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port, Principal
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.investigations.approval import Approval, Pair, Trial
from devharness.runtime.investigations.history import History, Observation
from devharness.runtime.investigations.invocation import Job, Result
from devharness.runtime.investigations.template import Frozen
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR, CODEC, Double
from ..t02.test_paths import Policy
from ..t03.fixtures import DOMAIN, Key, Remote
from .fixtures import IMAGE, SCOPE, enrollment

SCREEN = Observation(
    uid(740),
    uid(741),
    uid(742),
    uid(743),
    uid(744),
    uid(745),
    "screen",
    "summary",
    "benchmark",
    "completed",
    (9, 1),
)


@dataclass(frozen=True)
class BlindCatalog:
    snapshot: BlindSnapshot

    def blind(self, key: str) -> BlindSnapshot | None:
        return self.snapshot if self.snapshot.digest() == key else None


class Host:
    def __init__(self, root: Path, count: int = 1, features: tuple[str, ...] = ("a", "b")):
        self.root = root
        self.program, self.fixtures = enrollment(count, features)
        self.keys = (Key(SCOPE.author, "author"), Key(SCOPE.reviewer, "independent_reviewer"))
        witness = Key(uid(24), "witness")
        pins = (
            *self.keys,
            witness,
            Key(ACTOR, "coordinator"),
            Key(self.program.curator, "curator"),
        )
        self.revoked: set[str] = set()
        self.denied: set[str] = set()
        self.now = STAMP
        self.port = Port(
            root,
            Principal(ACTOR, DOMAIN, "public_only", "coordinator"),
            Trust(CODEC, tuple(k.pin for k in pins), lambda key: key not in self.revoked),
            lambda: self.now,
            lambda actor, op, key: actor == ACTOR and op not in self.denied,
            Double(),
        )
        self.store = Store.create(root, CODEC, self.port)
        self.store.register_version(ACTOR, uid(99), 1)
        self.remote = Remote(self.store, witness)
        self.history = History(Coordinator.create(self.store, Policy()), self.remote, self.program)
        self.history.initialize()
        self.approval = Approval(self.history)
        self.trial = self.case(0)

    def case(self, i: int) -> Trial:
        item = self.fixtures[i]
        scope = replace(
            SCOPE,
            workflow=uid(900 + i),
            branch=uid(910 + i),
            checkpoint=uid(920 + i),
            roots=(uid(930 + i), uid(940 + i)),
            steps=(uid(950 + i), uid(960 + i), uid(970 + i)),
        )
        return Trial(item.request.encode(), BlindCatalog(item.snapshot), scope, IMAGE)

    def reopen(self) -> History:
        assert self.remote.floor
        store = Store.open(self.root, CODEC, self.port, retained=self.remote.floor.prefix)
        return History(Coordinator(store, Policy()), self.remote, self.program)

    def propose(self, trial: Trial) -> Frozen:
        frozen = self.approval.propose(trial)
        c = self.history.coordinator
        c.execute(
            ACTOR,
            str(uuid4()),
            c.revision,
            Admit(
                branch=frozen.branch.digest,
                admission=frozen.admission.digest,
                roots=tuple(
                    Asset(key=r.artifact, versions=trial.scope.versions) for r in frozen.roots
                ),
            ),
        )
        return frozen

    def pair(self, frozen: Frozen, ttl: int = 60) -> Pair:
        p = frozen.plan

        def sign(key: Key) -> bytes:
            return key.sign(
                "Approval",
                actor_id=key.pin.actor,
                role=key.pin.role,
                plan=p.digest,
                scoped_revision=p.payload["revision"],
                dependency_versions=p.payload["dependency_versions"],
                authorized_intent_id=p.payload["authorization_intent_id"],
                witnessed_prefix=self.remote.tip[1],
                nonce=str(uuid4()),
                expires_at=plus(self.now, ttl),
            ).raw

        return sign(self.keys[0]), sign(self.keys[1])

    def start(self) -> tuple[Frozen, str]:
        self.history.observe(replace(SCREEN, id=str(uuid4())))
        frozen = self.propose(self.trial)
        self.approval.freeze(self.trial, frozen)
        return frozen, self.approval.approve(self.trial, frozen.plan.digest, self.pair(frozen))


class Vault:
    """Keep fixture openings outside all approval, recovery and worker inputs."""

    def __init__(self, host: Host, frozen: Frozen, index: int = 0):
        self.fixture = host.fixtures[index]
        self.frozen = frozen
        self.pre = compile_blind(CODEC, self.fixture, self.fixture.request.encode())
        self.calls = 0
        self.path = host.root.parent / f"vault{index}"

    def open_fixture(self, consumption: Record) -> Consumed:
        self.calls += 1
        assert self.calls == 1
        self.path.mkdir()
        return Consumed(
            consumption.payload["intent"],
            self.pre.digest,
            self.frozen.plan.raw,
            self.frozen.family.raw,
            self.fixture.admit(self.path),
            self.fixture.opening,
            self.fixture.object_opening,
            self.fixture.assignment,
        )


def worker(job: Job) -> Result:
    if not job.invocation.payload["resolved_parent_publications"]:
        value = canonical([list(p) for p in job.roster])
    elif len(job.inputs) == 1:
        value = canonical([p[0] for p in parse(job.inputs[0].content)])
    else:
        value = canonical(len(set(parse(job.inputs[1].content))))
    return Result(job, value)
