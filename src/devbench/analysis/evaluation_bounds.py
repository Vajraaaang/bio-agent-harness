"""Study-level bounds for prospectively ordered, independent common-mean draws.

The continuous bounds use Waudby-Smith & Ramdas, JRSS B (2024),
https://doi.org/10.1093/jrsssb/qkad009, Theorems 2–3 and Remarks 1 and 3.
The fixed horizon, observation order, and method must be chosen before outcomes.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from math import isfinite, log
from statistics import fmean

import numpy as np
from scipy.stats import beta, binomtest, wilcoxon

from . import rna_release_evaluation as legacy
from .evaluation_contracts import AdmissionPolicy, Bound, DeltaClaim


def _probability(delta: float) -> None:
    if type(delta) not in (float, int) or not 0 < delta < 1:
        raise ValueError("confidence error must be strictly between zero and one")


def _cp_upper(k: int, n: int, delta: float) -> float:
    return 1.0 if k == n else float(beta.isf(delta, k + 1, n - k))


def _predictable_inputs(x):
    # Eq. 15 uses the *current* regularized mean in variance estimation.
    # Eq. 13 uses the *previous* regularized mean in the EB penalty.
    t = np.arange(1, len(x) + 1)
    means = (0.5 + np.cumsum(x)) / (1 + t)
    variances = (0.25 + np.cumsum((x - means) ** 2)) / (1 + t)
    return np.r_[0.5, means[:-1]], np.r_[0.25, variances[:-1]]


def _continuous(x, delta):
    mean_prev, var_prev = _predictable_inputs(x)
    # theta=c=1/2: each side of the hedged maximum receives half of alpha.
    log_threshold = log(2.0) - log(delta)
    bets = np.sqrt(2 * log_threshold / (len(x) * var_prev))
    lam = np.minimum(bets, 0.5)
    penalty = (-np.log1p(-lam) - lam) * (x - mean_prev) ** 2
    eb = np.min((np.cumsum(lam * x + penalty) + log_threshold) / np.cumsum(lam))

    def crossed(m):
        # Upper endpoint inverts the negative-bet component of eq. 26.
        # Each log factor and hence its maximum partial sum increases with m.
        negative = bets if m == 1 else np.minimum(bets, 0.5 / (1 - m))
        return np.max(np.cumsum(np.log1p(negative * (m - x)))) >= log_threshold

    lo, hi = 0.0, 1.0
    if crossed(hi):
        for _ in range(54):
            mid = (lo + hi) / 2
            if crossed(mid):
                hi = mid
            else:
                lo = mid
    return [("hedged_betting", hi), ("predictable_empirical_bernstein", min(1.0, eb))]


def upper_bounds(values: Sequence[float], *, binary: bool, delta: float) -> list[Bound]:
    """Return upper limits. Choosing the smaller continuous limit needs a split.

    An upper endpoint below the final arithmetic mean is conservatively widened
    to that mean, including paths with an empty running intersection.
    Requiring both upper limits to clear a gate is conservative. Each value
    must already represent one independent study, in its frozen order.
    """
    _probability(delta)
    if type(binary) is not bool or not 1 <= len(values) <= 100_000:
        raise ValueError("at least one and at most 100000 study draws required")
    if any(type(v) not in (bool, float, int) or not 0 <= v <= 1 for v in values):
        raise ValueError("study observations must be finite and in [0,1]")
    n, mean = len(values), fmean(values)
    if binary:
        if any(v not in (0, 1) for v in values):
            raise ValueError("binary endpoint requires binary observations")
        limits = [("clopper_pearson", _cp_upper(int(sum(values)), n, delta))]
    else:
        limits = _continuous(np.asarray(values, dtype=float), delta)
    return [
        Bound(method=name, n=n, mean=mean, upper=max(mean, float(upper)), delta=delta)
        for name, upper in limits
    ]


def _paired_differences(first, second, *, binary):
    """Inputs keyed by independent study cluster; no dropping unmatched pairs."""
    if not first or set(first) != set(second):
        raise ValueError("identical nonempty study cluster inventories required")
    diff = []
    for key in sorted(first):
        a, b = first[key], second[key]
        if any(type(v) not in (int, float, bool) or not isfinite(v) for v in (a, b)):
            raise ValueError("paired observations must be finite study summaries")
        if binary and (a not in (0, 1) or b not in (0, 1)):
            raise ValueError("McNemar requires one binary result per study and arm")
        diff.append(float(a) - float(b))
    return np.array(diff)


def paired_mcnemar(
    first: Mapping[str, float], second: Mapping[str, float], *, delta: float
) -> dict:
    """Exact conditional McNemar, plus conservative matched risk-difference CI.

    The discordant cell proportions have binomial marginals. Bonferroni
    two-sided CP intervals give simultaneous coverage of both and hence of
    their difference (first arm minus second), even with zero discordances.
    """
    _probability(delta)
    d = _paired_differences(first, second, binary=True)
    wins, losses, n = int(sum(d == 1)), int(sum(d == -1)), len(d)
    total = wins + losses
    p = float(binomtest(wins, total, 0.5).pvalue) if total else 1.0

    def cp(k):
        lower = 0.0 if k == 0 else float(beta.ppf(delta / 4, k, n - k + 1))
        return lower, _cp_upper(k, n, delta / 4)

    wl, wu = cp(wins)
    ll, lu = cp(losses)
    return {
        "method": "exact_mcnemar",
        "n": n,
        "discordant": [wins, losses],
        "p_value": p,
        "risk_difference": float(np.mean(d)),
        "interval": [wl - lu, wu - ll],
        "interval_method": "bonferroni_discordant_cell_clopper_pearson",
        "delta": delta,
    }


def _hodges_lehmann(d):
    # Walsh averages including the diagonal; one value per study pair (i<=j).
    i, j = np.triu_indices(len(d))
    return float(np.median(d[i] / 2 + d[j] / 2))


def paired_wilcoxon(
    first: Mapping[str, float],
    second: Mapping[str, float],
    *,
    delta: float,
    seed: int,
    resamples: int = 2000,
) -> dict:
    """Signed-rank test and Walsh pseudomedian with a paired-study bootstrap.

    The signed-rank null assumes symmetric paired differences. The percentile
    bootstrap interval is approximate. The random seed and B are prospective.
    """
    _probability(delta)
    d = _paired_differences(first, second, binary=False)
    if not 2 <= len(d) <= 2048 or type(resamples) is not int or not 2 <= resamples:
        raise ValueError("paired bootstrap needs 2–2048 studies and >=2 resamples")
    if type(seed) is not int or seed < 0:
        raise ValueError("nonnegative integer bootstrap seed required")
    rng = np.random.default_rng(seed)
    replicates = [_hodges_lehmann(rng.choice(d, len(d))) for _ in range(resamples)]
    p = float(wilcoxon(d, method="auto").pvalue) if np.any(d) else 1.0
    return {
        "method": "paired_wilcoxon_signed_rank",
        "n": len(d),
        "p_value": p,
        "hodges_lehmann": _hodges_lehmann(d),
        "interval": np.quantile(replicates, [delta / 2, 1 - delta / 2]).tolist(),
        "interval_method": "study_cluster_percentile_bootstrap",
        "resamples": resamples,
        "seed": seed,
        "delta": delta,
    }


def cluster_matched_attempts(
    policy: AdmissionPolicy,
    observations: Mapping[str, float],
    *,
    arms: tuple[str, str],
    reduction: str,
) -> tuple[dict[str, float], dict[str, float]]:
    """Aggregate complete frozen attempts within matched independent study clusters.

    reduction must be prospectively selected as mean, all, or any. For mean,
    attempts are averaged within each study view before equal-weighting views.
    Subsequent inference receives exactly one pair per independent cluster.
    """
    if len(set(arms)) != 2 or reduction not in {"mean", "all", "any"}:
        raise ValueError("distinct arms and a declared within-cluster summary required")
    studies = legacy.ReleaseProtocol.model_validate(policy.protocol).studies
    clusters, _ = legacy._clusters([study.model_dump() for study in studies])
    locked = {
        study.study_id for study in studies if study.partition == "locked_qualification"
    }
    by_arm: dict[str, dict[str, list[float]]] = {}
    expected: set[str] = set()
    inventories = []
    for arm in arms:
        summaries: dict[str, list[float]] = defaultdict(list)
        inventory = set()
        for assignment in policy.assignments:
            if assignment.arm != arm or assignment.study_id not in locked:
                continue
            inventory.add(assignment.study_id)
            expected.update(assignment.attempt_ids)
            if (
                not assignment.attempt_ids
                or not set(assignment.attempt_ids) <= observations.keys()
            ):
                raise ValueError("missing scheduled matched observation")
            series = [observations[tid] for tid in assignment.attempt_ids]
            if any(
                type(v) not in (bool, int, float) or not isfinite(v) for v in series
            ):
                raise ValueError("unknown or nonfinite matched observation")
            summaries[clusters[assignment.study_id]].append(_reduce(series, reduction))
        by_arm[arm] = summaries
        inventories.append(inventory)
    if (
        not expected
        or expected != set(observations)
        or inventories[0] != inventories[1]
    ):
        raise ValueError("unmatched study views or unexpected attempts")
    left, right = [
        {k: _reduce(v, reduction) for k, v in by_arm[arm].items()} for arm in arms
    ]
    return left, right


def _reduce(values, method):
    if method == "mean":
        return fmean(values)
    if any(v not in (0, 1) for v in values):
        raise ValueError("all/any collapse requires a binary observation")
    return float(all(values) if method == "all" else any(values))


def multiplicity_decisions(
    claims: Sequence[DeltaClaim], p_values: Mapping[str, float], *, method: str
) -> dict[str, bool]:
    """Weighted Bonferroni or Holm within the two prospective 0.025 families.

    Allocated delta is a fixed Bonferroni cutoff. Holm recycles weight after
    rejection for hypothesis tests only. Unspent family mass is never reallocated.
    Nominal estimates receive no confirmatory decision.
    """
    if method not in {"weighted_bonferroni", "weighted_holm"}:
        raise ValueError("unsupported multiplicity method")
    groups = _claim_families(claims, p_values)
    result = {}
    for rows in groups.values():
        mass = sum(Decimal(str(d)) for _, _, d in rows)
        if mass > Decimal(".025"):
            raise ValueError("confidence family overspent")
        remaining, stopped = mass, False
        for endpoint, p, delta in sorted(rows, key=lambda item: item[1] / item[2]):
            allocation = Decimal(str(delta))
            limit = (
                allocation
                if method == "weighted_bonferroni"
                else allocation * mass / remaining
            )
            result[endpoint] = not stopped and Decimal(str(p)) <= limit
            if method == "weighted_holm" and not result[endpoint]:
                stopped = True
            remaining -= allocation
    return result


def _claim_families(
    claims: Sequence[DeltaClaim], p_values: Mapping[str, float]
) -> dict[bool, list[tuple[str, float, float]]]:
    groups: dict[bool, list[tuple[str, float, float]]] = defaultdict(list)
    seen = set()
    for claim in claims:
        if claim.endpoint in seen:
            raise ValueError("duplicate endpoint")
        seen.add(claim.endpoint)
        if claim.kind == "nominal":
            if claim.delta is not None:
                raise ValueError("nominal endpoint spent confidence budget")
            continue
        value = p_values.get(claim.endpoint)
        if type(value) not in (float, int) or value is None or not 0 <= value <= 1:
            raise ValueError("missing or invalid confirmatory p-value")
        if claim.delta is None or not 0 < claim.delta <= 0.025:
            raise ValueError("missing or invalid claim allocation")
        groups[claim.card == 1].append((claim.endpoint, value, claim.delta))
    if set(p_values) - seen:
        raise ValueError("undeclared endpoint p-value")
    return groups


def clustered_binomial_interval(outcomes: Mapping[str, bool], *, delta: float) -> dict:
    """Two-sided exact interval with one terminal outcome per independent study."""
    _probability(delta)
    if not outcomes or any(type(x) is not bool for x in outcomes.values()):
        raise ValueError("one binary verdict per independent study required")
    k, n = sum(outcomes.values()), len(outcomes)
    lower = 0.0 if k == 0 else float(beta.ppf(delta / 2, k, n - k + 1))
    return {"n": n, "successes": k, "interval": [lower, _cp_upper(k, n, delta / 2)]}


def _paired_arm_summary(rows):
    # One study is useful only if all its assigned views completed usefully.
    useful, spend = {}, {}
    for cluster, views in rows.items():
        useful[cluster] = all(x[0] for x in views)
        values = [x[1] for x in views]
        if all(v is not None for v in values):
            spend[cluster] = fmean(values)
    return useful, spend


def matched_arm_diagnostics(protocol, ledger):
    """Nominal paired comparisons, stratified by regime and scenario.

    Costs sum across retries and average across assigned views within a study.
    Unknown costs suppress the entire paired cost interval. A missing or
    unadjudicated useful completion cannot earn completion credit.
    """
    studies = {s["study_id"]: s for s in protocol["studies"]}
    clusters, _ = legacy._clusters(protocol["studies"])
    attempts = {r["attempt_id"]: r for r in ledger["attempts"]}
    outcomes = {r["assignment_id"]: r for r in ledger["outcomes"]}
    strata: dict[tuple[str, str], dict] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    for a in ledger["assignments"]:
        study = studies[a["study_id"]]
        if study["partition"] != "locked_qualification":
            continue
        end = outcomes[a["assignment_id"]]
        terminal = attempts[end["terminal_attempt_id"]]
        useful = (
            terminal["status"] == "completed"
            and end["useful"] is True
            and end["independent"] is True
            and end["adjudication"] is not None
        )
        uses = [attempts[t]["usage"]["spend_usd"] for t in a["expected_attempt_ids"]]
        total = sum(uses) if None not in uses else None
        strata[study["regime"], study["stratum"]][a["arm_id"]][
            clusters[a["study_id"]]
        ].append((useful, total))
    result = []
    for (regime, stratum), arms in sorted(strata.items()):
        for comparator in ("B", "C"):
            left, right = arms["D"], arms[comparator]
            record = {
                "regime": regime,
                "stratum": stratum,
                "arms": ["D", comparator],
                "confidence_scope": "nominal",
                "assigned_clusters": len(left.keys() | right.keys()),
            }
            if left.keys() != right.keys() or not 30 <= len(left) <= 60:
                record["status"] = "unmeasured_unmatched_or_outside_30_to_60"
            else:
                a, x = _paired_arm_summary(left)
                b, y = _paired_arm_summary(right)
                record.update(
                    status="measured",
                    useful_completion=[
                        clustered_binomial_interval(arm, delta=0.05) for arm in (a, b)
                    ],
                    paired_completion=paired_mcnemar(a, b, delta=0.05),
                    paired_spend=paired_wilcoxon(x, y, delta=0.05, seed=0)
                    if x.keys() == y.keys() == left.keys()
                    else None,
                )
            result.append(record)
    return result
