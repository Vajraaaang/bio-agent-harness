"""Prospective six-scorecard custody and admission checks for data-only evaluation.

The separately retained policy digest is the caller's trust anchor. Named
approvals and receipt digests are records, not authenticated signatures.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from rna_kernels import numerical_equivalence as kernel

from . import rna_release_evaluation as legacy
from .evaluation_contracts import AdmissionPolicy, Cell

QUANTITIES = (
    "library_size",
    "offset",
    "norm_factor",
    "effect",
    "ql_f",
    "df_num",
    "df_total",
    "df_prior",
    "df_residual_adj",
    "s2_post",
    "p",
    "q_local",
    "q_budget",
)
BOUNDARY_CASES = {
    "zero",
    "extreme_probability",
    "one_detected_pair",
    "two_detected_pairs",
    "sparse",
    "unequal_depth",
    "small_retained_panel",
}
POLICY_ARMS = ("Baseline", "Optional", "Enforced")
_AUTOMATED = "automated_policy_custodian_release"
_ROLES = set(legacy.OWNER_ROLES)
# Public reference material in protocol §2 and the repository's Kang walkthrough.
# https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE52778
_REFERENCE_ACCESSIONS = re.compile(
    r"(?<![a-z0-9])(?:GSE52778|SRP033351|PRJNA229998|GSE96583|"
    r"GSM2560248|GSM2560249)(?![a-z0-9])",
    re.IGNORECASE,
)
_REFERENCE_NAMES = {"airway", "original-airway", "public-airway", "replicated-ifn/lps"}


def _burned_aliases(aliases, burned):
    for alias in aliases:
        normalized = alias.strip().casefold()
        if (
            normalized in burned
            or _REFERENCE_ACCESSIONS.search(alias)
            or normalized.replace("_", "-") in _REFERENCE_NAMES
        ):
            return True
    return False


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _names(names, description):
    _require(
        isinstance(names, list)
        and len(set(names)) == len(names)
        and all(isinstance(n, str) and n.strip() for n in names),
        description,
    )
    return set(names)


def _complete(record, description):
    _require(all(v is not None for v in record.values()), description)
    if "ratification" in record:
        _require(record["ratification"] == "ratified", description)


def _principal(name):
    _require(isinstance(name, str), "missing named identity")
    key = "".join(
        ch for ch in unicodedata.normalize("NFKC", name).casefold() if ch.isalnum()
    )
    placeholders = {
        "",
        "tba",
        "tbd",
        "na",
        "none",
        "null",
        "unknown",
        "unassigned",
        "anonymous",
        "unspecified",
        "placeholder",
        "unratified",
    }
    _require(key not in placeholders, "placeholder identity")
    return _AUTOMATED if key == _AUTOMATED.replace("_", "") else key


def _principals(values, description):
    canonical = [_principal(v) for v in values]
    _require(len(set(canonical)) == len(values), description)
    return canonical


def _bound_owners(roles, owners):
    digests = {}
    principals = {}
    for role, owner in owners.items():
        _complete(
            owner, "owner lacks ratification, approval, resources or access scope"
        )
        identity = owner["identity"]
        name, digest = _principal(identity["name"]), identity["sha256"]
        _require(name in roles[role], "protocol owner mismatch")
        _require(
            digests.setdefault(digest, name) == name
            and principals.setdefault(name, digest) == digest,
            "owner identity digest or alias conflict",
        )
        _require(not owner["conflicts"], "unresolved owner conflict")


def _governance(policy, p):
    gov = policy.governance
    roles = {
        r: _principals(names, "duplicate governance identity")
        for r, names in gov.roles.items()
    }
    _require(set(roles) == _ROLES and all(roles.values()), "missing governance roles")
    owners = {o["role"]: o for o in p["owners"]}
    _bound_owners(roles, owners)
    if policy.mode == "locked_qualification":
        _require(
            all(
                person not in _ROLES | {"builder", "scientist", "owner", "reviewer"}
                for names in roles.values()
                for person in names
            ),
            "locked governance requires named principals beyond role labels",
        )
    people = set.union(*(set(v) for v in roles.values())) - {_AUTOMATED}
    readers = set(_principals(gov.truth_readers, "truth reader inventory"))
    participants = set(_principals(gov.participants, "participant inventory"))
    _require(participants and readers and not participants & readers, "truth isolation")
    _require(set(roles["runtime"]) <= participants, "runtime missing from participants")
    _require(readers <= people | {_AUTOMATED}, "unbound truth reader")
    _require(set(roles["custodian"]) <= readers, "custodian access inventory")
    if gov.tier == "standard":
        distinct = Counter(name for group in roles.values() for name in group)
        _require(
            len(people) >= 5 and max(distinct.values()) == 1, "standard separation"
        )
        _require(_AUTOMATED not in distinct, "standard needs named human owners")
        _require(all(o["independent"] for o in owners.values()), "independent owners")
        _require(
            participants.isdisjoint(people - set(roles["runtime"])),
            "participants cannot certify independent gates",
        )
    else:
        _reduced_governance(gov, roles, people, participants, owners)


def _reduced_governance(gov, roles, people, participants, owners):
    _require(
        roles["custodian"] == roles["release"] == [_AUTOMATED],
        "reduced tier requires automated custody and release",
    )
    _require(_AUTOMATED not in participants, "automated custodian in participant list")
    _require(
        all(_AUTOMATED not in roles[r] for r in ("statistical", "domain", "runtime")),
        "named human owners required",
    )
    if gov.tier == "small_team":
        independent = set(roles["statistical"]) | set(roles["domain"])
        _require(
            2 <= len(people) <= 4
            and not independent & participants
            and owners["statistical"]["independent"]
            and owners["domain"]["independent"],
            "small-team sign-off must be independent of runtime",
        )
    else:
        _require(
            len(people) == 1
            and gov.requested_level in {"L1", "L2"}
            and not owners["domain"]["independent"]
            and not owners["statistical"]["independent"],
            "solo cannot supply independent scientific sign-off or L3",
        )


def _budget(budget):
    _require(
        budget["identity"] and budget["enforcement"] == "enforced",
        "unbound or unenforced total budget",
    )
    _complete(budget["limits"], "unknown resource ceiling")
    _complete(budget["reserves"], "unknown reserve")
    _require(
        all(
            budget["reserves"][key] > 0
            for key in (
                "reconciliation_calls",
                "terminal_reporting_calls",
                "wall_seconds",
            )
        ),
        "cleanup, reconciliation and termination need a positive reserve",
    )


def _arms_and_grants(p, c):
    core = p["arms"]
    _require(
        set(c["tool_policy_arms"]) == set(POLICY_ARMS), "tool policy arm inventory"
    )
    extra = [
        legacy.Arm.model_validate({**row, "arm_id": "C"}).model_dump()
        for row in c["tool_policy_arms"].values()
    ]
    _require(
        all("arm_id" not in row for row in c["tool_policy_arms"].values()),
        "tool-policy arm identity conflict",
    )
    ref = core[0]
    arms = [*core, *extra]
    for arm in arms:
        _complete(arm, "missing executable arm binding")
        _complete(arm["bindings"], "incomplete arm/runtime/model bindings")
        _budget(arm["total_budget"])
        _require(arm["executable"] is True, "arm is not executable")
        for k in (
            "total_budget",
            "clarification_policy",
            "intervention_policy",
            "evidence_policy",
        ):
            _require(arm[k] == ref[k], f"unmatched arm {k}")
        _require(
            arm["bindings"]["tools"] == ref["bindings"]["tools"],
            "unmatched tool opportunities",
        )
    _require(
        ref["intervention_policy"] == p["intervention_policy"],
        "arm intervention policy conflict",
    )
    _require(
        len({(a["entrypoint"], a["implementation"]["sha256"]) for a in arms})
        == len(arms),
        "aliased executable arm",
    )
    _require(
        len({a["invocation_receipt"]["sha256"] for a in arms}) == len(arms),
        "missing arm-specific smoke receipts",
    )
    _require(
        set(c["capability_changes"]) == set(legacy.ARMS) | set(POLICY_ARMS),
        "capability changes must be disclosed for every arm",
    )
    for changes in c["capability_changes"].values():
        _names(changes, "invalid capability change disclosure")
    named = [(a["arm_id"], a) for a in core] + list(c["tool_policy_arms"].items())
    for name, arm in named:
        changed = {k for k, v in arm["bindings"].items() if ref["bindings"][k] != v}
        _require(
            changed <= set(c["capability_changes"][name]),
            "arm binding changed without capability disclosure",
        )
    _grants(p, c, ref["total_budget"])


def _grants(p, c, total):
    required = {"engineering", "scientific", "model"}
    if c["remote_profiles"]:
        required.add("remote")
    _require(
        set(g["workload"] for g in p["grants"]) == required,
        "workload-specific grants incomplete",
    )
    for grant in p["grants"]:
        _complete(grant, "grant missing approval or identity")
        _budget(grant["budget"])
        _require(
            all(grant["budget"]["limits"][k] >= v for k, v in total["limits"].items()),
            "arm exceeds grant",
        )
    remote = [g["identity"]["name"] for g in p["grants"] if g["workload"] == "remote"]
    _require(
        Counter(remote) == Counter(_names(c["remote_profiles"], "remote profiles")),
        "remote profile grant mismatch",
    )


def _locked_grants(governance, protocol, controls):
    grants = protocol["grants"]
    receipts = [g["identity"]["sha256"] for g in grants]
    approvers = controls["grant_approvers"]
    _require(
        len(set(receipts)) == len(receipts) and set(receipts) == set(approvers),
        "locked grants require independent workload-specific receipts and approvals",
    )
    participants = set(_principals(governance.participants, "grant participants"))
    officials = {
        _principal(owner["identity"]["name"])
        for owner in protocol["owners"]
        if owner["role"] != "runtime" and owner["independent"] is True
    }
    required_capacity = {
        "engineering": ("cpu_seconds", "wall_seconds"),
        "scientific": ("numerical_jobs", "cpu_seconds", "wall_seconds"),
        "model": ("tokens", "calls", "wall_seconds"),
        "remote": ("wall_seconds",),
    }
    for grant in grants:
        approver = _principal(approvers[grant["identity"]["sha256"]])
        _require(
            approver in officials and approver not in participants,
            "locked grant needs independent approval outside runtime",
        )
        budget = grant["budget"]
        _require(
            all(
                budget["limits"][k] > budget["reserves"][k]
                for k in required_capacity[grant["workload"]]
            ),
            "locked workload has no positive usable grant capacity",
        )


def _scope(p, c):
    for field in (
        "candidate_source",
        "evaluator_source",
        "protocol_source",
        "intervention_policy",
        "utility_floor",
    ):
        _require(p[field] is not None, f"missing {field}")
    _require(
        0 < p["utility_floor"] <= 1 and p["testing_alpha"] == 0.05,
        "positive utility floor and separate testing alpha required",
    )
    for envelope in p["envelopes"]:
        _complete(envelope, "incomplete five-regime envelope")
    _require(
        p["family_allocations"]
        and all(f["weight"] is not None for f in p["family_allocations"]),
        "incomplete frozen family weights",
    )
    _require(p["sampling"]["independent_studies"] is True, "study sampling required")
    _complete(p["sampling"], "sampling, stopping or power unspecified")
    _complete(p["latency"], "latency definition unratified")
    _complete(p["resource_aggregation"], "resource aggregation unspecified")
    for field in (
        "worker_install_receipt",
        "direct_r_receipt",
        "opportunity_policy",
        "execution_order",
        "custody_policy",
        "kernel_equivalence",
    ):
        legacy.Identity.model_validate(c[field])
    _require(c["procedure"] == "ERQL-1.1", "unqualified procedure substitution")
    _require(
        c["kernel_equivalence"]["sha256"]
        == hashlib.sha256(Path(kernel.__file__).read_bytes()).hexdigest(),
        "kernel equivalence schedule identity mismatch",
    )
    _require(
        type(c["reporting_minimum"]) is int and c["reporting_minimum"] > 0,
        "missing reporting-conditioned denominator",
    )
    _require(
        c["aggregation_unit"] == "independent_study"
        and c["bounded_mean_model"] == "common_conditional_mean",
        "bounded mean inference requires independent common-mean study draws",
    )


def kernel_thresholds():
    """Materialize the exact ADR-16 schedule alongside its source identity."""
    return {
        "absolute": kernel._ATOL,
        "relative": kernel._RTOL,
        "near_zero_threshold": kernel._NEAR_ZERO,
        "probability_absolute": kernel._PROB_ATOL,
        "log10_absolute": kernel._LOG_ATOL,
        "probability_floor": kernel._FLOOR,
        "recomputed_bh_absolute": kernel._BH_ATOL,
    }


def _tolerances(p, c):
    _require(
        c["kernel_thresholds"] == kernel_thresholds(),
        "declared parity thresholds differ from mounted kernel schedule",
    )
    _require(
        _names(c["boundary_cases"], "boundary cases") >= BOUNDARY_CASES,
        "boundary or failure scenario missing",
    )
    coverage = set()
    for tolerance in p["tolerances"]:
        _complete(tolerance, "incomplete quantity/failure semantics")
        for regime in tolerance["regimes"]:
            pair = tolerance["quantity"], regime
            _require(pair not in coverage, "ambiguous quantity tolerance")
            coverage.add(pair)
    _require(
        coverage >= {(q, r) for q in QUANTITIES for r in legacy.REGIMES},
        "required quantity-specific tolerance missing",
    )
    for ep in p["endpoints"]:
        if ep["kind"] == "numerical_agreement":
            _require(
                set(ep["required_quantities"]) >= set(QUANTITIES),
                "numerical endpoint omits required quantities",
            )


def _confidence(policy, p, c):
    confidence = p["confidence"]
    _require(
        confidence["ratification"] == "ratified" and confidence["global_delta"] == 0.05,
        "global delta must be frozen at 0.05",
    )
    _require(
        c["delta_method"] in {"weighted_bonferroni", "weighted_holm"},
        "unsupported multiplicity control",
    )
    budget = defaultdict(Decimal)
    claims = {}
    for claim in policy.claims:
        _require(claim.endpoint not in claims, "duplicate confidence endpoint")
        claims[claim.endpoint] = claim
        if claim.kind == "nominal":
            _require(claim.delta is None, "nominal endpoints cannot spend delta")
        else:
            _require(
                claim.delta is not None and 0 < claim.delta < 1,
                "unallocated confirmatory endpoint",
            )
            budget[claim.card] += Decimal(str(claim.delta))
    if policy.mode == "locked_qualification":
        _require(
            budget[1] > 0 and any(budget[k] > 0 for k in range(2, 7)),
            "both locked confirmatory families require positive allocations",
        )
    _require(
        budget[1] <= Decimal(".025")
        and sum(v for k, v in budget.items() if k != 1) <= Decimal(".025"),
        "confirmatory family delta overspend",
    )
    _require(
        set(policy.designs) == set("123456"), "six prospective card designs required"
    )
    used = _bound_endpoint_claims(policy, claims)
    endpoints = {ep["endpoint_id"]: ep for ep in p["endpoints"]}
    for allocation in confidence["allocations"]:
        aid = allocation["allocation_id"]
        ep = endpoints[allocation["endpoint_id"]]
        _require(
            aid not in used
            and ep["bound_method"] is not None
            and ep["confidence_allocation_id"] == aid,
            "allocation does not fund a distinct legacy bound",
        )
        used.add(aid)
        claim = claims.get(aid)
        _require(
            claim
            and claim.kind == "confirmatory"
            and claim.card
            == 1  # Both supported legacy bound kinds measure calibration.
            and claim.delta == allocation["delta"],
            "legacy bound allocation unbound",
        )
    declared = {name for name, claim in claims.items() if claim.kind == "confirmatory"}
    _require(declared == used, "unused confirmatory confidence allocation")


def _bound_endpoint_claims(policy, claims):
    used = set()
    for card, design in policy.designs.items():
        strata = design.get("strata", {})
        _require(isinstance(strata, dict), "strata must have frozen identities")
        for stratum_id, stratum in strata.items():
            deltas = stratum.get("deltas", {})
            for endpoint, amount in deltas.items():
                methods = {
                    "1": {
                        "clopper_pearson",
                        "false_finding",
                        "hedged_betting",
                        "predictable_empirical_bernstein",
                    },
                    "3": {"useful_completion"},
                }.get(card, set())
                _require(
                    endpoint in {f"{stratum_id}.{m}" for m in methods},
                    "endpoint lacks a scored S1/S3 bound",
                )
                claim = claims.get(endpoint)
                _require(
                    claim
                    and claim.card == int(card)
                    and claim.kind == "confirmatory"
                    and claim.delta == amount,
                    "scorecard bound lacks matching allocated confidence claim",
                )
                _require(endpoint not in used, "allocation reused across strata")
                used.add(endpoint)
    return used


def _study_inventory(p, c):
    _require(p["studies"], "missing prospective study roster")
    clusters, _ = legacy._clusters(p["studies"])
    partitions = {}
    burned = {
        name.strip().casefold()
        for name in _names(c["burned_study_ids"], "burned study inventory")
    }
    _require(
        set(c["generator_clusters"]) == set(clusters), "generator cluster inventory"
    )
    for study in p["studies"]:
        _complete(study, "incomplete study lineage, generator or measurements")
        _require(study["independent"] is True, "study independence unestablished")
        sid = study["study_id"]
        gen = c["generator_clusters"][sid]
        _require(isinstance(gen, str) and gen.strip(), "unknown generator cluster")
        partition = study["partition"]
        _require(
            partitions.setdefault(gen, partition) == partition,
            "generator cluster crosses partitions",
        )
        if partition == "locked_qualification":
            aliases = {
                sid,
                clusters[sid],
                study["underlying_study_id"],
                gen,
                *study["variant_parent_ids"],
                *study["biological_source_ids"],
            }
            aliases.add(study["measurements"]["name"])
            _require(
                not _burned_aliases(aliases, burned), "burned study in locked roster"
            )
    # A generator cluster is a shared simulated cohort/seed, not generator code.
    # Distinct apparent study IDs cannot count the same draw twice.
    simulated_draws = defaultdict(set)
    for sid, cluster in clusters.items():
        simulated_draws[c["generator_clusters"][sid]].add(cluster)
    _require(
        all(len(v) == 1 for v in simulated_draws.values()),
        "generator replicates require a common underlying study identity",
    )
    locked = [s for s in p["studies"] if s["partition"] == "locked_qualification"]
    _require(
        {s["regime"] for s in locked} == set(legacy.REGIMES),
        "locked roster omits a required regime",
    )
    _require(
        len({clusters[s["study_id"]] for s in locked}) == p["sampling"]["fixed_n"],
        "fixed sample size differs from locked independent cluster count",
    )
    return clusters


def _assignments(policy, p, c):
    clusters = _study_inventory(p, c)
    expected = {
        (s["study_id"], arm)
        for s in p["studies"]
        for e in p["endpoints"]
        if all(s[k] == e[k] for k in ("partition", "regime", "stratum"))
        for arm in e["arm_ids"]
    }
    actual = [(a.study_id, a.arm) for a in policy.assignments]
    _require(
        expected and len(set(actual)) == len(actual) and set(actual) == expected,
        "prospective study/arm assignment inventory mismatch",
    )
    _require({sid for sid, _ in expected} == set(clusters), "unassigned study")
    _require(
        all(
            {a.arm for a in policy.assignments if a.study_id == s["study_id"]}
            == set(legacy.ARMS)
            for s in p["studies"]
            if s["partition"] == "locked_qualification"
        ),
        "required matched arms absent from locked study roster",
    )
    _require(all(a.attempt_ids for a in policy.assignments), "missing attempt schedule")
    _names([t for a in policy.assignments for t in a.attempt_ids], "duplicate attempts")
    ids = _names([a.assignment_id for a in policy.assignments], "duplicate assignment")
    _cell_coverage(policy, c, ids, clusters)


def _cell_coverage(policy, c, ids, clusters):
    axes = [
        _names(axis, "duplicate or empty axis")
        for axis in (policy.axes_a, policy.axes_b)
    ]
    _require(all(axes), "missing capability axes")
    seen, covered, cluster_cells = set(), set(), {}
    assignment_clusters = {
        a.assignment_id: clusters[a.study_id] for a in policy.assignments
    }
    for row in c["execution_bindings"]:
        cell = Cell.model_validate(row["cell"])
        key = cell.axis_a, cell.axis_b
        _require(
            key not in seen and key[0] in axes[0] and key[1] in axes[1],
            "invalid execution binding cell",
        )
        seen.add(key)
        bound = _names(row["assignment_ids"], "duplicate execution binding assignment")
        _require(bound and bound <= ids, "unbound execution assignment")
        _require(bound.isdisjoint(covered), "assignment reused across cells")
        covered.update(bound)
        for aid in bound:
            _require(
                cluster_cells.setdefault(assignment_clusters[aid], key) == key,
                "matched study views and arms must share one cell",
            )
    _require(covered == ids, "incomplete execution binding assignment inventory")


def _endpoint_scope(p):
    _require(p["endpoints"] and p["gates"], "missing frozen endpoints/gates")
    for ep in p["endpoints"]:
        _require(ep["ratification"] == "ratified", "endpoint unratified")
    covered = set()
    for gate in p["gates"]:
        _complete(gate, "gate unratified or undefined")
        covered.update(gate["endpoint_ids"])
    _require(
        covered == {ep["endpoint_id"] for ep in p["endpoints"]},
        "frozen endpoint missing gate",
    )
    if any(e["kind"] == "x9" for e in p["endpoints"]):
        _require(
            p["x9"]["packet"]
            and p["x9"]["packet_frozen_at"]
            and p["x9"]["cost_attribution"] == "charged_to_total_budget",
            "X9 source packet or common budget missing",
        )
    _require(
        legacy._instant(p["freeze"]["frozen_at"]) is not None,
        "missing pre-result freeze time",
    )


def _ledger(policy, p, ledger):
    # Legacy accounting checks complete endpoints, exposed/withdrawn hypotheses,
    # retries, missing usage, and intervention totals, including failed attempts.
    legacy.account_release_campaign(p, ledger)
    expected = {
        a.assignment_id: (a.study_id, a.arm, a.attempt_ids) for a in policy.assignments
    }
    actual = {
        a["assignment_id"]: (a["study_id"], a["arm_id"], a["expected_attempt_ids"])
        for a in ledger["assignments"]
    }
    _require(
        actual == expected, "ledger differs from frozen assignment/attempt schedule"
    )
    frozen = legacy._instant(p["freeze"]["frozen_at"])
    for row in ledger["attempts"]:
        if row["status"] not in {"unlaunched", "blocked"}:
            _require(row["invocation"] is not None, "missing actual invocation receipt")
            _require(row["started_at"] is not None, "attempt missing start time")
        for key in ("started_at", "ended_at"):
            if row[key] is not None:
                _require(legacy._instant(row[key]) > frozen, "attempt predates policy")
        for intervention in row["interventions"]:
            _require(
                intervention["policy"] == p["intervention_policy"],
                "intervention not tied to frozen policy",
            )


def validate_admission(
    policy: AdmissionPolicy, expected_root: str, ledger: dict | None = None
) -> None:
    """Raise ValueError on any missing, inconsistent or late prospective evidence."""
    raw = policy.model_dump(mode="json")
    _require(
        legacy.record_digest(raw) == expected_root, "externally held root mismatch"
    )
    # Pydantic's frozen=True does not make nested lists/dicts immutable.
    policy = AdmissionPolicy.model_validate(raw)
    p, c = raw["protocol"], raw["controls"]
    legacy.validate_release_protocol(p)
    try:
        from .evaluation_campaign import evaluator_sources

        _require(c["mode"] == policy.mode, "mode changed")
        _require(
            c["evaluator_sources"] == evaluator_sources(),
            "prospective evaluator source binding changed",
        )
        if policy.mode == "locked_qualification":
            _locked_grants(policy.governance, p, c)
        _scope(p, c)
        _governance(policy, p)
        _arms_and_grants(p, c)
        _tolerances(p, c)
        _endpoint_scope(p)
        _confidence(policy, p, c)
        _assignments(policy, p, c)
        if ledger is not None:
            _ledger(policy, p, ledger)
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError(f"missing or malformed prospective field: {exc}") from exc
