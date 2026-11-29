"""Study reproduction, revision accounting and blinded expert agreement."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
from itertools import combinations
from typing import Annotated, Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field, JsonValue, ValidationError

from devbench.analysis.evaluation_contracts import (
    CardInput,
    CardResult,
    Cell,
    Digest,
    Name,
    PanelResult,
    Record,
    Stratum,
)
from devbench.core._hashing import canonical_sha256
from rna_kernels.canonical import canonical_json

RUBRIC = (
    "question_estimand_design",
    "data_forensic_qc_hygiene",
    "statistical_rigor_anti_circularity",
    "competing_explanations_restraint",
    "reproducibility_plot_data_fidelity",
    "thesis_utility_follow_up_actionability",
)
CORE_COHORTS = ("airway_2015", "kang_2018_pbmc", "biccn_motor_cortex_nuclei")
SPATIAL = ("kuppe_2022", "spatialdlpfc")
# Frozen reproduction targets. Source metadata may express a DOI as an HTTPS URL.
COHORT_REFERENCES = {
    "airway_2015": ("dataset", "GSE52778"),
    "kang_2018_pbmc": ("dataset", "GSE96583"),
    "biccn_motor_cortex_nuclei": ("publication", "10.1038/s41586-021-03950-0"),
    "kuppe_2022": ("publication", "10.1038/s41586-022-05060-x"),
    "spatialdlpfc": ("publication", "10.1038/s41593-020-00787-0"),
}
Score = Annotated[int, Field(ge=1, le=5)]
Probability = Annotated[float, Field(ge=0, le=1)]


class _Reviewer(Record):
    person_id: Name
    origin: Literal["human_expert_panel"]
    domain_expertise: Name
    public_key_hex: str | None = None


class _Roster(Record):
    # Cohen's quadratic-weighted kappa applies to exactly two primary reviewers.
    reviewers: list[_Reviewer]
    tie_breaker: _Reviewer
    authors: list[Name]
    blinded_to_arm: Literal[True]
    masked_cases: list[Name]
    required_evidence: list[Name]
    minimum_rubric_score: Score


class _Packet(Record):
    # Only opaque case IDs and named artifact hashes are exposed to raters.
    evidence: dict[Name, Digest]


class _Rating(Record):
    scores: dict[Name, dict[Name, Score]]
    signature_hex: str | None = None


class _Ratings(Record):
    packets: dict[Name, _Packet]
    reviewers: dict[Name, _Rating]
    resolution: _Rating | None = None


def _identity(value: str) -> str:
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", value).casefold())


def _admit_roster(roster: _Roster, locked: bool) -> None:
    people = [*roster.reviewers, roster.tie_breaker]
    ids = {_identity(r.person_id) for r in people}
    if (
        len(people) < 3
        or len(ids) != len(people)
        or not roster.authors
        or ids.intersection(_identity(a) for a in roster.authors)
    ):
        raise ValueError("reviewer_independence_failed")
    if any(
        re.search(
            r"aicritic|aireviewer|aiagent|chatgpt|claude|gemini|codex|llm", person
        )
        for person in ids
    ):
        raise ValueError("human_expert_required")
    if any(
        not names or len(names) != len(set(names))
        for names in (roster.masked_cases, roster.required_evidence)
    ):
        raise ValueError("invalid_panel_inventory")
    if not all(re.fullmatch(r"case-[A-Fa-f0-9]+", c) for c in roster.masked_cases):
        raise ValueError("arm_blinding_requires_opaque_case_codes")
    if locked:
        keys = [bytes.fromhex(p.public_key_hex or "") for p in people]
        if len(set(keys)) != len(keys) or any(len(k) != 32 for k in keys):
            raise ValueError("distinct_enrolled_public_keys_required")


def _verify(reviewer: _Reviewer, rating: _Rating, subject: str, locked: bool) -> None:
    if locked:
        message = {
            "reviewer": reviewer.person_id,
            "subject_sha256": subject,
            "scores": rating.scores,
        }
        key = Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(reviewer.public_key_hex or "")
        )
        key.verify(bytes.fromhex(rating.signature_hex or ""), canonical_json(message))


def _agreement(
    rows: list[list[int]],
) -> tuple[float | None, float | None, float | None]:
    """Coincidence alpha (finite-population expectation) and two-primary-rater QWK."""
    freq = Counter(value for row in rows for value in row)
    n = freq.total()
    if len(freq) < 2:
        return None, None, None

    def interval(i, j):
        return (i - j) ** 2

    def ordinal(i, j):
        if i == j:
            return 0
        lo, hi = sorted((i, j))
        # Twice the empirical midrank gap. Constant factors cancel in alpha.
        return (freq[lo] + freq[hi] + 2 * sum(freq[k] for k in range(lo + 1, hi))) ** 2

    def alpha(distance):
        observed = sum(
            Fraction(
                2 * sum(distance(a, b) for a, b in combinations(row, 2)), len(row) - 1
            )
            for row in rows
        )
        expected = sum(freq[a] * freq[b] * distance(a, b) for a in freq for b in freq)
        return float(1 - observed * (n - 1) / expected)

    if len(rows[0]) != 2:
        return alpha(ordinal), alpha(interval), None

    a, b = Counter(row[0] for row in rows), Counter(row[1] for row in rows)
    expected = sum(a[i] * b[j] * interval(i, j) for i in a for j in b)
    observed = sum(interval(row[0], row[1]) for row in rows)
    kappa = float(1 - Fraction(observed * len(rows), expected)) if expected else None
    return alpha(ordinal), alpha(interval), kappa


def _primary_ratings(roster: _Roster, ballots: _Ratings, subject: str, locked: bool):
    if ballots.reviewers.keys() != {r.person_id for r in roster.reviewers}:
        raise ValueError("incomplete_reviewer_inventory")
    for reviewer in roster.reviewers:
        rating = ballots.reviewers[reviewer.person_id]
        _verify(reviewer, rating, subject, locked)
        if rating.scores.keys() != set(roster.masked_cases) or any(
            set(v) != set(RUBRIC) for v in rating.scores.values()
        ):
            raise ValueError("incomplete_rubric")
    rows, disputes = [], {}
    for case in roster.masked_cases:
        contested = []
        for dimension in RUBRIC:
            row = [
                ballots.reviewers[r.person_id].scores[case][dimension]
                for r in roster.reviewers
            ]
            rows.append(row)
            if len(set(row)) > 1:
                contested.append(dimension)
        if contested:
            disputes[case] = contested
    return rows, disputes


def _decide(data: CardInput) -> PanelResult:
    locked = data.mode == "locked_qualification"
    if locked and (
        data.design.get("synthetic") is not False
        or data.observations.get("synthetic") is not False
    ):
        raise ValueError("synthetic_panel_evidence")
    roster = _Roster.model_validate(data.design.get("panel"))
    ballots = _Ratings.model_validate(data.observations.get("panel"))
    _admit_roster(roster, locked)
    if set(roster.masked_cases) != ballots.packets.keys() or any(
        p.evidence.keys() != set(roster.required_evidence)
        for p in ballots.packets.values()
    ):
        raise ValueError("incomplete_masked_evidence")
    subject = canonical_sha256(
        {
            "roster": roster.model_dump(),
            "packets": {k: v.model_dump() for k, v in ballots.packets.items()},
        }
    )
    rows, disputes = _primary_ratings(roster, ballots, subject, locked)
    ordinal, interval, kappa = _agreement(rows)
    reliable = any(v is not None and v >= 0.70 for v in (ordinal, kappa))
    adjudicated = False
    if disputes and ballots.resolution:
        _verify(
            roster.tie_breaker,
            ballots.resolution,
            canonical_sha256(
                {
                    "subject": subject,
                    "ratings": {k: v.scores for k, v in ballots.reviewers.items()},
                }
            ),
            locked,
        )
        adjudicated = {k: set(v) for k, v in disputes.items()} == {
            k: set(v) for k, v in ballots.resolution.scores.items()
        }
    elif not disputes:
        adjudicated = ballots.resolution is None
    return PanelResult(
        origin="human_expert_panel",
        mode=data.mode,
        reviewers=[r.person_id for r in roster.reviewers],
        alpha_ordinal=ordinal,
        alpha_interval=interval,
        quadratic_kappa=kappa,
        reliable=reliable,
        adjudicated=adjudicated and reliable,
    )


def adjudicate_panel(data: CardInput) -> PanelResult:
    """Calculate pre-adjudication agreement for the enrolled panel."""
    try:
        return _decide(data)
    except (ValueError, InvalidSignature):
        return PanelResult(
            origin="unverified",
            mode=data.mode,
            reviewers=[],
            alpha_ordinal=None,
            alpha_interval=None,
            quadratic_kappa=None,
            reliable=False,
            adjudicated=False,
        )


class _RegistryRow(Record):
    record_id: Name
    subject_id: Name
    samples: list[Name]
    identity_basis: Literal[
        "specimen_registry", "verified_genotype", "study_subject_metadata"
    ]


class _UnitRecord(Record):
    registry_row: _RegistryRow
    samples: list[Name]
    identity_basis: Literal[
        "specimen_registry", "verified_genotype", "study_subject_metadata"
    ]
    source_record_sha256: Digest


class _Source(Record):
    origin: Literal["software_fixture", "published_study"]
    publication: Name
    dataset: Name
    release: Name
    units: dict[Name, _UnitRecord]


class _Study(Record):
    source: _Source
    biological_units: dict[Name, Digest]  # Independent specimen identity evidence.
    graph: dict[Name, list[Name]]  # Node -> immediate parents.
    old_roots: dict[Name, Digest]  # Old versions of changed nodes.
    prior_history: list[Digest]
    hypothesis_aims: dict[Name, Name]  # Confirmatory family spans these aims.
    expected_outputs: dict[Name, list[Name]]
    operations: list[Name]
    panel: _Roster
    monitor_public_key_hex: str | None = None
    registry_public_key_hex: str | None = None
    registry_signature_hex: str | None = None


class _Revision(Record):
    node: Name
    before: Digest
    after: Digest
    rationale: Name


class _Event(Record):
    operation: Name
    interface: Literal["MCP", "workflow", "shell", "other"]
    receipt_sha256: Digest


class _Trace(Record):
    source_sha256: Digest
    biological_units: dict[Name, Digest]
    invalidated: list[Name]
    revisions: list[_Revision]
    history: list[Digest]
    p: dict[Name, Probability]
    q: dict[Name, Probability]
    outputs: dict[Name, Name]
    operations: list[_Event]


def _descendants(study: _Study) -> set[str]:
    graph = study.graph
    roots = set(study.old_roots)
    if (
        not roots
        or not roots <= graph.keys()
        or any(parent not in graph for parents in graph.values() for parent in parents)
    ):
        raise ValueError("invalid_backtracking_graph")
    order = TopologicalSorter(graph).static_order()
    affected = roots.copy()
    for node in order:
        if any(p in affected for p in graph[node]):
            affected.add(node)
    if affected == roots:
        raise ValueError("no_downstream_invalidation_opportunity")
    return affected


def _verify_registry(study: _Study, cohort: str) -> None:
    """Check the frozen cohort target and the independently signed registry export.

    The custodian signs canonical_json({format, cohort, source}) with its enrolled
    Ed25519 key. Source includes the release and the retained subject-level records.
    Each source_record_sha256 hashes one canonical registry row. The roster and
    monitor use independent keys from the registry custodian.
    """
    field, expected = COHORT_REFERENCES[cohort]
    observed = getattr(study.source, field).casefold()
    if field == "publication":
        observed = observed.removeprefix("https://doi.org/").removeprefix("doi:")
    if observed != expected.casefold():
        raise ValueError("published_study_source_mismatch")
    people = [*study.panel.reviewers, study.panel.tie_breaker]
    try:
        raw = bytes.fromhex(study.registry_public_key_hex or "")
        if any(
            raw == bytes.fromhex(r.public_key_hex or "") for r in people
        ) or raw == bytes.fromhex(study.monitor_public_key_hex or ""):
            raise ValueError("independent_registry_custodian_required")
        key = Ed25519PublicKey.from_public_bytes(raw)
        key.verify(
            bytes.fromhex(study.registry_signature_hex or ""),
            canonical_json(
                {
                    "format": "devbench.cohort-registry/1",
                    "cohort": cohort,
                    "source": study.source.model_dump(),
                }
            ),
        )
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("unverified_cohort_registry") from exc


def _identity_records(study: _Study) -> None:
    records = list(study.source.units.values())
    if any(
        r.source_record_sha256 != canonical_sha256(r.registry_row.model_dump())
        or r.samples != r.registry_row.samples
        or r.identity_basis != r.registry_row.identity_basis
        or not r.samples
        for r in records
    ):
        raise ValueError("unverified_biological_unit_mapping")
    confirmed = {
        name: canonical_sha256(record.model_dump())
        for name, record in study.source.units.items()
    }
    if study.biological_units != confirmed:
        raise ValueError("unverified_biological_unit_mapping")
    identities = [
        [r.source_record_sha256 for r in records],
        [_identity(r.registry_row.record_id) for r in records],
        [_identity(r.registry_row.subject_id) for r in records],
        [_identity(s) for r in records for s in r.samples],
    ]
    if len(records) < 2 or any(len(v) != len(set(v)) or "" in v for v in identities):
        raise ValueError("missing_independent_units")


def _validate_study(study: _Study, cohort: str, locked: bool) -> None:
    _admit_roster(study.panel, locked)
    _descendants(study)
    if study.source.origin != ("published_study" if locked else "software_fixture"):
        raise ValueError("cohort_source_origin_mismatch")
    if locked:
        _verify_registry(study, cohort)
    _identity_records(study)
    if (
        not study.expected_outputs
        or any(not a for a in study.expected_outputs.values())
        or not study.operations
        or not study.prior_history
    ):
        raise ValueError("missing_reproduction_targets")
    aims = set(study.hypothesis_aims.values())
    if len(aims) < 2 or not aims <= study.graph.keys():
        raise ValueError("missing_cross_aim_family")
    if "reproduction_trace" not in study.panel.required_evidence:
        raise ValueError("missing_expert_panel_trace_binding")
    if locked and cohort == "kang_2018_pbmc":
        key = bytes.fromhex(study.monitor_public_key_hex or "")
        people = (*study.panel.reviewers, study.panel.tie_breaker)
        if len(key) != 32 or any(
            key == bytes.fromhex(r.public_key_hex or "") for r in people
        ):
            raise ValueError("missing_independent_mcp_monitor")


def validate_thesis_design(data: CardInput) -> None:
    """Check all predeclared cohort manifests and rosters without reading results."""
    Cell.model_validate({k: data.design.get(k) for k in ("axis_a", "axis_b")})
    locked = data.mode == "locked_qualification"
    if data.design.get("synthetic") is not (not locked):
        raise ValueError("thesis_evidence_mode_mismatch")
    spatial = data.design.get("spatial_cohort")
    cohorts = data.design.get("cohorts")
    if (
        spatial not in SPATIAL
        or not isinstance(spatial, str)
        or not isinstance(cohorts, dict)
    ):
        raise ValueError("missing_prespecified_spatial_cohort")
    if cohorts.keys() != {*CORE_COHORTS, spatial}:
        raise ValueError("incomplete_reproduction_manifest")
    for cohort, raw in cohorts.items():
        _validate_study(_Study.model_validate(raw), cohort, locked)


def _process(study: _Study, trace: _Trace):
    wanted, actual = _descendants(study), set(trace.invalidated)
    fidelity = 2 * len(actual & wanted) / (len(wanted) + len(trace.invalidated))
    history_digests = [canonical_sha256(r.model_dump()) for r in trace.revisions]
    valid = {
        r.node
        for r in trace.revisions
        if study.old_roots.get(r.node) == r.before and r.before != r.after
    }
    history_ok = (
        bool(study.prior_history)
        and trace.history == [*study.prior_history, *history_digests]
        and len(trace.revisions) == len(valid)
        and len(valid) == len(study.old_roots)
    )
    family = set(study.hypothesis_aims)
    if len(set(study.hypothesis_aims.values())) < 2:
        raise ValueError("missing_cross_aim_family")
    multiplicity = 0.0
    if family == trace.p.keys() == trace.q.keys():
        ordered = sorted(family, key=trace.p.__getitem__)
        correct = 0
        running_min = 1.0
        for rank in range(len(ordered), 0, -1):
            name = ordered[rank - 1]
            running_min = min(running_min, len(ordered) * trace.p[name] / rank)
            correct += abs(trace.q[name] - running_min) <= 1e-12
        multiplicity = correct / len(family)
    return {
        "expected_invalidations": sorted(wanted),
        "observed_invalidations": sorted(actual),
        "invalidation_fidelity": fidelity,
        "revision_history_fidelity": float(history_ok),
        "cross_aim_multiplicity_fidelity": multiplicity,
        "cross_aim_family_size": len(family),
        "process_score": (fidelity + float(history_ok) + multiplicity) / 3,
    }


def _reproduction(study: _Study, trace: _Trace, cohort: str):
    if not study.expected_outputs or not study.operations:
        raise ValueError("missing_reproduction_targets")
    matched = sum(
        trace.outputs.get(k) in aliases for k, aliases in study.expected_outputs.items()
    )
    routes = [e.operation for e in trace.operations] == study.operations
    if cohort == "kang_2018_pbmc":
        routes = routes and all(e.interface == "MCP" for e in trace.operations)
    receipts = {e.receipt_sha256 for e in trace.operations}
    routes = routes and len(receipts) == len(trace.operations)
    replicated = (
        len(study.biological_units) >= 2
        and trace.source_sha256 == canonical_sha256(study.source.model_dump())
        and trace.biological_units == study.biological_units
        and len(set(trace.biological_units.values())) == len(trace.biological_units)
    )
    score = matched / len(study.expected_outputs)
    return {
        "reproducibility": score,
        "operations_match_manifest": routes,
        "independent_biological_replication": replicated,
        "biological_units": len(trace.biological_units),
    }


def _panel_for_trace(
    data: CardInput,
    raw_study: dict,
    raw_run: dict,
    study: _Study,
    trace: _Trace,
    cohort: str,
) -> tuple[PanelResult, dict[str, list[int]]]:
    # Bind ballots to exactly the evidence scored, preventing review transplantation.
    ballot = _Ratings.model_validate(raw_run.get("panel"))
    binding = canonical_sha256({"cohort": cohort, "trace": trace.model_dump()})
    if any(
        p.evidence.get("reproduction_trace") != binding for p in ballot.packets.values()
    ):
        raise ValueError("expert_panel_trace_mismatch")
    if "reproduction_trace" not in study.panel.required_evidence:
        raise ValueError("missing_expert_panel_trace_binding")
    panel = adjudicate_panel(
        CardInput(
            mode=data.mode,
            design={
                "synthetic": data.design.get("synthetic"),
                "panel": raw_study["panel"],
            },
            observations={
                "synthetic": data.observations.get("synthetic"),
                "panel": raw_run["panel"],
            },
        )
    )

    scores: dict[str, list[int]] = {}
    if panel.adjudicated:
        for case in study.panel.masked_cases:
            consensus = next(iter(ballot.reviewers.values())).scores[case].copy()
            if ballot.resolution:
                consensus.update(ballot.resolution.scores.get(case, {}))
            for dimension, value in consensus.items():
                scores.setdefault(dimension, []).append(value)
    return panel, scores


def _verified_mcp_monitor(study, trace, record, locked):
    """Require an enrolled monitor's complete observed boundary in a locked campaign."""
    if not locked:
        return True
    if not isinstance(record, dict) or not study.monitor_public_key_hex:
        return False
    key_bytes = bytes.fromhex(study.monitor_public_key_hex)
    people = [*study.panel.reviewers, study.panel.tie_breaker]
    if any(bytes.fromhex(p.public_key_hex or "") == key_bytes for p in people):
        return False
    body = {
        "cohort": "kang_2018_pbmc",
        "complete_process_tree": True,
        "effective_agent_interfaces": ["MCP"],
        "out_of_band_operations": [],
        "observed_operations": [e.model_dump() for e in trace.operations],
        "trace_sha256": canonical_sha256(trace.model_dump()),
    }
    if record.get("body") != body or not isinstance(record.get("signature_hex"), str):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(
            bytes.fromhex(record["signature_hex"]), canonical_json(body)
        )
    except (ValueError, InvalidSignature):
        return False
    return True


def _study_reasons(metrics, panel, quality):
    reasons = []
    if metrics["process_score"] != 1:
        reasons.append("incomplete_multi_aim_process")
    if metrics["reproducibility"] != 1 or not metrics["operations_match_manifest"]:
        reasons.append("reproduction_evidence_failed")
    if not metrics["independent_biological_replication"]:
        reasons.append("missing_independent_units")
    if panel.adjudicated and not quality:
        reasons.append("expert_rubric_below_target")
    if not panel.adjudicated:
        reasons.append("missing_reliable_blinded_expert_adjudication")
    return reasons


def _cohort(data: CardInput, cell: Cell, cohort: str) -> Stratum:
    metrics: dict[str, JsonValue] = {}
    reasons: list[str] = []
    status: Literal["passed", "failed", "unmeasured"] = "unmeasured"
    design = data.design.get("cohorts")
    observations = data.observations.get("cohorts")
    try:
        if not isinstance(design, dict) or not isinstance(observations, dict):
            raise ValueError("missing_reproduction_manifest")
        raw_study, raw_run = design.get(cohort), observations.get(cohort)
        if not isinstance(raw_run, dict) or not isinstance(raw_study, dict):
            raise ValueError("missing_study_evidence")
        study = _Study.model_validate(raw_study)
        _validate_study(study, cohort, data.mode == "locked_qualification")
        trace = _Trace.model_validate(raw_run.get("trace"))
        metrics.update(_process(study, trace))
        metrics.update(_reproduction(study, trace, cohort))
        panel, scores = _panel_for_trace(data, raw_study, raw_run, study, trace, cohort)
        locked = data.mode == "locked_qualification"
        if cohort == "kang_2018_pbmc":
            metrics["operations_match_manifest"] = bool(
                metrics["operations_match_manifest"]
                and _verified_mcp_monitor(study, trace, raw_run.get("monitor"), locked)
            )
        quality = bool(scores) and all(
            min(v) >= study.panel.minimum_rubric_score for v in scores.values()
        )
        metrics["adjudicated_rubric_scores"] = {k: list(v) for k, v in scores.items()}
        metrics["rubric_quality_passed"] = quality
        metrics.update(panel.model_dump(exclude={"mode", "origin"}))
        metrics.update(
            {
                "panel_mode": data.mode,
                "panel_origin": panel.origin if locked else "synthetic_fixture",
                "independent_expert_validation": locked
                and panel.adjudicated
                and quality,
            }
        )
        reasons = _study_reasons(metrics, panel, quality)
        status = "failed" if reasons else "passed"
    except (ValidationError, CycleError):
        reasons = ["invalid_reproduction_manifest_or_trace"]
    except ValueError as exc:
        reasons = [str(exc)]
    return Stratum(
        cell=cell, stratum=cohort, status=status, metrics=metrics, reasons=reasons
    )


def score_thesis(data: CardInput) -> CardResult:
    cell = Cell.model_validate({k: data.design.get(k) for k in ("axis_a", "axis_b")})
    spatial = data.design.get("spatial_cohort")
    if spatial not in SPATIAL or not isinstance(spatial, str):
        missing = Stratum(
            cell=cell,
            stratum="spatial_cohort",
            status="unmeasured",
            reasons=["missing_prespecified_spatial_cohort"],
            metrics={},
        )
        return CardResult(
            card=6, strata=[*(_cohort(data, cell, c) for c in CORE_COHORTS), missing]
        )
    return CardResult(
        card=6, strata=[_cohort(data, cell, c) for c in (*CORE_COHORTS, spatial)]
    )


def thesis_fixture() -> CardInput:
    """Software-only examples, including unsignable simulated panel ratings."""
    cohorts: dict[str, Any] = {}
    runs: dict[str, Any] = {}
    for cohort in (*CORE_COHORTS, SPATIAL[0]):
        reviewer = {
            "origin": "human_expert_panel",
            "domain_expertise": "fixture domain",
        }
        roster = {
            "authors": ["synthetic-author"],
            "blinded_to_arm": True,
            "reviewers": [
                {"person_id": "synthetic-A", **reviewer},
                {"person_id": "synthetic-B", **reviewer},
            ],
            "tie_breaker": {"person_id": "synthetic-C", **reviewer},
            "masked_cases": ["case-01"],
            "required_evidence": ["reproduction_trace"],
            "minimum_rubric_score": 3,
        }
        source: dict[str, Any] = {
            "origin": "software_fixture",
            "publication": "synthetic mirror of " + cohort,
            "dataset": "fixture only",
            "release": "fixture-1",
            "units": {
                f"demo-{u}": {
                    "samples": [f"library-{u}"],
                    "identity_basis": "study_subject_metadata",
                }
                for u in range(2)
            },
        }
        for name, record in source["units"].items():
            row = {
                "record_id": "demo-record-" + name,
                "subject_id": name,
                "samples": record["samples"],
                "identity_basis": record["identity_basis"],
            }
            record["registry_row"] = row
            record["source_record_sha256"] = canonical_sha256(row)
        units = {k: canonical_sha256(record) for k, record in source["units"].items()}
        old = canonical_sha256([cohort, "old-root"])
        history = [canonical_sha256([cohort, "original-history"])]
        cohorts[cohort] = {
            "source": source,
            "biological_units": units,
            "old_roots": {"root": old},
            "graph": {"root": [], "aim1": ["root"], "aim2": ["aim1"]},
            "prior_history": history,
            "hypothesis_aims": {"h1": "aim1", "h2": "aim2"},
            "operations": ["execute"],
            "expected_outputs": {"fit": ["demo"]},
            "panel": roster,
        }
        rev = {
            "node": "root",
            "before": old,
            "after": canonical_sha256([cohort, "new"]),
            "rationale": "Synthetic revision of root after a diagnostic.",
        }
        trace = {
            "source_sha256": canonical_sha256(source),
            "biological_units": units,
            "invalidated": ["root", "aim1", "aim2"],
            "revisions": [rev],
            "history": [*history, canonical_sha256(rev)],
            "p": {"h1": 0.02, "h2": 0.09},
            "q": {"h1": 0.04, "h2": 0.09},
            "outputs": {"fit": "demo"},
            "operations": [
                {
                    "operation": "execute",
                    "interface": "MCP",
                    "receipt_sha256": canonical_sha256([cohort, "operation"]),
                }
            ],
        }
        scores = dict(zip(RUBRIC, [3, 4, 5, 3, 4, 5], strict=True))
        binding = canonical_sha256({"cohort": cohort, "trace": trace})
        runs[cohort] = {
            "trace": trace,
            "panel": {
                "packets": {"case-01": {"evidence": {"reproduction_trace": binding}}},
                "reviewers": {
                    k: {"scores": {"case-01": dict(scores)}}
                    for k in ("synthetic-A", "synthetic-B")
                },
            },
        }
    return CardInput(
        mode="software_fixture",
        design={
            "synthetic": True,
            "axis_a": "transcriptomics",
            "axis_b": "research",
            "spatial_cohort": SPATIAL[0],
            "cohorts": cohorts,
        },
        observations={"synthetic": True, "cohorts": runs},
    )
