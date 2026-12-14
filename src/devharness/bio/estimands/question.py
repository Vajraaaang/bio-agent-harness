"""Narrow typed estimands. Free text cannot change the mathematical target."""

from dataclasses import dataclass
from typing import Literal

from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.custody.v3.codec import require

from .evidence import Builder, distinct


class Selector(Frozen):
    mode: Literal["selected", "all_cells"]
    annotation: str | None
    population: str | None

    def check(self, wire: Builder) -> str:
        if self.mode == "selected":
            require(self.population != "all_cells", "DESIGN_MISMATCH")
            for value in (self.annotation, self.population):
                require(value and value.strip() == value, "DESIGN_MISMATCH")
        else:
            require(self.annotation is self.population is None, "DESIGN_MISMATCH")
        return wire.add("PopulationSelector", **self.model_dump())


class Question(Frozen):
    question: str
    population: str
    unit_field: str
    exposure: str
    numerator: str
    denominator: str
    time: str | None
    assumptions: Keys
    selector: Selector | None
    target: Literal["log_rate_ratio", "paired_sharp_null"]
    direction: Literal["two_sided", "positive", "negative", "unspecified"]

    @property
    def testing_population(self) -> str:
        """The study population remains in the estimand. Cell hypotheses use verified membership."""
        if self.selector is None:
            return self.population
        if self.selector.mode == "all_cells":
            return "all_cells"
        label = self.selector.population
        require(label and label != "all_cells", "DESIGN_MISMATCH")
        assert label is not None
        return label

    @property
    def arms(self) -> tuple[str, str]:
        return self.denominator, self.numerator


class Scope(Frozen):
    """Host-resolved study, fixture provenance and initial objective identity."""

    study: str
    aim: str
    requirements: Keys
    assay: str
    observations: Literal["bulk", "cells"]
    unit_field: str
    namespace: str
    build: str
    layer: str
    unit: str


@dataclass(frozen=True, slots=True)
class Objective:
    aim: str
    estimand: str
    null: str
    assumptions: str
    selector: str | None


def objective(wire: Builder, scope: Scope, q: Question, mode: str) -> Objective:
    sharp = mode == "confirmatory"
    require(mode in ("exploratory", "benchmark", "confirmatory"), "UNSUPPORTED_CLAIM")
    require(
        (q.target == "paired_sharp_null") == sharp
        and (q.direction == "unspecified") == sharp
        and (not sharp or (q.arms == ("control", "active") and q.selector is None)),
        "CLAIM_MISMATCH",
    )
    require(q.unit_field == scope.unit_field, "UNIT_UNVERIFIED")
    require((q.selector is not None) == (scope.observations == "cells"), "DESIGN_MISMATCH")
    distinct(q.arms, "DESIGN_MISMATCH")
    distinct(q.assumptions)
    distinct(scope.requirements)
    for text in (
        q.question,
        q.population,
        q.exposure,
        q.unit_field,
        scope.assay,
        scope.layer,
        scope.namespace,
        scope.build,
        scope.unit,
    ):
        require(text and text.strip() == text, "INVALID_SCHEMA")
    require(q.time is None or (q.time and q.time.strip() == q.time), "INVALID_SCHEMA")
    selector = q.selector.check(wire) if q.selector else None
    population = wire.definition("population", [q.population, selector])
    outcome = wire.definition(
        "integer endpoint", [scope.assay, scope.layer, scope.unit, scope.namespace, scope.build]
    )
    exposure = wire.definition("exposure", [q.exposure, *q.arms])
    assumptions = sorted(wire.definition("assumption", a) for a in q.assumptions)
    window = None if q.time is None else wire.definition("collection time", q.time)
    basis = [population, outcome, exposure, window, q.target]
    null = wire.definition(
        "null",
        [
            *basis,
            "no change for any assigned observation"
            if sharp
            else {
                "two_sided": "zero log rate ratio",
                "positive": "nonpositive log rate ratio",
                "negative": "nonnegative log rate ratio",
            }[q.direction],
        ],
    )
    alternative = wire.definition(
        "alternative", [*basis, "departure from the sharp null" if sharp else q.direction]
    )
    estimand = wire.add(
        "Estimand",
        population=population,
        independent_unit=q.unit_field,
        outcome=outcome,
        outcome_scale="integer counts" if sharp else "counts per fixed exposure",
        intervention_or_exposure=exposure,
        numerator=q.numerator,
        denominator=q.denominator,
        time_window=window,
        effect_measure="paired difference" if sharp else "log rate ratio",
        target_parameter=q.target,
        null_hypothesis=null,
        alternative_hypothesis=alternative,
        direction=q.direction,
        identification_assumptions=assumptions,
        generalization_scope=wire.definition("scope", "observed independent units only"),
    )
    aim = wire.add(
        "Aim",
        id=scope.aim,
        revision=1,
        study_id=scope.study,
        question=q.question,
        estimand=estimand,
        claim_type={
            "exploratory": "exploratory_estimate",
            "benchmark": "benchmark",
            "confirmatory": "fisher_sharp_null",
        }[mode],
        requirements=list(scope.requirements),
        parent_aims=[],
        supersedes=None,
    )
    return Objective(aim, estimand, null, wire.add("Assumptions", required=assumptions), selector)
