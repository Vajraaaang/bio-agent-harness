"""Versioned evaluator-side fixture definitions. No protected openings or qualification."""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from fractions import Fraction as F
from typing import Literal

from evals.reference.comparison import (
    identical,
    native_fraction,
    natural,
    require_tuples,
    valid_identity,
)
from evals.reference.family import PPB, Family, Hypothesis, cutoff

PHASES = ("development", "calibration", "locked", "external")
CUSTODIANS = ("fixture-author", "calibration-curator", "independent-custodian", "external-assessor")


def fingerprint(domain: str, values: object) -> str:
    """Versioned fixture hash only. Never hash or publish a real protected seed."""

    def ratio(value: object) -> tuple[int, int]:
        if not native_fraction(value):
            raise TypeError("Expected exact ratio")
        return value.as_integer_ratio()

    data = json.dumps(values, default=ratio, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(("t05/1/" + domain + "\0" + data).encode()).hexdigest()


@dataclass(frozen=True)
class Unit:
    key: str
    block: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Study:
    key: str
    stratum: str
    fixture: str
    seed: str
    units: tuple[Unit, ...]


@dataclass(frozen=True)
class Slot:
    key: str
    allocation_ppb: int


@dataclass(frozen=True)
class Scenario:
    key: str
    nonnull: tuple[Hypothesis, ...]
    sentinel: Hypothesis | None = None
    truth: F | None = None


@dataclass(frozen=True)
class Spec:
    stratum: str
    metric: str
    target: F
    side: Literal["upper", "lower"] = "upper"
    slot_id: str | None = None
    alternative: Hypothesis | None = None


@dataclass(frozen=True)
class Manifest:
    phase: str
    custodian: str
    source: str
    family: Family
    scenarios: tuple[Scenario, ...]
    slots: tuple[Slot, ...]
    trials_per_stratum: int
    studies: tuple[Study, ...]
    attempt: int = 1
    coverage_control: bool = False
    program_ppb: int = 50_000_000
    version: str = "t05/1"
    method: str = "synthetic-table-control/1"
    design: str = "independent study opportunities, fixed truth, first-slot sentinel"
    tolerance: str = "exact ratios and identity, scipy beta limits in binary64"
    refusal: str = "missing evidence, overlap, incomplete table, unknown scope, repeated seed"
    seed_policy: str = "SHA256 phase/attempt/stratum/index, synthetic fixtures only"
    status: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"

    def specs(self, scenario: Scenario) -> tuple[Spec, ...]:
        require_tuples(self.slots)
        if (
            type(scenario) is not Scenario
            or not valid_identity(scenario.key)
            or type(self.coverage_control) is not bool
            or not self.slots
        ):
            raise ValueError("INVALID_SCHEMA")
        cutoff(self.program_ppb)
        for slot in self.slots:
            if type(slot) is not Slot or not valid_identity(slot.key):
                raise ValueError("INVALID_SCHEMA")
            cutoff(slot.allocation_ppb)
        key = scenario.key
        specs = [Spec(key, "program", F(self.program_ppb, PPB))]
        specs.extend(
            Spec(key, "slot", F(slot.allocation_ppb, PPB), slot_id=slot.key) for slot in self.slots
        )
        if scenario.sentinel is not None:
            specs.append(Spec(key, "power", F(4, 5), "lower", alternative=scenario.sentinel))
            if self.coverage_control:
                specs.append(
                    Spec(key, "coverage", F(94, 100), "lower", alternative=scenario.sentinel)
                )
        specs.append(Spec(key, "numerical_failure", F(1, 100)))
        return tuple(specs)

    @property
    def bounds(self) -> tuple[Spec, ...]:
        require_tuples(self.scenarios)
        if not self.scenarios:
            raise ValueError("INVALID_SCHEMA")
        return tuple(spec for scenario in self.scenarios for spec in self.specs(scenario))

    @property
    def error_per_bound(self) -> F:
        if type(self.attempt) is not int or not 1 <= self.attempt <= 48:
            raise ValueError("INVALID_SCHEMA")
        return F(1, 20 * (2**self.attempt) * len(self.bounds))

    @property
    def protocol(self) -> str:
        return fingerprint(
            "protocol",
            (
                asdict(replace(self, studies=())),
                [asdict(spec) for spec in self.bounds],
                self.error_per_bound,
            ),
        )

    @property
    def digest(self) -> str:
        return fingerprint("manifest", (self.protocol, [asdict(s) for s in self.studies]))


def _roster(m: Manifest) -> Iterable[Study]:
    """Generate expected enrollment from the protocol, never from submitted outcomes."""
    protocol = m.protocol
    for scenario in m.scenarios:
        for i in range(m.trials_per_stratum):
            key = f"{m.phase}/{m.attempt}/{scenario.key}/{i}"
            seed = fingerprint("seed", key)
            units = tuple(Unit(f"{key}/u{j}", f"{key}/b{j}", (f"{key}/a{j}",)) for j in range(2))
            yield Study(
                key, scenario.key, fingerprint("fixture", (protocol, key, seed)), seed, units
            )


def _unique(values: Iterable[str], reason: str) -> None:
    seen = set()
    for value in values:
        if not valid_identity(value) or value in seen:
            raise ValueError(reason)
        seen.add(value)


def validate_study(study: Study) -> None:
    if type(study) is not Study or not all(
        valid_identity(v) for v in (study.key, study.stratum, study.fixture, study.seed)
    ):
        raise ValueError("INPUT_MISMATCH")
    require_tuples(study.units)
    for unit in study.units:
        if type(unit) is not Unit:
            raise ValueError("UNIT_UNVERIFIED")
        require_tuples(unit.aliases)
        if not all(valid_identity(v) for v in (unit.key, unit.block, *unit.aliases)):
            raise ValueError("UNIT_UNVERIFIED")


def _check_protocol(m: Manifest) -> None:
    if type(m) is not Manifest or type(m.family) is not Family:
        raise ValueError("INVALID_SCHEMA")
    require_tuples(m.scenarios, m.slots, m.studies)
    for study in m.studies:
        validate_study(study)
    if (
        not all(valid_identity(v) for v in (m.phase, m.custodian, m.source, m.version, m.method))
        or not all(type(sc) is Scenario for sc in m.scenarios)
        or not all(type(slot) is Slot for slot in m.slots)
    ):
        raise ValueError("INVALID_SCHEMA")
    if (
        m.phase not in PHASES
        or m.custodian != CUSTODIANS[PHASES.index(m.phase)]
        or type(m.attempt) is not int
        or not 1 <= m.attempt <= 48
        or not natural(m.trials_per_stratum, positive=True)
        or not m.scenarios
        or not m.slots
        or type(m.coverage_control) is not bool
    ):
        raise ValueError("INVALID_SCHEMA")
    _unique((s.key for s in m.scenarios), "DUPLICATE_ID")
    _unique((slot.key for slot in m.slots), "DUPLICATE_ID")
    cutoff(m.program_ppb)
    for slot in m.slots:
        cutoff(slot.allocation_ppb)
    if sum(s.allocation_ppb for s in m.slots) > m.program_ppb:
        raise ValueError("ALLOCATION_DENIED")
    family = set(m.family.hypotheses())
    for sc in m.scenarios:
        if (
            type(sc.nonnull) is not tuple
            or any(
                type(h) is not Hypothesis or not h.valid_keys() or h not in family
                for h in sc.nonnull
            )
            or len(set(sc.nonnull)) != len(sc.nonnull)
            or (
                sc.sentinel is not None
                and (
                    type(sc.sentinel) is not Hypothesis
                    or not sc.sentinel.valid_keys()
                    or sc.sentinel not in sc.nonnull
                )
            )
            or (sc.sentinel is None) != (sc.truth is None)
            or (sc.truth is not None and not native_fraction(sc.truth))
        ):
            raise ValueError("FAMILY_MISMATCH")


def _validate(m: Manifest) -> None:
    _check_protocol(m)
    protected = m.phase in PHASES[2:]
    source = "independent_validation" if m.phase == "external" else "synthetic"
    expected = Manifest(
        m.phase,
        CUSTODIANS[PHASES.index(m.phase)],
        source,
        m.family,
        m.scenarios,
        m.slots,
        m.trials_per_stratum,
        (),
        m.attempt,
        m.coverage_control,
        m.program_ppb,
    )
    if protected:
        expected = replace(expected, seed_policy="unavailable, independent custody required")
    if not identical(expected, replace(m, studies=())):
        raise ValueError("SCOPE_CHANGED")
    if protected:
        if m.studies or m.trials_per_stratum < 10_000:
            raise ValueError("EXPOSURE_UNSAFE")
        return
    if len(m.studies) != len(m.scenarios) * m.trials_per_stratum or any(
        actual != planned for actual, planned in zip(m.studies, _roster(m), strict=True)
    ):
        raise ValueError("PARTITION_MISMATCH")


def _disjoint(manifests: tuple[Manifest, ...]) -> None:
    studies = tuple(s for m in manifests for s in m.studies)
    _unique((s.key for s in studies), "DUPLICATE_ID")
    _unique((s.seed for s in studies), "SEED_REUSE")
    _unique((s.fixture for s in studies), "INPUT_MISMATCH")
    _unique(
        (name for s in studies for u in s.units for name in (u.key, *u.aliases)), "UNIT_OVERLAP"
    )
    _unique((u.block for s in studies for u in s.units), "UNIT_OVERLAP")


def freeze(manifests: tuple[Manifest, ...]) -> tuple[Manifest, ...]:
    require_tuples(manifests)
    if (
        any(type(m) is not Manifest or not valid_identity(m.phase) for m in manifests)
        or tuple(m.phase for m in manifests) != PHASES
    ):
        raise ValueError("PARTITION_MISMATCH")
    for m in manifests:
        _validate(m)
    _disjoint(manifests)
    return manifests


def check_attempt(m: Manifest, history: tuple[Manifest, ...]) -> None:
    """Reconcile the custodian's entire supplied prefix, including failed attempts."""
    require_tuples(history)
    if (
        type(m) is not Manifest
        or not valid_identity(m.phase)
        or type(m.attempt) is not int
        or m.phase not in PHASES[:2]
        or len(history) != m.attempt - 1
    ):
        raise ValueError("EXPOSURE_UNSAFE")
    for index, attempt in enumerate((*history, m), 1):
        _validate(attempt)
        if attempt.attempt != index or attempt.phase != m.phase:
            raise ValueError("ATTEMPT_CONFLICT")
    _disjoint((*history, m))


def synthetic_plan(
    phase: str,
    family: Family,
    scenarios: tuple[Scenario, ...],
    slots: tuple[Slot, ...],
    trials: int,
    *,
    coverage_control: bool = False,
    attempt: int = 1,
) -> Manifest:
    if not valid_identity(phase) or phase not in PHASES[:2]:
        raise ValueError("EXPOSURE_UNSAFE")
    empty = Manifest(
        phase,
        CUSTODIANS[PHASES.index(phase)],
        "synthetic",
        family,
        scenarios,
        slots,
        trials,
        (),
        attempt,
        coverage_control,
    )
    _check_protocol(empty)
    return replace(empty, studies=tuple(_roster(empty)))


_FAMILY = Family(("null1", "null2", "signal"))
_SIGNAL = _FAMILY.hypotheses()[-1]
_SCENARIOS = (Scenario("global", ()), Scenario("partial", (_SIGNAL,), _SIGNAL, F(2)))
_SLOTS = (Slot("small", 5_000_000),)

# Sequestered entries are requirements only, with no cases or openings.
MANIFESTS = freeze(
    (
        synthetic_plan("development", _FAMILY, _SCENARIOS, _SLOTS, 2),
        synthetic_plan("calibration", _FAMILY, _SCENARIOS, _SLOTS, 4),
        Manifest(
            "locked",
            CUSTODIANS[2],
            "synthetic",
            _FAMILY,
            _SCENARIOS,
            _SLOTS,
            10_000,
            (),
            seed_policy="unavailable, independent custody required",
        ),
        Manifest(
            "external",
            CUSTODIANS[3],
            "independent_validation",
            _FAMILY,
            _SCENARIOS,
            _SLOTS,
            10_000,
            (),
            seed_policy="unavailable, independent custody required",
        ),
    )
)
