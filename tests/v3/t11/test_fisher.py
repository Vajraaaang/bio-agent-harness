"""Disabled candidate on disposable paired fixtures. All openings are public test constants."""

import json
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import product
from pathlib import Path
from random import Random

import pytest

from devharness.bio.estimands.design.blind import compile_blind, complete_family
from devharness.bio.estimands.design.inputs import Controls, Snapshot
from devharness.bio.estimands.design.opened import Consumed, realize_fixture
from devharness.bio.methods.bulk.results import Report
from devharness.bio.methods.fisher.candidate import Premises, screen_fixture
from devharness.bio.methods.fisher.statistic import DiagnosticLaw, diagnostic, paired
from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import Refusal, canonical
from devharness.runtime.backends.expression.pins import pin
from devharness.runtime.backends.expression.worker import FixtureWorker, Trial
from devharness.runtime.storage.admission import reference

from ..custody.fixtures import CODEC
from ..t06.test_admission import Host
from ..t07.fixtures import Live
from ..t07.test_blind import Fixture, plan, setup_blind
from .fixtures import admitted, keyed, observations
from .test_worker import diagnostic as details


@dataclass
class Sharp:
    worker: FixtureWorker
    source: Fixture
    trial: Trial
    raw: bytes
    actual: bytes

    def evaluate(self) -> Report:
        return self.worker.sharp_fixture(self.trial, self.source, self.raw, self.actual)


def synthetic(path: Path, shift: int = 0) -> Sharp:
    path.mkdir(exist_ok=True)
    rows = observations(True, False, False)
    # Under the partial null, a stays fixed. Four other genes may change together.
    values = tuple(
        (20 if r.arm == "active" else 10, *(k + shift * int(r.arm == "active") for k in range(4)))
        for r in rows
    )
    host = Host(path)
    features = tuple("abcde")
    node = keyed(host, "fixture", rows, features, values, True)
    pins = pin(CODEC, Method.FISHER)
    cut, worker = admitted(host, (node,), pins)
    source, req, opening, obj = setup_blind(features, content=reference(CODEC, node.matrix).digest)
    snap = source.snapshot
    ident = pins.registration.identity
    e = snap.enrollment
    profile = e.profile.model_copy(
        update=dict(
            method=ident.digest,
            environment=pins.environment,
            implementation=ident.payload["implementation_digest"],
        )
    )
    source.snapshot = replace(
        snap, method=ident.raw, enrollment=e.model_copy(update=dict(profile=profile))
    )
    raw = req.model_copy(update=dict(source=source.snapshot.digest())).encode()
    pre = compile_blind(CODEC, source, raw)
    fixed = plan(pre)
    premises = Premises(
        law=pre.law,
        validity=CODEC.decode(snap.validity).digest,
        endpoint="raw_gene_count",
        labels="fixed",
        normalization="none",
        inclusion="complete",
        interference="none",
        partial_null="endpoint_fixed_for_every_assignment",
    )
    # Retain the synthetic T06 current authority using the T07 test adapter.
    controls = Controls(
        profile=profile,
        incomplete_units=(),
        exposures=(),
        annotation=None,
        included_features=features,
        minimum_cells=0,
    )
    source.live = Live(host, Snapshot(cut, controls, ident.raw))
    source.observation = Consumed(
        "c" * 64,
        pre.digest,
        fixed.raw,
        complete_family(CODEC, pre, fixed.raw).raw,
        cut,
        opening.raw,
        obj.raw,
        b"\x02",
    )
    realized = realize_fixture(CODEC, source, raw, pre.digest)
    trial = Trial(Method.FISHER, realized.digest, preflight=pre.digest, premises=premises.encode())
    return Sharp(worker, source, trial, raw, realized.inputs.encode())


def test_a33_full_pipeline_with_nuisance_shifts(tmp_path: Path) -> None:
    fixed = synthetic(tmp_path / "fixed")
    shifted = synthetic(tmp_path / "shifted", 500)
    a, b = fixed.evaluate(), shifted.evaluate()
    for result in (a, b):
        assert result.adjusted[0].row.p == Fraction(1, 256)
        assert result.adjusted[0].holm == Fraction(5, 256)
        assert result.rows[0].payload["effect"] == 10
        assert result.qualification == "NOT_EVALUATED" and not result.clinical_release_allowed
        assert result.rows[0].payload["convergence_status"] == "exact"
    assert a.adjusted[1].row.p == 1 and b.adjusted[1].row.p == Fraction(1, 256)
    assert a.counts.values[0][0] / sum(a.counts.values[0]) != b.counts.values[0][0] / sum(
        b.counts.values[0]
    )
    assert fixed.trial.premises
    for key, value in (
        ("normalization", "library_size"),
        ("labels", "learned"),
        ("inclusion", "response_based"),
        ("partial_null", "global_only"),
        ("law", "1" * 64),
        ("validity", "2" * 64),
    ):
        mutated = canonical(json.loads(fixed.trial.premises) | {key: value})
        prior = fixed.source.reads
        with pytest.raises(Refusal):
            fixed.worker.sharp_fixture(
                replace(fixed.trial, premises=mutated), fixed.source, fixed.raw, fixed.actual
            )
        assert fixed.source.reads == prior


def test_a34_no_population_mean_statement(tmp_path: Path) -> None:
    s = synthetic(tmp_path)
    # Each unit has two potential outcomes, indexed by control and active.
    potential = [
        (10, 0) if r.arm == "control" else (50, 20) for r in observations(True, False, False)
    ]
    assert sum(t - c for c, t in potential) < 0
    result = s.evaluate()
    observed = tuple(
        p[int(r.arm == "active")]
        for p, r in zip(potential, observations(True, False, False), strict=True)
    )
    assert tuple(r[0] for r in result.counts.values) == observed
    assert result.adjusted[0].holm == Fraction(5, 256) < Fraction(4, 100)
    info = details(result, 0)["details"]
    assert isinstance(info, dict)
    assert info["interpretation"] == "observed direction only, no population mean claim"
    assert result.rows[0].payload["effect_scale"] == "observed paired difference"
    assert result.rows[0].payload["lower_bound"] is result.rows[0].payload["upper_bound"] is None
    assert s.source.live
    with pytest.raises(Refusal, match="INVALID_PROCEDURE"):
        s.worker.counts(s.trial, s.source.live, s.raw, s.actual)


def test_a35_screen_before_read() -> None:
    source, request, _, _ = setup_blind(tuple(f"g{i:05}" for i in range(20_000)))
    with pytest.raises(Refusal, match="RESOLUTION_UNATTAINABLE"):
        screen_fixture(CODEC, source, request.encode(), b"{}")
    assert source.reads == 0
    s, r, _, _ = setup_blind()
    for field in ("mechanism", "support", "masses", "pairing_map"):
        bad = CODEC.make("AssignmentLaw", CODEC.decode(s.snapshot.law).payload | {field: "8" * 64})
        changed = Fixture(replace(s.snapshot, law=bad.raw))
        raw = r.model_copy(update=dict(source=changed.snapshot.digest())).encode()
        with pytest.raises(Refusal, match="INVALID_PROCEDURE"):
            screen_fixture(CODEC, changed, raw, b"{}")
        assert changed.reads == 0


@pytest.mark.parametrize("n", [2, 3, 5, 8, 9])
def test_exact_against_cartesian_reference(n: int) -> None:
    values = tuple((i * 4 + 1, 1 + 2 * (i % 3)) for i in range(n))
    scores = {}
    for flags in product((0, 1), repeat=n):
        active = sum(p[a] for p, a in zip(values, flags, strict=True))
        control = sum(p[1 - a] for p, a in zip(values, flags, strict=True))
        scores[sum(a * 2**i for i, a in enumerate(flags))] = Fraction(active - control, n)
    for mask, score in scores.items():
        t = paired(values, mask)
        assert t.statistic == score
        assert t.p == Fraction(sum(v >= score for v in scores.values()), len(scores))
        assert t.minimum == Fraction(2, 2**n)


def test_mass_ties_and_draw_correction() -> None:
    values = ((3, 0), (4, 1))
    law = DiagnosticLaw(2, ((0, 1, 5), (1, 1, 10), (2, 7, 10)))
    assert diagnostic(law, values, 1).p == 1
    assert diagnostic(law, values, 0).p == Fraction(1, 5)
    with pytest.raises(Refusal):
        diagnostic(law, values, 0, draws=9, seed=42)
    fair = DiagnosticLaw(2, tuple((i, 1, 4) for i in range(4)))
    for n in (1, 3, 17, 101):
        rng = Random(42)
        extreme = sum(rng.randrange(4) == 0 for _ in range(n))
        assert diagnostic(fair, values, 0, draws=n, seed=42).p == Fraction(extreme + 1, n + 1)
    assert diagnostic(fair, values, 0, draws=1, seed=9).p == Fraction(1, 2)
    for invalid in (((0, 1, 2), (0, 1, 2)), ((0, 2, 2),), ((0, 0, 1),), ((4, 1, 1),), ((0, 1, 2),)):
        with pytest.raises(Refusal):
            diagnostic(DiagnosticLaw(2, invalid), values, 0)
