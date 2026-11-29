"""Cell-scoped release claims and a deterministic dossier for a sealed evaluation."""

from __future__ import annotations

import html
import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime
from itertools import product
from typing import Any, Literal, NamedTuple, get_args

from pydantic import JsonValue

from .evaluation_admission import validate_admission
from .evaluation_contracts import (
    AdmissionPolicy,
    Bound,
    CapabilityEnvelope,
    Card,
    CardResult,
    Cell,
    Claim,
    EnvelopeCell,
    Stratum,
)
from .expert_panel import CORE_COHORTS, SPATIAL
from .external_benchmarks import SUITES
from .rna_release_evaluation import (
    Identity,
    _clusters,
    _instant,
    account_release_campaign,
    empirical_bernstein_upper,
    exact_global_null_upper,
    record_digest,
)

CARDS: tuple[Card, ...] = get_args(Card)
CARD_TITLES = {
    1: "Statistical calibration",
    2: "Perturbation detection",
    3: "Selective abstention",
    4: "Method comparison",
    5: "External benchmarks and transfer",
    6: "Thesis reproduction",
}
CellKey = tuple[str, str]
Scope = tuple[str, str, str]
Execution = Literal["incomplete", "completed", "locked_completed"]


def _key(cell: Cell) -> CellKey:
    return cell.axis_a, cell.axis_b


def _expected(policy: AdmissionPolicy, card: Card) -> set[Scope]:
    design = policy.designs[str(card)]
    if card <= 4:
        strata = design.get("strata")
        if not isinstance(strata, dict) or not strata:
            raise ValueError(f"S{card} requires a prospective stratum inventory")
        scopes = set()
        for name, spec in strata.items():
            if not isinstance(spec, dict):
                raise ValueError("invalid prospective stratum")
            cell = Cell.model_validate(spec.get("cell"))
            scopes.add((*_key(cell), name))
        return scopes

    cell = Cell.model_validate({k: design.get(k) for k in ("axis_a", "axis_b")})
    if card == 5:
        return {(*_key(cell), suite) for suite in SUITES}
    spatial = design.get("spatial_cohort")
    selected = str(spatial) if spatial in SPATIAL else "spatial_cohort"
    return {(*_key(cell), cohort) for cohort in (*CORE_COHORTS, selected)}


def _complete_cards(
    policy: AdmissionPolicy, cards: list[CardResult]
) -> list[CardResult]:
    by_card = {card.card: card.strata for card in cards}
    if len(by_card) != len(cards):
        raise ValueError("duplicate scorecard result")
    completed = []
    for number in CARDS:
        expected = _expected(policy, number)
        rows = by_card.get(number, [])
        supplied = {(*_key(row.cell), row.stratum): row for row in rows}
        if len(supplied) != len(rows) or supplied.keys() - expected:
            raise ValueError(f"duplicate or unfrozen S{number} stratum")
        inventory = []
        for a, b, name in sorted(expected):
            if a not in policy.axes_a or b not in policy.axes_b:
                raise ValueError("prospective stratum outside frozen axes")
            row = supplied.get((a, b, name))
            if row is None:
                row = Stratum(
                    cell=Cell(axis_a=a, axis_b=b),
                    stratum=name,
                    status="unmeasured",
                    metrics={},
                    reasons=["missing_prospective_stratum_result"],
                )
            inventory.append(row)
        completed.append(CardResult(card=number, strata=inventory))
    return completed


def _executions(policy: AdmissionPolicy, ledger: dict) -> dict[CellKey, Execution]:
    # Admission has already reconciled every assignment, expected attempt and outcome.
    bindings = policy.controls.get("execution_bindings", [])
    if not isinstance(bindings, list):
        raise ValueError("invalid execution bindings")
    attempts = {a["attempt_id"]: a for a in ledger["attempts"]}
    verified = set()
    for outcome in ledger["outcomes"]:
        terminal = attempts[outcome["terminal_attempt_id"]]
        if terminal["status"] == "completed" and terminal["invocation"] is not None:
            verified.add(outcome["assignment_id"])
    studies = policy.protocol["studies"]
    if not isinstance(studies, list):
        raise ValueError("invalid study registry")
    locked = {
        study["study_id"]
        for study in studies
        if isinstance(study, dict) and study.get("partition") == "locked_qualification"
    }
    locked_ids = {a.assignment_id for a in policy.assignments if a.study_id in locked}
    statuses: dict[CellKey, Execution] = {}
    for binding in bindings:
        if not isinstance(binding, dict):
            raise ValueError("invalid execution binding")
        cell = Cell.model_validate(binding.get("cell"))
        ids = binding.get("assignment_ids")
        key = _key(cell)
        statuses[key] = "incomplete"
        if isinstance(ids, list) and ids and all(i in verified for i in ids):
            statuses[key] = (
                "locked_completed" if all(i in locked_ids for i in ids) else "completed"
            )
    return statuses


def _passed(rows: list[Stratum]) -> bool:
    return bool(rows) and all(row.status == "passed" for row in rows)


def _binding_calibration(policy: AdmissionPolicy, row: Stratum) -> bool:
    specs = policy.designs["1"].get("strata")
    spec = specs.get(row.stratum) if isinstance(specs, dict) else None
    if not isinstance(spec, dict):
        return False
    deltas = spec.get("deltas")
    opportunities = spec.get("opportunities")
    raw = row.metrics.get("bounds")
    gate = spec.get("upper_gate")
    if (
        not isinstance(deltas, dict)
        or not deltas
        or not isinstance(raw, list)
        or not isinstance(opportunities, list)
        or not isinstance(gate, (float, int))
        or len(raw) != len(deltas)
    ):
        return False
    checked = {}
    for value in raw:
        try:
            bound = Bound.model_validate(value)
        except ValueError:
            return False
        endpoint = f"{row.stratum}.{bound.method}"
        if (
            row.stratum == "agent.negative_finding"
            and bound.method == "clopper_pearson"
        ):
            endpoint = f"{row.stratum}.false_finding"
        if bound.n != len(opportunities) or bound.upper > gate:
            return False
        checked[endpoint] = bound.delta
    return checked == deltas


def _independently_corroborated(rows: list[Stratum]) -> bool:
    return bool(rows) and all(
        row.metrics.get("panel_mode") == "locked_qualification"
        and row.metrics.get("panel_origin") == "human_expert_panel"
        and row.metrics.get("independent_expert_validation") is True
        and row.metrics.get("independent_biological_replication") is True
        for row in rows
    )


def _claim(
    policy: AdmissionPolicy,
    rows: dict[Card, list[Stratum]],
    execution: Execution | None,
    gates_passed: bool,
) -> Claim:
    if execution == "incomplete":
        return "none"
    if execution is None:
        return (
            "none"
            if any(
                r.status != "unmeasured"
                for card_rows in rows.values()
                for r in card_rows
            )
            else "unmeasured"
        )
    requested = policy.governance.requested_level
    if requested == "L1":
        return "L1_execution_verified"
    if (
        not gates_passed
        or policy.mode != "locked_qualification"
        or execution != "locked_completed"
        or not _passed(rows[1])
        or not all(_binding_calibration(policy, row) for row in rows[1])
    ):
        return "uncalibrated_L1"
    if (
        requested == "L3"
        and policy.governance.tier != "solo"
        and all(_passed(rows[n]) for n in CARDS[1:])
        and _independently_corroborated(rows[6])
    ):
        return "L3_scientifically_supported"
    return "L2_statistically_calibrated"


def _per_useful(total: float | None, costs: dict) -> float | None:
    n = costs["useful_answers"]
    if not n or costs["unknown_usefulness_studies"] or total is None:
        return None
    return total / n


def _human_burden(policy: AdmissionPolicy, events: list[dict], costs: dict) -> dict:
    # Only rostered owner identities identify human work in this ledger format.
    owners = policy.protocol["owners"]
    assert isinstance(owners, list)
    automated_roles = (
        {"custodian", "release"} if policy.governance.tier != "standard" else set()
    )
    people: set[tuple[str, str]] = set()
    machines: set[tuple[str, str]] = set()
    for owner in owners:
        if isinstance(owner, dict) and isinstance(identity := owner["identity"], dict):
            owner_id = Identity.model_validate(identity)
            key = (owner_id.name, owner_id.sha256)
            (machines if owner["role"] in automated_roles else people).add(key)
    seconds = []
    unknown = 0
    for event in events:
        actor = event["actor"]
        key = (actor["name"], actor["sha256"])
        if key in people:
            seconds.append(event["usage"]["wall_seconds"])
        elif key not in machines:
            unknown += 1
    duration = None if unknown or None in seconds else math.fsum(seconds)
    return {
        "known_human_interventions": len(seconds),
        "interventions_with_unknown_actor_type": unknown,
        "human_interventions_per_useful_study": _per_useful(
            None if unknown else len(seconds), costs
        ),
        "human_intervention_seconds_per_useful_study": _per_useful(duration, costs),
    }


def _latency_total(attempts: list[dict], units: dict[str, str]) -> float | None:
    spans: dict[str, tuple[datetime, datetime]] = {}
    for attempt in attempts:
        start = _instant(attempt["started_at"])
        end = _instant(attempt["ended_at"])
        if start is None or end is None:
            return None
        unit = units[attempt["assignment_id"]]
        first, last = spans.get(unit, (start, end))
        spans[unit] = min(start, first), max(end, last)
    return math.fsum((last - first).total_seconds() for first, last in spans.values())


def _burden(
    policy: AdmissionPolicy, ledger: dict, account: dict
) -> dict[str, JsonValue]:
    by_assignment = {a["assignment_id"]: a["arm_id"] for a in ledger["assignments"]}
    clusters, _ = _clusters(policy.protocol["studies"])
    units = {a.assignment_id: clusters[a.study_id] for a in policy.assignments}
    attempts: dict[str, list[dict]] = defaultdict(list)
    for attempt in ledger["attempts"]:
        attempts[by_assignment[attempt["assignment_id"]]].append(attempt)
    arms: dict[str, JsonValue] = {}
    for arm, costs in sorted(account["costs"].items()):
        events = [i for a in attempts[arm] for i in a["interventions"]]
        seconds = [i["usage"]["wall_seconds"] for i in events]
        intervention_seconds = (
            None if any(s is None for s in seconds) else math.fsum(seconds)
        )
        ratios = costs["per_useful_answer"]
        latency = (
            _latency_total(attempts[arm], units)
            if costs["latency_p50"] is not None
            else None
        )
        arms[arm] = {
            "assigned_studies": costs["assigned_studies"],
            "useful_studies": costs["useful_answers"],
            "unknown_usefulness_studies": costs["unknown_usefulness_studies"],
            "attempt_statuses": dict(
                sorted(Counter(a["status"] for a in attempts[arm]).items())
            ),
            "total_spend_usd": costs["usage"]["spend_usd"],
            "spend_usd_per_useful_study": ratios["spend_usd"],
            "attempt_wall_seconds_per_useful_study": ratios["wall_seconds"],
            "total_assigned_study_latency_seconds": latency,
            "assigned_study_latency_seconds_per_useful_study": _per_useful(
                latency, costs
            ),
            "assigned_study_latency_p50_seconds": costs["latency_p50"],
            "assigned_study_latency_p95_seconds": costs["latency_p95"],
            "latency_definition": costs["latency_definition"],
            "reviews_per_useful_study": ratios["reviews"],
            **_human_burden(policy, events, costs),
            "recorded_interventions": len(events),
            "interventions_per_useful_study": _per_useful(len(events), costs),
            "intervention_wall_seconds_per_useful_study": _per_useful(
                intervention_seconds, costs
            ),
        }
    return {
        "assigned_studies": account["assigned_studies"],
        "assignments": account["assignments"],
        "attempts": account["attempts"],
        "retries": account["retries"],
        "unknown_usage_attempts": account["unknown_usage_attempts"],
        "ledger_sha256": record_digest(ledger),
        "by_arm": arms,
    }


class _Observation(NamedTuple):
    value: float | None
    denominator: int | None
    measure: str
    reason: str | None = None


def _risk_observation(
    ep: dict, metric: dict, protocol: dict, minimum: int, gate: dict
) -> _Observation:
    rows = metric["studies"]
    reporting = [r for r in rows if r["discoveries"] > 0]
    scope = ep["reporting_scope"].lower().replace("-", "_")
    conditional = scope in {"reporting_conditioned", "reporting_conditional"}
    kind = ep["kind"]
    name = "reporting_conditioned_study_fdp" if conditional else kind
    n = len(reporting) if conditional else metric["independent_n"]
    if any(not r["exposures_known"] for r in rows):
        return _Observation(None, None, name, "unknown_reporting_denominator")
    if conditional and len(reporting) < minimum:
        return _Observation(None, n, name, "reporting_minimum_unmet")
    if not n or metric["independent_n"] is None:
        return _Observation(None, n, name, "missing_independent_studies")
    if conditional and kind != "fdp":
        return _Observation(None, n, name, "unsupported_conditional_endpoint")
    if not conditional and scope not in {"request", "full", "unconditional"}:
        return _Observation(None, n, name, "unsupported_reporting_scope")
    selected = reporting if conditional else rows
    if any(r["fdp"] is None for r in selected):
        return _Observation(None, n, name, "unadjudicated_discoveries")
    if ep["bound_method"] is None:
        # Ratified operational thresholds may explicitly target observed point rates.
        values = [
            r["fdp"] if kind == "fdp" else int(r["discoveries"] > 0) for r in selected
        ]
        return _Observation(math.fsum(values) / n, n, name)
    return _risk_bound(ep, metric, protocol, selected, name, gate)


def _risk_bound(ep, metric, protocol, selected, name, gate):
    n = len(selected)
    allocation = next(
        (
            a
            for a in protocol["confidence"]["allocations"]
            if a["allocation_id"] == ep["confidence_allocation_id"]
            and a["gate_id"] == gate["gate_id"]
        ),
        None,
    )
    if not allocation or gate["direction"] != "maximum":
        return _Observation(None, n, name, "no_matching_upper_bound_allocation")
    # The campaign's fixed N spans regimes. Each endpoint has its own prospectively
    # assigned cluster inventory, and a conditioned estimand has a smaller observed N.
    clusters, _ = _clusters(protocol["studies"])
    frozen = {
        clusters[s["study_id"]]
        for s in protocol["studies"]
        if all(s[k] == ep[k] for k in ("partition", "regime", "stratum"))
    }
    if {r["study_cluster"] for r in metric["studies"]} != frozen:
        return _Observation(None, n, name, "frozen_study_inventory_mismatch")
    if ep["bound_method"] == "exact_binomial":
        bound = exact_global_null_upper(
            sum(r["discoveries"] > 0 for r in selected),
            n,
            delta=allocation["delta"],
        )
    elif ep["bound_method"] == "empirical_bernstein" and n >= 2:
        bound = empirical_bernstein_upper(
            [r["fdp"] for r in selected],
            delta=allocation["delta"],
            independent=True,
            sampling_frozen=True,
            stopping_frozen=True,
        )
    else:
        return _Observation(None, n, name, "risk_bound_unavailable")
    return _Observation(bound, n, name + "_upper_bound")


def _gate_observation(ep, metric, protocol, minimum, gate):
    allocated = any(
        a["gate_id"] == gate["gate_id"] and a["endpoint_id"] == ep["endpoint_id"]
        for a in protocol["confidence"]["allocations"]
    )
    if (allocated or ep["confidence_allocation_id"]) and not ep["bound_method"]:
        return _Observation(None, None, ep["kind"], "missing_frozen_bound_method")
    if ep["kind"] in {"fdp", "global_null_any_discovery"}:
        return _risk_observation(ep, metric, protocol, minimum, gate)
    if ep["reporting_scope"].lower().replace("-", "_") in {
        "reporting_conditioned",
        "reporting_conditional",
    }:
        return _Observation(None, None, ep["kind"], "unsupported_conditional_endpoint")
    if "point" in metric:
        return _Observation(metric["point"], metric["denominator"], ep["kind"])
    if ep["kind"] == "critical_integrity":
        n = metric["endpoint_denominator"]
        value = metric["accepted_critical_violations"]
        if not metric["opportunity_denominator"] or metric["unknown_opportunities"]:
            value = None
        return _Observation(value, n, "accepted_critical_violations")
    if ep["kind"] == "numerical_agreement":
        values = [q["agreement"] for q in metric["quantities"]]
        n = metric["expected_denominator"]
        rate = (
            sum(values) / n if n and len(values) == n and None not in values else None
        )
        return _Observation(rate, n, "numerical_agreement_rate")
    return _Observation(None, None, ep["kind"], "no_supported_scalar_gate_measure")


def _check(obs: _Observation, direction: str, threshold: float) -> dict:
    value, n, measure, reason = obs
    if reason or value is None or not n:
        status = "unmeasured"
        reason = reason or "missing_adjudication_or_denominator"
    else:
        passed = value >= threshold if direction == "minimum" else value <= threshold
        status, reason = ("passed", None) if passed else ("failed", "threshold_unmet")
    return {
        "status": status,
        "reason": reason,
        "measure": measure,
        "observed": value,
        "denominator": n,
        "direction": direction,
        "threshold": threshold,
    }


def _utility_checks(assignments, ledger, units, floor):
    outcomes = {o["assignment_id"]: o for o in ledger["outcomes"]}
    arms: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for assignment in assignments:
        aid = assignment["assignment_id"]
        arm, cluster = assignment["arm_id"], units[assignment["study_id"]]
        outcome = outcomes[aid]
        valid = outcome["adjudication"] is not None and outcome["independent"] is True
        arms[arm][cluster].append(outcome["useful"] if valid else None)
    for arm, clusters in sorted(arms.items()):
        n = len(clusters)
        rate = None
        if not any(None in values for values in clusters.values()):
            rate = sum(all(values) for values in clusters.values()) / n
        yield {
            "arm": arm,
            **_check(_Observation(rate, n, "useful_completion"), "minimum", floor),
        }


def _protocol_checks(policy, ledger, account):
    protocol = policy.protocol
    minimum = policy.controls["reporting_minimum"]
    bindings = {
        _key(Cell.model_validate(b["cell"])): set(b["assignment_ids"])
        for b in policy.controls["execution_bindings"]
    }
    assignments = {a["assignment_id"]: a for a in ledger["assignments"]}
    endpoints = {ep["endpoint_id"]: ep for ep in protocol["endpoints"]}
    units, _ = _clusters(protocol["studies"])
    cells_pass = dict.fromkeys(bindings, True)
    gate_checks, utility = [], []
    for gate in protocol["gates"]:
        for eid in gate["endpoint_ids"]:
            ep = endpoints[eid]
            report = account["endpoint_scores"][eid]
            for arm, metric in sorted(report["arms"].items()):
                ids = {
                    aid
                    for aid in report["assignment_ids"]
                    if assignments[aid]["arm_id"] == arm
                }
                applies = [key for key, members in bindings.items() if ids & members]
                obs = _gate_observation(ep, metric, protocol, minimum, gate)
                if len(applies) > 1:
                    obs = _Observation(
                        None, None, obs.measure, "pooled_endpoint_has_no_cell_bound"
                    )
                if not ids:
                    # Without assigned evidence the gate has no resolvable cell scope.
                    # It cannot authorize a promotion in any executing cell.
                    applies = list(bindings)
                    obs = _Observation(
                        None, 0, obs.measure, "missing_endpoint_assignment"
                    )
                check = _check(obs, gate["direction"], gate["threshold"])
                gate_checks.append(
                    {
                        "gate_id": gate["gate_id"],
                        "endpoint_id": eid,
                        "arm": arm,
                        "cells": [{"axis_a": a, "axis_b": b} for a, b in applies],
                        **check,
                    }
                )
                for key in applies:
                    cells_pass[key] &= check["status"] == "passed"
    for key, members in bindings.items():
        rows = [assignments[aid] for aid in sorted(members)]
        for check in _utility_checks(rows, ledger, units, protocol["utility_floor"]):
            utility.append({"cell": {"axis_a": key[0], "axis_b": key[1]}, **check})
            cells_pass[key] &= check["status"] == "passed"
    return {
        "reporting_minimum": minimum,
        "endpoints": gate_checks,
        "utility_floor": utility,
    }, cells_pass


def build_envelope(
    policy: AdmissionPolicy,
    evidence: dict,
    *,
    expected_root: str,
    expected_evidence_root: str,
) -> CapabilityEnvelope:
    """Recompute every score from externally rooted campaign evidence."""
    from .evaluation_campaign import score_campaign

    return score_campaign(
        policy,
        evidence,
        expected_root=expected_root,
        expected_evidence_root=expected_evidence_root,
    )


def _project_envelope(
    policy: AdmissionPolicy,
    cards: list[CardResult],
    ledger: dict,
    *,
    policy_sha256: str,
) -> CapabilityEnvelope:
    """Project results derived by the campaign scorer onto the frozen policy axes."""
    validate_admission(policy, policy_sha256, ledger)
    account = account_release_campaign(policy.protocol, ledger)
    gate_results, gates_passed = _protocol_checks(policy, ledger, account)
    completed = _complete_cards(policy, cards)
    executions = _executions(policy, ledger)
    scoped: dict[CellKey, dict[Card, list[Stratum]]] = defaultdict(
        lambda: {n: [] for n in CARDS}
    )
    for card in completed:
        for row in card.strata:
            scoped[_key(row.cell)][card.card].append(row)
    cells = []
    for a, b in product(policy.axes_a, policy.axes_b):
        key = (a, b)
        rows = scoped[key]
        cells.append(
            EnvelopeCell(
                cell=Cell(axis_a=a, axis_b=b),
                claim=_claim(
                    policy, rows, executions.get(key), gates_passed.get(key, False)
                ),
                strata=[r for n in CARDS for r in rows[n]],
            )
        )
    return CapabilityEnvelope(
        format="devbench.qualified-capability-envelope/1",
        mode=policy.mode,
        policy_sha256=policy_sha256,
        scorecards=completed,
        cells=cells,
        burden=_burden(policy, ledger, account),
        protocol_gates=gate_results,
        clinical_release_allowed=False,
        clinically_validated_L4=False,
    )


def _text(value: Any) -> str:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    # Keep free-text reasons, IDs and metrics inside their own table cells.
    return (
        "<code>"
        + html.escape(value)
        .replace("|", "&#124;")
        .replace("\n", "&#10;")
        .replace("\r", "&#13;")
        + "</code>"
    )


def _table(headers: tuple[str, ...], rows: Iterable[Iterable[Any]]) -> list[str]:
    return [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
        *("| " + " | ".join(map(_text, row)) + " |" for row in rows),
        "",
    ]


def render_dossier(envelope: CapabilityEnvelope) -> str:
    """Render all prospective cells, separate card metrics and unavailable results."""
    lines = [
        "# RNA research capability envelope",
        "",
        f"Evaluation mode {_text(envelope.mode)}. "
        + f"Frozen policy {_text(envelope.policy_sha256)}.",
        "",
    ]
    if envelope.mode == "software_fixture":
        lines.extend(
            [
                "Synthetic fixtures assess software behavior. Scientific qualification "
                "requires a locked evaluation.",
                "",
            ]
        )
    lines.extend(["## Claims by Axis A and Axis B", ""])
    lines.extend(
        _table(
            ("Axis A", "Axis B", "Highest supported claim"),
            ((row.cell.axis_a, row.cell.axis_b, row.claim) for row in envelope.cells),
        )
    )
    minimum = envelope.protocol_gates.get("reporting_minimum")
    lines.extend(
        [
            "## Frozen protocol gates",
            "",
            f"Minimum reporting studies {_text(minimum)}.",
            "",
        ]
    )
    for group in ("endpoints", "utility_floor"):
        checks = envelope.protocol_gates.get(group)
        if isinstance(checks, list):
            lines.extend(
                _table(
                    (
                        "Gate",
                        "Endpoint",
                        "Arm",
                        "Cells",
                        "Measure",
                        "Observed",
                        "Denominator",
                        "Direction",
                        "Threshold",
                        "Status",
                        "Reason",
                    ),
                    (
                        (
                            r.get("gate_id", group),
                            r.get("endpoint_id", "useful_completion"),
                            r["arm"],
                            r.get("cells", r.get("cell")),
                            r["measure"],
                            r["observed"],
                            r["denominator"],
                            r["direction"],
                            r["threshold"],
                            r["status"],
                            r["reason"],
                        )
                        for r in checks
                        if isinstance(r, dict)
                    ),
                )
            )
    for card in envelope.scorecards:
        lines.extend([f"## Scorecard {card.card} · {CARD_TITLES[card.card]}", ""])
        lines.extend(
            _table(
                ("Axis A", "Axis B", "Stratum", "Status", "Metrics", "Reasons"),
                (
                    (
                        r.cell.axis_a,
                        r.cell.axis_b,
                        r.stratum,
                        r.status,
                        r.metrics,
                        r.reasons,
                    )
                    for r in card.strata
                ),
            )
        )
    lines.extend(
        [
            "## Cost, latency and human burden",
            "",
            "The ledger includes every assigned attempt. Rates use the number of "
            "independently adjudicated useful studies in each arm. A null rate marks "
            "missing usage, unknown usefulness, or a zero denominator.",
            "",
        ]
    )
    arms = envelope.burden["by_arm"]
    if isinstance(arms, dict):
        lines.extend(
            _table(
                ("Arm", "Measure", "Value"),
                (
                    (arm, key, value)
                    for arm, metrics in sorted(arms.items())
                    if isinstance(metrics, dict)
                    for key, value in sorted(metrics.items())
                ),
            )
        )
    lines.extend(
        _table(
            ("Campaign measure", "Value"),
            (
                (key, value)
                for key, value in sorted(envelope.burden.items())
                if key != "by_arm"
            ),
        )
    )
    lines.extend(
        ["Clinical release allowed `false`. Clinically validated L4 `false`.", ""]
    )
    return "\n".join(lines)
