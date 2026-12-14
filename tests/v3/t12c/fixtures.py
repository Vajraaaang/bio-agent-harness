"""Real T06 admissions and T07 compilations. Outcome tables are independent software fixtures."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import (
    Admission,
    Controls,
    Exposure,
    Formula,
    Request,
    Snapshot,
)
from devharness.bio.measurement_v3.model import Keys, Observation
from devharness.bio.methods.cohorts.alignment import (
    Alias,
    Design,
    Mapping,
    Signed,
    Study,
    statement,
)
from devharness.bio.methods.cohorts.pool import Direction
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.authority.trust import Trust

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import CODEC
from ..t03.fixtures import END, Key
from ..t06.test_admission import Host
from ..t07.fixtures import Live, data, facts, question


def digest(label: str) -> str:
    return sha256(label.encode()).hexdigest()


class Panel:
    def __init__(self) -> None:
        self.key = Key(uid(90), "curator")
        self.active = True
        self.trust = Trust(CODEC, (self.key.pin,), lambda _: self.active)
        self.sources: dict[str, Live] = {}
        self.designs: dict[str, Design] = {}
        self.results_read = 0
        self.withdraw = False
        self.results: dict[str, str] = {}
        self.plan: Mapping
        self.signed: Signed | None = None

    def register(self, **changes: object) -> None:
        self.plan = self.plan.model_copy(update=changes)
        record = statement(CODEC, self.plan)
        signature = self.key.sign(
            "Attestation", actor_id=self.key.pin.actor, subject=record.digest, purpose="source"
        )
        self.signed = Signed(self.plan.encode(), signature.raw)

    def clock(self) -> str:
        return STAMP

    def registration(self) -> Signed | None:
        return self.signed

    def design(self, key: str) -> Design | None:
        return self.designs.get(key)

    def resolve(self, key: str) -> Snapshot | None:
        live = self.sources.get(key)
        return live.resolve(key) if live else None

    def result(self, retained: str) -> str | None:
        self.results_read += 1
        if self.withdraw and self.results_read > 1:
            return None
        return self.results.get(retained)


def intake(
    tmp: Path, index: int, features: Keys, direction: Direction, change: str
) -> tuple[Live, Request]:
    tmp.mkdir()
    host = Host(tmp)
    arms = ("active", "control") if change == "reverse" else ("control", "active")
    profile, method = facts(arms)
    study = uid(4000 + index)
    scope = profile.scope.model_copy(update=dict(study=study, aim=uid(5000 + index)))
    profile = profile.model_copy(update=dict(scope=scope, cohort_id=uid(6000 + index)))
    q = question().model_copy(
        update=dict(
            time="week2" if change == "time" else "week1",
            population="other" if change == "population" else "enrolled",
            exposure="different" if change == "exposure" else "dose",
            denominator=arms[0],
            numerator=arms[1],
            direction=direction,
        )
    )
    units = tuple(uid(10000 + 10 * (0 if change == "donors" else index) + j) for j in range(6))
    blocks = tuple(uid(20000 + 10 * (0 if change == "blocks" else index) + j) for j in range(6))
    rows = tuple(
        Observation(
            key=f"obs{i}",
            sample=f"s{i}",
            library=f"lib{i}",
            aliquot=None,
            specimen=f"specimen{i}",
            unit=unit,
            block=blocks[i],
            time=q.time,
            arm="active" if i >= 3 else "control",
            batch="A",
        )
        for i, unit in enumerate(units)
    )
    node = data(host, "matrix", rows, 1 if change == "root" else index + 1, features)
    if change in ("build", "namespace", "unit"):
        node = node.model_copy(update={change: "different"})
        scope = scope.model_copy(update={change: "different"})
        profile = profile.model_copy(update=dict(scope=scope))
    partition = uid(7000 + index)
    plan = host.approve(node).model_copy(update=dict(partition=partition))
    cohort = Cohort(partition, units, blocks, (node.matrix.content,), "known")
    assert host.binding
    host.binding = replace(host.binding, manifest=plan.digest(), cohort=cohort)
    proof = host.api.admit(plan.encode(), END)
    assert proof.refusal is None and proof.authority
    rev, receipt = next(host.api.history())
    admission = Admission(
        rev, receipt.encode(), plan.encode(), proof.encode(), proof.authority, cohort
    )
    controls = Controls(
        profile=profile,
        incomplete_units=(),
        annotation=None,
        minimum_cells=0,
        exposures=tuple(Exposure(key=r.key, size=10.0) for r in rows),
        included_features=features[:1] if change == "filter" else features,
    )
    snapshot = Snapshot(admission, controls, method)
    req = Request(
        version="design.fixture/1",
        source=snapshot.digest(),
        question=q,
        formula=Formula(
            kind="independent",
            batch_levels=("A",),
            reference=arms[0],
            minimum_per_arm=2,
            incomplete="refuse",
        ),
        mode="exploratory",
        benchmark=None,
        normalization="fixed",
        dispersion="tagwise",
        test="wald",
    )
    return Live(host, snapshot), req


def panel(
    tmp: Path,
    axes: tuple[Keys, ...] = (("a", "b"), ("a", "b")),
    *,
    direction: Direction = "two_sided",
    change: str = "",
) -> Panel:
    host = Panel()
    studies = []
    for i, features in enumerate(axes):
        source, req = intake(tmp / str(i), i, features, direction, change if i == 1 else "")
        host.sources[req.source] = source
        candidate = compile_design(CODEC, host, req.encode())
        host.designs[candidate.digest] = Design(req.encode(), candidate.inputs.encode())
        profile = source.snapshot.controls.profile
        studies.append(
            Study(
                study=profile.scope.study,
                design=candidate.digest,
                role="external" if i < 2 else "discovery",
                sign=1,
                tissue="liver",
                aliases=tuple(
                    Alias(unit=u, donor=uid(30000 + 10 * i + j), related=uid(40000 + 10 * i + j))
                    for j, u in enumerate(source.snapshot.admission.cohort.units)
                ),
                influence=(digest(f"input-{i}"),),
            )
        )
    host.plan = Mapping(
        version="cohorts.mapping/1",
        source="software_fixture",
        curator=host.key.pin.actor,
        recorded_at=STAMP,
        selection="before_results",
        independence="verified_disjoint",
        overlap=digest("curated joint assessment"),
        studies=tuple(studies),
        features=tuple(sorted(set().union(*axes))),
        target=next(r.digest for r in candidate.evidence.records if r.name == "Estimand"),
        estimator="fixed",
        fallback="none",
        pair=(studies[0].study, studies[1].study),
    )
    host.register()
    return host
