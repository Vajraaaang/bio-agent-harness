"""G5 branch-exploration and data-peeking (forking-paths) accounting for Layer 1."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from devharness.bio.kernels.registry import KERNEL_CATALOG
from devharness.custody.canonical import FrozenContract, check_finite_json_value

RunStatus = Literal["queued", "running", "completed", "failed", "abstained", "cancelled"]
KernelEpistemicRole = Literal["outcome_revealing", "outcome_blind"]
CohortMatchReason = Literal[
    "input_matrix_sha256",
    "input_matrix_values_sha256",
    "input_matrix_centered_sha256",
    "input_matrix_sketch_overlap",
    "biological_unit_hashes_overlap",
    "shared_root_intake_lineage",
    "shared_root_intake_sha256",
    "unverified_peer_independence",
]
ExemptionKind = Literal["countsplit_disjoint_fold", "prefrozen_outcome_blind_e4"]
PeekingOrigin = Literal[
    "exploratory", "unfrozen_benchmark", "retired_branch", "active_confirmatory_peer"
]

HOLD_UNSPLIT_COHORT_PEEKING = "forking_paths_unsplit_cohort_peeked_L1_cap"
HOLD_RETIRED_BRANCH_PEEKING = "forking_paths_retired_branch_peeked_L1_cap"
HOLD_EXTERNAL_COHORT_PEEKING = "forking_paths_external_cohort_peeked_L1_cap"

OUTCOME_REVEALING_KERNELS: frozenset[str] = frozenset(
    {
        "bulk_de",
        "scrna_pseudobulk_dreamlet",
        "scrna_propeller",
        "spatial_svg",
        "scrna_ccc",
        "meta_analysis",
        "pathways_ulm",
        "spatial_domains_deconv",
        "exploratory_python",
        "exploratory_r",
        "exploratory_script",
    }
)
OUTCOME_BLIND_KERNELS: frozenset[str] = frozenset(
    {
        "matrix_audit",
        "dataset_transform",
        "pseudobulk_aggregate",
        "scrna_nb_countsplit",
    }
)


class ArtifactNode(FrozenContract):
    """PII-free artifact summary used for lineage and cohort matching."""

    artifact_id: str
    sha256: str
    source_lane: Literal["intake", "tier1_curated", "tier2_exploratory", "export"]
    measurement_class: str
    count_1_verified: bool = False
    fold_index: Literal[1, 2] | None = None
    input_matrix_sha256: str | None = None
    input_matrix_values_sha256: str | None = None
    input_matrix_centered_sha256: str | None = None
    input_matrix_feature_sketch: tuple[str, ...] = ()
    input_matrix_sample_sketch: tuple[str, ...] = ()
    biological_unit_hashes: tuple[str, ...] = ()
    transform_operation: str | None = None


class LineageEdge(FrozenContract):
    """Directed artifact derivation edge (child <- parent)."""

    child_artifact_id: str
    parent_artifact_id: str
    relation: str


class BranchSummary(FrozenContract):
    """PII-free branch metadata."""

    branch_id: str
    parent_branch_id: str | None = None
    status: Literal["active", "retired"]
    fork_from_run_id: str | None = None
    created_seq: int | None = None
    retired_seq: int | None = None


class PlanSummary(FrozenContract):
    """PII-free analytical plan summary with freeze event sequence."""

    plan_id: str
    branch_id: str
    aim_id: str | None = None
    purpose: Literal["exploratory", "confirmatory", "benchmark"]
    execution_lane: Literal["tier1_curated", "tier2_exploratory"]
    kernel_id: str
    calibration_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"]
    frozen_event_seq: int | None = None
    # Missing proof of original input identity cannot establish joint commitment.
    inputs_precommitted: bool = False


class EpistemicTransitionSummary(FrozenContract):
    """PII-free epistemic transition record."""

    aim_id: str
    from_state: str
    to_state: str
    plan_id: str | None = None
    run_id: str | None = None
    event_seq: int


class RunAuditRecord(FrozenContract):
    """PII-free run audit record derived from custody state and receipts."""

    run_id: str
    plan_id: str
    branch_id: str
    aim_id: str | None = None
    kernel_id: str
    execution_lane: Literal["tier1_curated", "tier2_exploratory"] = "tier1_curated"
    purpose: Literal["exploratory", "confirmatory", "benchmark"]
    status: RunStatus
    evidence_tier: Literal["none", "L1", "L2", "L3"] = "none"
    event_seq: int | None = None
    # Independent first potential view, when retained separately from termination.
    first_access_seq: int | None = None
    created_at: str = ""
    input_artifact_ids: tuple[str, ...] = ()
    output_artifact_ids: tuple[str, ...] = ()
    input_file_sha256s: tuple[str, ...] = ()
    input_matrix_sha256: str | None = None
    input_matrix_values_sha256: str | None = None
    input_matrix_centered_sha256: str | None = None
    input_matrix_feature_sketch: tuple[str, ...] = ()
    input_matrix_sample_sketch: tuple[str, ...] = ()
    biological_unit_hashes: tuple[str, ...] = ()
    fold_1_artifact_id: str | None = None
    fold_2_artifact_id: str | None = None
    fold_1_sha256: str | None = None
    fold_2_sha256: str | None = None


class PreAccessClosure(FrozenContract):
    """Independent queue history for a job closed without dispatch.

    Supplied by a verifier, never inferred from a missing output or a run status.
    The legacy workspace has no such queue proof and leaves the inventory empty.
    """

    session_id: str
    run_id: str
    plan_id: str
    branch_id: str
    status: Literal["failed", "cancelled"]
    queued_seq: int
    closed_seq: int


class ForkingPathsInput(FrozenContract):
    """Complete PII-free session snapshot for G5 forking-paths auditing."""

    session_id: str
    branches: tuple[BranchSummary, ...] = ()
    plans: tuple[PlanSummary, ...] = ()
    runs: tuple[RunAuditRecord, ...] = ()
    artifacts: tuple[ArtifactNode, ...] = ()
    artifact_lineage: tuple[LineageEdge, ...] = ()
    transitions: tuple[EpistemicTransitionSummary, ...] = ()
    pre_access_closures: tuple[PreAccessClosure, ...] = ()


class PriorRunLink(FrozenContract):
    """Audit link describing a prior cohort-matching outcome-revealing run."""

    run_id: str
    plan_id: str
    branch_id: str
    branch_status: Literal["active", "retired"]
    kernel_id: str
    execution_lane: Literal["tier1_curated", "tier2_exploratory"]
    purpose: Literal["exploratory", "confirmatory", "benchmark"]
    event_seq: int | None = None
    first_access_seq: int | None = None
    attempt_status: RunStatus | None = None
    access_unresolved: bool = False
    origins: tuple[PeekingOrigin, ...]
    match_reasons: tuple[CohortMatchReason, ...]
    exemption: ExemptionKind | None = None
    countsplit_run_id: str | None = None
    prior_fold: Literal[1, 2] | None = None
    target_fold: Literal[1, 2] | None = None
    e4_plan_id: str | None = None


class CountSplitProof(FrozenContract):
    """Verification proof for strict disjoint-fold scrna_nb_countsplit lineage."""

    verified: bool
    split_run_id: str | None = None
    target_fold: Literal[1, 2] | None = None
    exempt_prior_run_ids: tuple[str, ...] = ()
    rejection_reasons: tuple[str, ...] = ()


class E4ProtocolProof(FrozenContract):
    """Verification proof for pre-frozen outcome-blind E4 benchmark protocols."""

    verified: bool
    e4_plan_id: str | None = None
    e4_transition_seq: int | None = None
    exempt_prior_run_ids: tuple[str, ...] = ()
    rejection_reasons: tuple[str, ...] = ()


class ForkingPathsAudit(FrozenContract):
    """Run-level G5 forking-paths audit and L1-cap hold evaluation."""

    schema_version: Literal["devharness.forking_paths_audit/1"] = "devharness.forking_paths_audit/1"
    session_id: str
    target_run_id: str
    target_branch_id: str
    target_aim_id: str | None = None
    target_kernel_id: str
    target_purpose: Literal["exploratory", "confirmatory", "benchmark"]
    requires_l1_cap: bool
    max_supported_tier: Literal["L1", "L2", "L3"]
    holds: tuple[str, ...] = ()
    selection_bias_disclosure: str | None = None
    prior_outcome_revealing_count: int
    unexempted_peeking_count: int
    exploratory_peeking_count: int
    retired_branch_peeking_count: int
    outcome_blind_prior_count: int
    active_confirmatory_peer_count: int
    unexempted_peeking_runs: tuple[PriorRunLink, ...] = ()
    exempt_prior_runs: tuple[PriorRunLink, ...] = ()
    countsplit_proof: CountSplitProof
    e4_protocol_proof: E4ProtocolProof
    clinical_release_allowed: Literal[False] = False

    def holds_for_tier(self, requested_tier: Literal["L1", "L2", "L3"]) -> list[str]:
        """Return G5 selection-bias holds applicable at the requested evidence tier."""
        if requested_tier not in ("L1", "L2", "L3"):
            raise ValueError(f"Unsupported evidence tier: {requested_tier!r}")
        if requested_tier == "L1":
            return []
        return list(self.holds)

    def to_report_dict(self) -> dict[str, Any]:
        """Return a strictly finite JSON dictionary representation."""
        encoded: dict[str, Any] = self.model_dump(mode="json")
        check_finite_json_value(encoded)
        return encoded


class SessionForkingPathsSummary(FrozenContract):
    """Session-wide G5 forking-paths summary across branches and confirmatory runs."""

    schema_version: Literal["devharness.forking_paths_summary/1"] = (
        "devharness.forking_paths_summary/1"
    )
    session_id: str
    total_runs: int
    completed_runs: int
    non_completed_runs_excluded: int
    unresolved_access_run_ids: tuple[str, ...] = ()
    outcome_revealing_runs: int
    outcome_blind_runs: int
    exploratory_outcome_revealing_runs: int
    retired_branch_outcome_revealing_runs: int
    retired_branch_count: int
    active_branch_count: int
    verified_countsplit_runs: tuple[str, ...] = ()
    flagged_confirmatory_run_ids: tuple[str, ...] = ()
    clean_confirmatory_run_ids: tuple[str, ...] = ()
    any_l1_cap_active: bool
    confirmatory_audits: tuple[ForkingPathsAudit, ...] = ()
    disclosure: str | None = None
    clinical_release_allowed: Literal[False] = False

    def to_report_dict(self) -> dict[str, Any]:
        """Return a strictly finite JSON dictionary representation."""
        encoded: dict[str, Any] = self.model_dump(mode="json")
        check_finite_json_value(encoded)
        return encoded


class _RunCohortProfile:
    """Precomputed PII-free cohort fingerprints for a run."""

    __slots__ = (
        "matrix_shas",
        "values_shas",
        "centered_shas",
        "feature_sketch",
        "sample_sketch",
        "unit_hashes",
        "root_ids",
        "root_and_file_shas",
    )

    def __init__(
        self,
        *,
        matrix_shas: set[str],
        values_shas: set[str],
        centered_shas: set[str],
        feature_sketch: set[str],
        sample_sketch: set[str],
        unit_hashes: set[str],
        root_ids: set[str],
        root_and_file_shas: set[str],
    ) -> None:
        self.matrix_shas = matrix_shas
        self.values_shas = values_shas
        self.centered_shas = centered_shas
        self.feature_sketch = feature_sketch
        self.sample_sketch = sample_sketch
        self.unit_hashes = unit_hashes
        self.root_ids = root_ids
        self.root_and_file_shas = root_and_file_shas


class _VerifiedSplit:
    """Verified scrna_nb_countsplit execution and its source-ancestry boundary."""

    __slots__ = (
        "run",
        "fold_1_id",
        "fold_2_id",
        "fold_1_sha",
        "fold_2_sha",
        "source_ancestors",
        "source_shas",
    )

    def __init__(
        self,
        *,
        run: RunAuditRecord,
        fold_1_id: str,
        fold_2_id: str,
        fold_1_sha: str,
        fold_2_sha: str,
        source_ancestors: set[str],
        source_shas: set[str],
    ) -> None:
        self.run = run
        self.fold_1_id = fold_1_id
        self.fold_2_id = fold_2_id
        self.fold_1_sha = fold_1_sha
        self.fold_2_sha = fold_2_sha
        self.source_ancestors = source_ancestors
        self.source_shas = source_shas


class _AuditIndex:
    """Indexed session graph and lookups for deterministic G5 auditing."""

    def __init__(self, data: ForkingPathsInput) -> None:
        self.data = data
        self.branches_by_id: dict[str, BranchSummary] = {b.branch_id: b for b in data.branches}
        self.plans_by_id: dict[str, PlanSummary] = {p.plan_id: p for p in data.plans}
        self.runs_by_id: dict[str, RunAuditRecord] = {r.run_id: r for r in data.runs}
        self.artifacts_by_id: dict[str, ArtifactNode] = {a.artifact_id: a for a in data.artifacts}
        freezes = [p.frozen_event_seq for p in data.plans if p.frozen_event_seq is not None]
        if (
            len(self.plans_by_id) != len(data.plans)
            or len(self.branches_by_id) != len(data.branches)
            or len(self.runs_by_id) != len(data.runs)
            or len(self.artifacts_by_id) != len(data.artifacts)
            or len(set(freezes)) != len(freezes)
            or any(not p.plan_id.strip() for p in data.plans)
        ):
            raise ValueError("Ambiguous audit identities or freeze chronology")
        self.artifacts_by_sha: dict[str, set[str]] = {}
        for art in data.artifacts:
            self.artifacts_by_sha.setdefault(_normalize_sha(art.sha256), set()).add(art.artifact_id)
        self.parents_map: dict[str, set[str]] = {}
        self.countsplit_parents_map: dict[str, set[str]] = {}
        for edge in data.artifact_lineage:
            self.parents_map.setdefault(edge.child_artifact_id, set()).add(edge.parent_artifact_id)
            if edge.relation == "countsplit_fold":
                self.countsplit_parents_map.setdefault(edge.child_artifact_id, set()).add(
                    edge.parent_artifact_id
                )
        self.profiles_by_run: dict[str, _RunCohortProfile] = {}

    def bound_plan(self, run: RunAuditRecord) -> PlanSummary | None:
        plan = self.plans_by_id.get(run.plan_id)
        if (
            plan is not None
            and plan.branch_id == run.branch_id
            and plan.aim_id == run.aim_id
            and plan.kernel_id == run.kernel_id
            and plan.purpose == run.purpose
            and plan.execution_lane == run.execution_lane
        ):
            return plan
        return None

    def consistent_origin(self, branch: BranchSummary) -> bool:
        """A child must have been created while every direct parent existed."""
        seen = {branch.branch_id}
        while branch.parent_branch_id is not None:
            parent = self.branches_by_id.get(branch.parent_branch_id)
            born = branch.created_seq
            if parent is None or parent.branch_id in seen or born is None or born <= 0:
                return False
            if parent.created_seq is not None and not 0 <= parent.created_seq < born:
                return False
            if parent.status == "retired":
                if parent.retired_seq is None or parent.retired_seq <= born:
                    return False
            elif parent.retired_seq is not None:
                return False
            seen.add(parent.branch_id)
            branch = parent
        return True

    def valid_target_origin(self, run: RunAuditRecord, first_access: int) -> bool:
        branch = self.branches_by_id.get(run.branch_id)
        if branch is None or branch.status != "active" or branch.retired_seq is not None:
            return False
        if not self.consistent_origin(branch):
            return False
        start = first_access
        # Some historical root snapshots omit the target plan entirely. A
        # declared plan or a derived branch must prove its own binding.
        if run.plan_id in self.plans_by_id or branch.parent_branch_id is not None:
            plan = self.bound_plan(run)
            if (
                plan is None
                or plan.frozen_event_seq is None
                or not 0 < plan.frozen_event_seq < first_access
            ):
                return False
            start = plan.frozen_event_seq
        return branch.created_seq is None or 0 <= branch.created_seq < start

    def has_pre_access_closure(self, run: RunAuditRecord) -> bool:
        if run.status not in ("failed", "cancelled") or is_outcome_revealing_run(run):
            return False
        # Computed fingerprints contradict a claim of no dispatch. Input references
        # and unit assignments alone may have been registered before queueing.
        if any(
            (
                run.input_matrix_sha256,
                run.input_matrix_values_sha256,
                run.input_matrix_centered_sha256,
                run.input_matrix_feature_sketch,
                run.input_matrix_sample_sketch,
                run.fold_1_artifact_id,
                run.fold_2_artifact_id,
                run.fold_1_sha256,
                run.fold_2_sha256,
            )
        ):
            return False
        rows = [c for c in self.data.pre_access_closures if c.run_id == run.run_id]
        if len(rows) != 1:
            return False
        closure = rows[0]
        plan = self.bound_plan(run)
        branch = self.branches_by_id.get(run.branch_id)
        if branch is None or plan is None or not self.consistent_origin(branch):
            return False
        first = plan.frozen_event_seq if plan.frozen_event_seq is not None else closure.queued_seq
        if branch.created_seq is not None and not 0 <= branch.created_seq < first:
            return False
        if branch.status == "retired":
            if branch.retired_seq is None or branch.retired_seq <= closure.closed_seq:
                return False
        elif branch.retired_seq is not None:
            return False
        return (
            closure.session_id == self.data.session_id
            and closure.plan_id == run.plan_id
            and closure.branch_id == run.branch_id
            and closure.status == run.status
            and closure.closed_seq == run.event_seq
            and 0 < closure.queued_seq < closure.closed_seq
            and (plan.frozen_event_seq is None or 0 < plan.frozen_event_seq < closure.queued_seq)
        )

    def branch_status(self, branch_id: str) -> Literal["active", "retired"]:
        branch = self.branches_by_id.get(branch_id)
        return branch.status if branch is not None else "active"

    def branch_ancestry(self, branch_id: str) -> set[str]:
        visited: set[str] = set()
        cur: str | None = branch_id
        while cur and cur not in visited:
            visited.add(cur)
            branch = self.branches_by_id.get(cur)
            cur = branch.parent_branch_id if branch is not None else None
        return visited

    def ancestors_inclusive(self, start_ids: Iterable[str]) -> set[str]:
        visited: set[str] = set()
        queue: deque[str] = deque()
        for sid in start_ids:
            if sid and sid not in visited:
                visited.add(sid)
                queue.append(sid)
        while queue:
            cur = queue.popleft()
            for parent_id in self.parents_map.get(cur, ()):
                if parent_id not in visited:
                    visited.add(parent_id)
                    queue.append(parent_id)
        return visited

    def profile_for_run(self, run: RunAuditRecord) -> _RunCohortProfile:
        cached = self.profiles_by_run.get(run.run_id)
        if cached is not None:
            return cached
        matrix_shas: set[str] = set()
        values_shas: set[str] = set()
        centered_shas: set[str] = set()
        feature_sketch: set[str] = set(run.input_matrix_feature_sketch)
        sample_sketch: set[str] = set(run.input_matrix_sample_sketch)
        unit_hashes: set[str] = set(run.biological_unit_hashes)
        if run.input_matrix_sha256:
            matrix_shas.add(run.input_matrix_sha256)
        if run.input_matrix_values_sha256:
            values_shas.add(run.input_matrix_values_sha256)
        if run.input_matrix_centered_sha256:
            centered_shas.add(run.input_matrix_centered_sha256)

        ancestors = self.ancestors_inclusive(run.input_artifact_ids)
        for aid in ancestors.union(run.output_artifact_ids):
            art = self.artifacts_by_id.get(aid)
            if art is None:
                continue
            if art.input_matrix_sha256:
                matrix_shas.add(art.input_matrix_sha256)
            if art.input_matrix_values_sha256:
                values_shas.add(art.input_matrix_values_sha256)
            if art.input_matrix_centered_sha256:
                centered_shas.add(art.input_matrix_centered_sha256)
            feature_sketch.update(art.input_matrix_feature_sketch)
            sample_sketch.update(art.input_matrix_sample_sketch)
            unit_hashes.update(art.biological_unit_hashes)

        root_ids = {aid for aid in ancestors if not self.parents_map.get(aid)}
        root_shas = {
            self.artifacts_by_id[aid].sha256 for aid in root_ids if aid in self.artifacts_by_id
        }
        input_art_shas = {
            self.artifacts_by_id[aid].sha256
            for aid in run.input_artifact_ids
            if aid in self.artifacts_by_id
        }
        root_and_file_shas = root_shas | input_art_shas | _normalize_shas(run.input_file_sha256s)
        profile = _RunCohortProfile(
            matrix_shas=_normalize_shas(matrix_shas),
            values_shas=_normalize_shas(values_shas),
            centered_shas=_normalize_shas(centered_shas),
            feature_sketch=feature_sketch,
            sample_sketch=sample_sketch,
            unit_hashes={u.strip() for u in unit_hashes},
            root_ids=root_ids,
            root_and_file_shas=_normalize_shas(root_and_file_shas),
        )
        self.profiles_by_run[run.run_id] = profile
        return profile


def _normalize_sha(raw: str) -> str:
    return raw.strip().removeprefix("sha256:").strip()


def _normalize_shas(shas: Iterable[str]) -> set[str]:
    return {sha for raw in shas if (sha := _normalize_sha(raw))}


def _run_produced_results(run: RunAuditRecord) -> bool:
    return run.status == "completed" or (
        run.status == "abstained" and bool(run.output_artifact_ids)
    )


def classify_kernel(
    kernel_id: str, *, execution_lane: str = "tier1_curated"
) -> KernelEpistemicRole:
    """Classify a kernel fail-closed as outcome_revealing or outcome_blind."""
    if execution_lane != "tier1_curated":
        return "outcome_revealing"
    if kernel_id.startswith("exploratory_") or kernel_id in OUTCOME_REVEALING_KERNELS:
        return "outcome_revealing"
    if kernel_id in OUTCOME_BLIND_KERNELS and kernel_id in KERNEL_CATALOG:
        return "outcome_blind"
    return "outcome_revealing"


def is_outcome_revealing_run(run: RunAuditRecord) -> bool:
    """Check positive evidence of a result or view. False does not prove non-access."""
    return classify_kernel(
        run.kernel_id, execution_lane=run.execution_lane
    ) == "outcome_revealing" and (
        run.status == "completed"
        or bool(run.output_artifact_ids)
        or run.first_access_seq is not None
        or run.evidence_tier != "none"
    )


def _possible_exposure(index: _AuditIndex, run: RunAuditRecord) -> bool:
    return classify_kernel(
        run.kernel_id, execution_lane=run.execution_lane
    ) == "outcome_revealing" and not index.has_pre_access_closure(run)


def _access_seq(run: RunAuditRecord) -> int | None:
    """A partial attempt's end is not proof that no information escaped earlier."""
    seq = run.first_access_seq
    if seq is None and run.status == "completed":
        seq = run.event_seq
    if seq is None or seq <= 0 or run.event_seq is None or seq > run.event_seq:
        return None
    return seq


def _is_strictly_prior(cand: RunAuditRecord, target: RunAuditRecord) -> bool:
    prior, later = _access_seq(cand), _access_seq(target)
    return (
        cand.run_id != target.run_id and prior is not None and later is not None and prior < later
    )


def _run_sort_key(run: RunAuditRecord) -> tuple[bool, int, str, str]:
    return (run.event_seq is None, run.event_seq or 0, run.created_at, run.run_id)


def _sketches_overlap(prim: set[str], ext: set[str]) -> bool:
    denom = min(len(prim), len(ext))
    if denom < 3:
        return False
    common = len(prim & ext)
    return common >= 3 and (common / denom) >= 0.25


def _cohort_match_reasons(
    prior: _RunCohortProfile, target: _RunCohortProfile
) -> tuple[CohortMatchReason, ...]:
    reasons: list[CohortMatchReason] = []
    if prior.matrix_shas & target.matrix_shas:
        reasons.append("input_matrix_sha256")
    if prior.values_shas & target.values_shas:
        reasons.append("input_matrix_values_sha256")
    if prior.centered_shas & target.centered_shas:
        reasons.append("input_matrix_centered_sha256")
    if _sketches_overlap(prior.feature_sketch, target.feature_sketch) or _sketches_overlap(
        prior.sample_sketch, target.sample_sketch
    ):
        reasons.append("input_matrix_sketch_overlap")
    if (prior.unit_hashes & target.unit_hashes) - {""}:
        reasons.append("biological_unit_hashes_overlap")
    if prior.root_ids & target.root_ids:
        reasons.append("shared_root_intake_lineage")
    if prior.root_and_file_shas & target.root_and_file_shas:
        reasons.append("shared_root_intake_sha256")
    if not reasons and (
        not prior.unit_hashes
        or not target.unit_hashes
        or "" in prior.unit_hashes
        or "" in target.unit_hashes
    ):
        reasons.append("unverified_peer_independence")
    return tuple(reasons)


def _split_published_before(split: RunAuditRecord, consumer: RunAuditRecord) -> bool:
    # The producer's first access says nothing about when its outputs existed.
    publication = split.event_seq
    view = _access_seq(consumer)
    return (
        split.run_id != consumer.run_id
        and publication is not None
        and view is not None
        and 0 < publication < view
    )


def _split_parent_rejections(
    index: _AuditIndex, run: RunAuditRecord, fold_ids: tuple[str, str]
) -> list[str]:
    # The countsplit kernel takes one expression artifact. Equal empty parent
    # sets or a common parent unrelated to the recorded input prove nothing.
    if len(run.input_artifact_ids) != 1:
        return ["missing_or_ambiguous_split_input"]
    (source_id,) = run.input_artifact_ids
    source = index.artifacts_by_id.get(source_id)
    source_sha = _normalize_sha(source.sha256) if source else ""
    if not source_id.strip() or not source_sha:
        return ["missing_split_input_artifact"]
    if any(_normalize_sha(sha) != source_sha for sha in run.input_file_sha256s):
        return ["split_input_digest_mismatch"]
    parents = index.countsplit_parents_map.get(fold_ids[0], set())
    if parents != index.countsplit_parents_map.get(fold_ids[1], set()) or any(
        index.parents_map.get(fid, set()) != parents for fid in fold_ids
    ):
        return ["asymmetric_countsplit_parents"]
    if not parents:
        return ["missing_countsplit_parent"]
    if parents != {source_id}:
        return ["countsplit_parent_mismatch"]
    return []


def _verify_split_run(
    index: _AuditIndex, split_run: RunAuditRecord
) -> tuple[_VerifiedSplit | None, list[str]]:
    reasons: list[str] = []
    if split_run.execution_lane != "tier1_curated":
        reasons.append("split_not_tier1_curated")
    if split_run.status != "completed":
        reasons.append("split_run_not_completed")
    if _access_seq(split_run) is None:
        reasons.append("invalid_split_chronology")
    f1_id = split_run.fold_1_artifact_id
    f2_id = split_run.fold_2_artifact_id
    if not f1_id or not f2_id or not f1_id.strip() or not f2_id.strip() or f1_id == f2_id:
        reasons.append("missing_or_identical_fold_artifact_ids")
        return None, reasons
    f1_node = index.artifacts_by_id.get(f1_id)
    f2_node = index.artifacts_by_id.get(f2_id)
    if f1_node is None or f2_node is None:
        reasons.append("missing_fold_artifact_nodes")
        return None, reasons
    if not {f1_id, f2_id} <= set(split_run.output_artifact_ids):
        reasons.append("missing_split_outputs")
    if f1_node.source_lane != "tier1_curated" or f2_node.source_lane != "tier1_curated":
        reasons.append("fold_not_tier1_curated")
    if not (f1_node.count_1_verified and f2_node.count_1_verified):
        reasons.append("fold_count1_not_verified")
    if (
        f1_node.measurement_class != "raw_integer_counts"
        or f2_node.measurement_class != "raw_integer_counts"
    ):
        reasons.append("fold_measurement_class_not_raw_counts")
    if f1_node.fold_index not in (None, 1) or f2_node.fold_index not in (None, 2):
        reasons.append("fold_index_mismatch")
    # Artifact identities govern staging and descent. A receipt may corroborate
    # those identities but cannot replace either digest.
    f1_sha = _normalize_sha(f1_node.sha256)
    f2_sha = _normalize_sha(f2_node.sha256)
    if not f1_sha or not f2_sha or f1_sha == f2_sha:
        reasons.append("identical_fold_digests")
    if (
        split_run.fold_1_sha256 is not None and _normalize_sha(split_run.fold_1_sha256) != f1_sha
    ) or (
        split_run.fold_2_sha256 is not None and _normalize_sha(split_run.fold_2_sha256) != f2_sha
    ):
        reasons.append("split_fold_digest_mismatch")
    reasons.extend(_split_parent_rejections(index, split_run, (f1_id, f2_id)))
    if reasons:
        return None, reasons

    source_ancestors = index.ancestors_inclusive(split_run.input_artifact_ids)
    source_shas = _normalize_shas(
        index.artifacts_by_id[aid].sha256
        for aid in source_ancestors
        if aid in index.artifacts_by_id
    )
    if {f1_sha, f2_sha} & source_shas:
        return None, ["source_digest_contamination"]
    source_ancestors |= {aid for sha in source_shas for aid in index.artifacts_by_sha.get(sha, ())}
    return (
        _VerifiedSplit(
            run=split_run,
            fold_1_id=f1_id,
            fold_2_id=f2_id,
            fold_1_sha=f1_sha,
            fold_2_sha=f2_sha,
            source_ancestors=source_ancestors,
            source_shas=source_shas,
        ),
        [],
    )


def _cut_ancestors_stopping_at(index: _AuditIndex, start_id: str, *, stop_id: str) -> set[str]:
    visited: set[str] = {start_id}
    queue: deque[str] = deque()
    if start_id != stop_id:
        queue.append(start_id)
    while queue:
        cur = queue.popleft()
        for parent_id in index.parents_map.get(cur, ()):
            if parent_id not in visited:
                visited.add(parent_id)
                if parent_id != stop_id:
                    queue.append(parent_id)
    return visited


def _validate_cut_node(
    index: _AuditIndex,
    split: _VerifiedSplit,
    node_id: str,
    *,
    fold_id: str,
    other_fold_sha: str,
    cut_ancestors: set[str],
) -> list[str]:
    reasons: list[str] = []
    if node_id in split.source_ancestors:
        reasons.append("source_lineage_contamination")
    node = index.artifacts_by_id.get(node_id)
    if node is None:
        reasons.append("missing_lineage_artifact")
        return reasons
    if node.source_lane == "intake":
        reasons.append("intake_node_in_cut")
    node_sha = _normalize_sha(node.sha256)
    if node_sha == other_fold_sha:
        reasons.append("other_fold_digest_contamination")
    if node_sha in split.source_shas:
        reasons.append("source_digest_contamination")
    if node.transform_operation == "merge_cohorts":
        parents = index.parents_map.get(node_id, set())
        if len(parents) < 2 or not (parents <= (cut_ancestors | {fold_id})):
            reasons.append("single_parent_merge_cohorts")
    return reasons


def _check_artifact_fold_descent(
    index: _AuditIndex,
    split: _VerifiedSplit,
    artifact_id: str,
    *,
    fold_idx: Literal[1, 2],
) -> list[str]:
    fold_id = split.fold_1_id if fold_idx == 1 else split.fold_2_id
    other_fold_id = split.fold_2_id if fold_idx == 1 else split.fold_1_id
    other_fold_sha = split.fold_2_sha if fold_idx == 1 else split.fold_1_sha
    all_anc = index.ancestors_inclusive((artifact_id,))
    if fold_id not in all_anc:
        return ["missing_target_fold_ancestor"]
    if other_fold_id in all_anc:
        return ["both_folds_in_lineage"]
    cut_ancestors = _cut_ancestors_stopping_at(index, artifact_id, stop_id=fold_id)
    reasons: list[str] = []
    for node_id in sorted(cut_ancestors):
        reasons.extend(
            _validate_cut_node(
                index,
                split,
                node_id,
                fold_id=fold_id,
                other_fold_sha=other_fold_sha,
                cut_ancestors=cut_ancestors,
            )
        )
    return sorted(set(reasons))


def _bind_run_to_verified_split(
    index: _AuditIndex,
    run: RunAuditRecord,
    split: _VerifiedSplit,
) -> tuple[Literal[1, 2] | None, list[str]]:
    if not run.input_artifact_ids:
        return None, ["run_missing_input_artifacts"]
    other_candidates: dict[Literal[1, 2], list[str]] = {}
    for fold_idx in (1, 2):
        other_fold_sha = split.fold_2_sha if fold_idx == 1 else split.fold_1_sha
        file_shas = _normalize_shas(run.input_file_sha256s)
        reasons: list[str] = []
        # Staging a QC derivative of the opposite fold reveals that view
        # even if the caller supplied only its file digest. Check every alias.
        other_id = split.fold_2_id if fold_idx == 1 else split.fold_1_id
        staged_ids = {aid for sha in file_shas for aid in index.artifacts_by_sha.get(sha, ())}
        if other_fold_sha in file_shas or other_id in index.ancestors_inclusive(staged_ids):
            reasons.append("other_fold_file_staged")
        if file_shas & split.source_shas:
            reasons.append("source_file_staged")
        for aid in run.input_artifact_ids:
            reasons.extend(_check_artifact_fold_descent(index, split, aid, fold_idx=fold_idx))
        if not reasons:
            return fold_idx, []
        other_candidates[fold_idx] = sorted(set(reasons))
    # Prefer informative non-missing-ancestor rejection reasons when one fold partially matched.
    f1_reasons = other_candidates[1]
    f2_reasons = other_candidates[2]
    if f1_reasons == ["missing_target_fold_ancestor"]:
        return None, f2_reasons
    if f2_reasons == ["missing_target_fold_ancestor"]:
        return None, f1_reasons
    return None, sorted(set(f1_reasons) | set(f2_reasons))


def _collect_verified_splits(
    index: _AuditIndex,
) -> tuple[list[_VerifiedSplit], dict[str, list[str]]]:
    verified: list[_VerifiedSplit] = []
    rejected: dict[str, list[str]] = {}
    split_runs = [r for r in index.data.runs if r.kernel_id == "scrna_nb_countsplit"]
    for split_run in sorted(split_runs, key=_run_sort_key):
        vs, reasons = _verify_split_run(index, split_run)
        if vs is not None:
            verified.append(vs)
        else:
            rejected[split_run.run_id] = reasons
    return verified, rejected


def _resolve_target_split_binding(
    index: _AuditIndex,
    target_run: RunAuditRecord,
    verified_splits: Sequence[_VerifiedSplit],
    rejected_splits: Mapping[str, list[str]],
) -> tuple[_VerifiedSplit | None, Literal[1, 2] | None, list[str]]:
    prior_splits = [vs for vs in verified_splits if _split_published_before(vs.run, target_run)]
    target_all_anc = index.ancestors_inclusive(target_run.input_artifact_ids)
    partial_reasons: list[str] = []
    for vs in prior_splits:
        fold_idx, reasons = _bind_run_to_verified_split(index, target_run, vs)
        if fold_idx is not None:
            return vs, fold_idx, []
        if vs.fold_1_id in target_all_anc or vs.fold_2_id in target_all_anc:
            partial_reasons.extend(reasons)
    if not partial_reasons:
        for split_id, reasons in rejected_splits.items():
            split_run = index.runs_by_id[split_id]
            if _split_published_before(split_run, target_run):
                if (
                    split_run.fold_1_artifact_id in target_all_anc
                    or split_run.fold_2_artifact_id in target_all_anc
                    or any(a in target_all_anc for a in split_run.output_artifact_ids)
                ):
                    partial_reasons.extend(reasons)
    return None, None, sorted(set(partial_reasons))


def _can_exempt_via_countsplit(
    index: _AuditIndex,
    cand: RunAuditRecord,
    target: RunAuditRecord,
    target_split: _VerifiedSplit | None,
    target_fold: Literal[1, 2] | None,
) -> Literal[1, 2] | None:
    if (
        target_split is None
        or target_fold is None
        or not _split_published_before(target_split.run, cand)
    ):
        return None
    cand_fold, _ = _bind_run_to_verified_split(index, cand, target_split)
    if cand_fold is None or cand_fold == target_fold:
        return None

    # Both folds inherit the original source. Compare direct evidence only
    # here, after proving the cuts and checking for source contamination.
    def direct_matrices(run: RunAuditRecord) -> set[str]:
        matrices = {run.input_matrix_sha256} if run.input_matrix_sha256 else set()
        for aid in (*run.input_artifact_ids, *run.output_artifact_ids):
            art = index.artifacts_by_id.get(aid)
            if art and art.input_matrix_sha256:
                matrices.add(art.input_matrix_sha256)
        return _normalize_shas(matrices)

    if direct_matrices(cand) & direct_matrices(target):
        return None
    return cand_fold


def _find_valid_e4_transition(
    index: _AuditIndex,
    target_run: RunAuditRecord,
) -> tuple[EpistemicTransitionSummary | None, PlanSummary | None, list[str]]:
    target_seq = _access_seq(target_run)
    if target_run.aim_id is None or target_seq is None:
        return None, None, []
    target_ancestry = index.branch_ancestry(target_run.branch_id)
    e4_candidates = [
        t
        for t in index.data.transitions
        if t.aim_id == target_run.aim_id and t.to_state == "E4" and 0 < t.event_seq < target_seq
    ]
    if not e4_candidates:
        return None, None, []
    if not index.valid_target_origin(target_run, target_seq):
        return None, None, ["e4_invalid_target_origin"]
    rejection_reasons: list[str] = []
    for trans in sorted(e4_candidates, key=lambda t: (t.event_seq, t.plan_id or "")):
        if not trans.plan_id or trans.plan_id not in index.plans_by_id:
            rejection_reasons.append("e4_missing_plan")
            continue
        plan = index.plans_by_id[trans.plan_id]
        if plan.execution_lane != "tier1_curated" or plan.purpose != "benchmark":
            rejection_reasons.append("e4_plan_not_tier1_benchmark")
            continue
        if plan.aim_id != trans.aim_id:
            rejection_reasons.append("e4_plan_aim_mismatch")
            continue
        if plan.frozen_event_seq is None or not 0 < plan.frozen_event_seq < trans.event_seq:
            rejection_reasons.append("e4_plan_not_prefrozen")
            continue
        branch = index.branches_by_id.get(plan.branch_id)
        if (
            plan.branch_id not in target_ancestry
            or branch is None
            or not index.consistent_origin(branch)
            or branch.status != "active"
            or branch.retired_seq is not None
            or (
                branch.created_seq is not None
                and not 0 <= branch.created_seq < plan.frozen_event_seq
            )
        ):
            rejection_reasons.append("e4_plan_not_on_active_ancestry")
            continue
        return trans, plan, []
    return None, None, sorted(set(rejection_reasons))


def _evaluate_e4_protocol(
    index: _AuditIndex,
    target_run: RunAuditRecord,
    non_countsplit_candidates: Sequence[RunAuditRecord],
    first_view: int,
) -> tuple[E4ProtocolProof, set[str]]:
    trans, e4_plan, init_reasons = _find_valid_e4_transition(index, target_run)
    if trans is None or e4_plan is None:
        return (
            E4ProtocolProof(
                verified=False,
                e4_plan_id=None,
                e4_transition_seq=None,
                exempt_prior_run_ids=(),
                rejection_reasons=tuple(init_reasons),
            ),
            set(),
        )

    if non_countsplit_candidates and first_view <= trans.event_seq:
        return (
            E4ProtocolProof(
                verified=False,
                e4_plan_id=e4_plan.plan_id,
                e4_transition_seq=trans.event_seq,
                exempt_prior_run_ids=(),
                rejection_reasons=("cohort_peeked_before_e4_transition",),
            ),
            set(),
        )

    if not non_countsplit_candidates:
        return (
            E4ProtocolProof(
                verified=True,
                e4_plan_id=e4_plan.plan_id,
                e4_transition_seq=trans.event_seq,
                exempt_prior_run_ids=(),
                rejection_reasons=(),
            ),
            set(),
        )
    reasons: list[str] = []
    eligible_ids: set[str] = set()
    for cand in non_countsplit_candidates:
        plan = index.bound_plan(cand)
        if cand.purpose != "benchmark" or cand.execution_lane != "tier1_curated":
            reasons.append("post_e4_non_benchmark_or_tier2_peek")
        elif plan is None or plan.aim_id != trans.aim_id:
            reasons.append("post_e4_invalid_plan_metadata")
        elif plan.frozen_event_seq is None or plan.frozen_event_seq <= 0:
            reasons.append("post_e4_unfrozen_benchmark_plan")
        elif (
            (branch := index.branches_by_id.get(plan.branch_id)) is None
            or not index.consistent_origin(branch)
            or (branch.status == "active" and branch.retired_seq is not None)
            or (
                branch.status == "retired"
                and (
                    branch.retired_seq is None
                    or cand.event_seq is None
                    or branch.retired_seq <= cand.event_seq
                )
            )
            or (
                branch.created_seq is not None
                and not 0 <= branch.created_seq < plan.frozen_event_seq
            )
        ):
            reasons.append("post_e4_invalid_benchmark_branch")
        elif plan.frozen_event_seq >= first_view:
            reasons.append("post_e4_adaptive_plan_frozen_after_outcome_revelation")
        else:
            eligible_ids.add(cand.run_id)

    if reasons:
        return (
            E4ProtocolProof(
                verified=False,
                e4_plan_id=e4_plan.plan_id,
                e4_transition_seq=trans.event_seq,
                exempt_prior_run_ids=(),
                rejection_reasons=tuple(sorted(set(reasons))),
            ),
            set(),
        )

    exempt_ids = tuple(
        c.run_id
        for c in sorted(non_countsplit_candidates, key=_run_sort_key)
        if c.run_id in eligible_ids
    )
    return (
        E4ProtocolProof(
            verified=True,
            e4_plan_id=e4_plan.plan_id,
            e4_transition_seq=trans.event_seq,
            exempt_prior_run_ids=exempt_ids,
            rejection_reasons=(),
        ),
        set(exempt_ids),
    )


def _peeking_origins(
    run: RunAuditRecord, branch_status: Literal["active", "retired"]
) -> tuple[PeekingOrigin, ...]:
    origins: list[PeekingOrigin] = []
    if run.purpose == "exploratory" or run.execution_lane == "tier2_exploratory":
        origins.append("exploratory")
    elif run.purpose == "benchmark":
        origins.append("unfrozen_benchmark")
    elif branch_status == "active":
        origins.append("active_confirmatory_peer")
    if branch_status == "retired":
        origins.append("retired_branch")
    return tuple(origins)


def _build_prior_link(
    *,
    cand: RunAuditRecord,
    branch_status: Literal["active", "retired"],
    origins: tuple[PeekingOrigin, ...],
    match_reasons: tuple[CohortMatchReason, ...],
    exemption: ExemptionKind | None = None,
    countsplit_run_id: str | None = None,
    prior_fold: Literal[1, 2] | None = None,
    target_fold: Literal[1, 2] | None = None,
    e4_plan_id: str | None = None,
) -> PriorRunLink:
    return PriorRunLink(
        run_id=cand.run_id,
        plan_id=cand.plan_id,
        branch_id=cand.branch_id,
        branch_status=branch_status,
        kernel_id=cand.kernel_id,
        execution_lane=cand.execution_lane,
        purpose=cand.purpose,
        event_seq=cand.event_seq,
        first_access_seq=_access_seq(cand),
        attempt_status=cand.status,
        access_unresolved=not is_outcome_revealing_run(cand),
        origins=origins,
        match_reasons=match_reasons,
        exemption=exemption,
        countsplit_run_id=countsplit_run_id,
        prior_fold=prior_fold,
        target_fold=target_fold,
        e4_plan_id=e4_plan_id,
    )


def _build_selection_bias_disclosure(
    *,
    target_run: RunAuditRecord,
    unexempted: Sequence[PriorRunLink],
) -> str | None:
    if not unexempted:
        return None
    run_ids = ", ".join(link.run_id for link in unexempted)
    branch_ids = ", ".join(sorted({link.branch_id for link in unexempted}))
    return (
        f"Confirmatory run {target_run.run_id} on branch {target_run.branch_id} is capped at L1: "
        f"{len(unexempted)} attempts ({run_ids}) across branches ({branch_ids}) may have "
        "revealed outcomes on overlapping or unresolved units before confirmation. "
        "Interpret results as conditional on prior exploration and selection."
    )


def _jointly_frozen(
    index: _AuditIndex, peer: RunAuditRecord, target: RunAuditRecord, first_view: int
) -> bool:
    """Require matching commitments before the first related view, across branches."""
    if not _is_strictly_prior(peer, target) or peer.purpose != "confirmatory":
        return False
    for run in (peer, target):
        plan = index.bound_plan(run)
        branch = index.branches_by_id.get(run.branch_id)
        if (
            branch is None
            or not index.consistent_origin(branch)
            or branch.status != "active"
            or branch.retired_seq is not None
            or plan is None
            or plan.frozen_event_seq is None
            or not plan.inputs_precommitted
            or (branch.created_seq is not None and branch.created_seq >= plan.frozen_event_seq)
            or not 0 < plan.frozen_event_seq < first_view
            or not (plan.aim_id and plan.aim_id.strip())
            or plan.execution_lane != "tier1_curated"
        ):
            return False
    return True


def _potential_prior(run: RunAuditRecord, target: RunAuditRecord) -> bool:
    # Creation time cannot establish a reveal order for concurrent runs.
    return run.run_id != target.run_id and not _is_strictly_prior(target, run)


def _audit_confirmatory_run(
    index: _AuditIndex,
    target_run: RunAuditRecord,
    verified_splits: Sequence[_VerifiedSplit],
    rejected_splits: Mapping[str, list[str]],
) -> ForkingPathsAudit:
    target_prof = index.profile_for_run(target_run)
    target_split, target_fold, split_rejections = _resolve_target_split_binding(
        index, target_run, verified_splits, rejected_splits
    )

    prior_runs = sorted(
        (r for r in index.data.runs if _potential_prior(r, target_run)),
        key=_run_sort_key,
    )
    outcome_blind_prior_count = 0
    prior_outcome_revealing_count = 0
    active_confirmatory_peer_count = 0
    peeking_candidates: list[tuple[RunAuditRecord, tuple[CohortMatchReason, ...]]] = []

    for cand in prior_runs:
        cand_prof = index.profile_for_run(cand)
        reasons = _cohort_match_reasons(cand_prof, target_prof)
        if not reasons:
            continue
        if not _possible_exposure(index, cand):
            if _run_produced_results(cand):
                outcome_blind_prior_count += 1
            continue
        prior_outcome_revealing_count += 1
        cand_status = index.branch_status(cand.branch_id)
        if (
            cand.purpose == "confirmatory"
            and cand.execution_lane == "tier1_curated"
            and cand_status == "active"
        ):
            active_confirmatory_peer_count += 1
        peeking_candidates.append((cand, reasons))

    countsplit_exempt: dict[str, Literal[1, 2]] = {}
    non_countsplit_cands: list[RunAuditRecord] = []
    for cand, _ in peeking_candidates:
        prior_fold = _can_exempt_via_countsplit(index, cand, target_run, target_split, target_fold)
        if prior_fold is not None:
            countsplit_exempt[cand.run_id] = prior_fold
        else:
            non_countsplit_cands.append(cand)

    # Exclude proven disjoint folds before finding the first view. A jointly
    # committed peer still sets the boundary. Unknown timing prevents exemption.
    first_view = min((_access_seq(c) or 0 for c in non_countsplit_cands), default=0)
    joint_ids = {
        c.run_id for c in non_countsplit_cands if _jointly_frozen(index, c, target_run, first_view)
    }
    peeking_candidates = [(c, r) for c, r in peeking_candidates if c.run_id not in joint_ids]
    e4_proof, e4_exempt_ids = _evaluate_e4_protocol(
        index,
        target_run,
        [c for c in non_countsplit_cands if c.run_id not in joint_ids],
        first_view,
    )

    exempt_links: list[PriorRunLink] = []
    unexempted_links: list[PriorRunLink] = []
    for cand, match_reasons in peeking_candidates:
        cand_status = index.branch_status(cand.branch_id)
        origins = _peeking_origins(cand, cand_status)
        if cand.run_id in countsplit_exempt and target_split is not None:
            exempt_links.append(
                _build_prior_link(
                    cand=cand,
                    branch_status=cand_status,
                    origins=origins,
                    match_reasons=match_reasons,
                    exemption="countsplit_disjoint_fold",
                    countsplit_run_id=target_split.run.run_id,
                    prior_fold=countsplit_exempt[cand.run_id],
                    target_fold=target_fold,
                )
            )
        elif cand.run_id in e4_exempt_ids and e4_proof.verified:
            exempt_links.append(
                _build_prior_link(
                    cand=cand,
                    branch_status=cand_status,
                    origins=origins,
                    match_reasons=match_reasons,
                    exemption="prefrozen_outcome_blind_e4",
                    e4_plan_id=e4_proof.e4_plan_id,
                )
            )
        else:
            unexempted_links.append(
                _build_prior_link(
                    cand=cand,
                    branch_status=cand_status,
                    origins=origins,
                    match_reasons=match_reasons,
                )
            )

    holds_list: list[str] = []
    if any(
        "active_confirmatory_peer" in link.origins
        or "exploratory" in link.origins
        or "unfrozen_benchmark" in link.origins
        for link in unexempted_links
    ):
        holds_list.append(HOLD_UNSPLIT_COHORT_PEEKING)
    if any("retired_branch" in link.origins for link in unexempted_links):
        holds_list.append(HOLD_RETIRED_BRANCH_PEEKING)

    requires_l1_cap = bool(unexempted_links)
    countsplit_proof = CountSplitProof(
        verified=target_split is not None,
        split_run_id=target_split.run.run_id if target_split is not None else None,
        target_fold=target_fold,
        exempt_prior_run_ids=tuple(
            link.run_id for link in exempt_links if link.exemption == "countsplit_disjoint_fold"
        ),
        rejection_reasons=tuple(split_rejections),
    )

    return ForkingPathsAudit(
        session_id=index.data.session_id,
        target_run_id=target_run.run_id,
        target_branch_id=target_run.branch_id,
        target_aim_id=target_run.aim_id,
        target_kernel_id=target_run.kernel_id,
        target_purpose=target_run.purpose,
        requires_l1_cap=requires_l1_cap,
        max_supported_tier="L1" if requires_l1_cap else "L3",
        holds=tuple(holds_list),
        selection_bias_disclosure=_build_selection_bias_disclosure(
            target_run=target_run, unexempted=unexempted_links
        ),
        prior_outcome_revealing_count=prior_outcome_revealing_count,
        unexempted_peeking_count=len(unexempted_links),
        exploratory_peeking_count=sum(
            1
            for link in unexempted_links
            if "exploratory" in link.origins or "unfrozen_benchmark" in link.origins
        ),
        retired_branch_peeking_count=sum(
            1 for link in unexempted_links if "retired_branch" in link.origins
        ),
        outcome_blind_prior_count=outcome_blind_prior_count,
        active_confirmatory_peer_count=active_confirmatory_peer_count,
        unexempted_peeking_runs=tuple(unexempted_links),
        exempt_prior_runs=tuple(exempt_links),
        countsplit_proof=countsplit_proof,
        e4_protocol_proof=e4_proof,
    )


def audit_run_forking_paths(data: ForkingPathsInput, *, target_run_id: str) -> ForkingPathsAudit:
    """Audit a single run for prior cohort-peeking and forking-paths selection bias."""
    index = _AuditIndex(data)
    target_run = index.runs_by_id.get(target_run_id)
    if target_run is None:
        raise KeyError(f"Unknown target_run_id: {target_run_id!r}")
    verified_splits, rejected_splits = _collect_verified_splits(index)
    if target_run.purpose != "confirmatory":
        target_split, target_fold, split_rejections = _resolve_target_split_binding(
            index, target_run, verified_splits, rejected_splits
        )
        return ForkingPathsAudit(
            session_id=data.session_id,
            target_run_id=target_run.run_id,
            target_branch_id=target_run.branch_id,
            target_aim_id=target_run.aim_id,
            target_kernel_id=target_run.kernel_id,
            target_purpose=target_run.purpose,
            requires_l1_cap=False,
            max_supported_tier="L1",
            holds=(),
            selection_bias_disclosure=None,
            prior_outcome_revealing_count=0,
            unexempted_peeking_count=0,
            exploratory_peeking_count=0,
            retired_branch_peeking_count=0,
            outcome_blind_prior_count=0,
            active_confirmatory_peer_count=0,
            unexempted_peeking_runs=(),
            exempt_prior_runs=(),
            countsplit_proof=CountSplitProof(
                verified=target_split is not None,
                split_run_id=target_split.run.run_id if target_split is not None else None,
                target_fold=target_fold,
                exempt_prior_run_ids=(),
                rejection_reasons=tuple(split_rejections),
            ),
            e4_protocol_proof=E4ProtocolProof(verified=False),
        )
    return _audit_confirmatory_run(index, target_run, verified_splits, rejected_splits)


def summarize_session_forking_paths(data: ForkingPathsInput) -> SessionForkingPathsSummary:
    """Summarize forking-paths exploration and confirmatory L1 caps across a session."""
    index = _AuditIndex(data)
    verified_splits, rejected_splits = _collect_verified_splits(index)

    completed_runs = sum(1 for r in data.runs if r.status == "completed")
    exposures = [r for r in data.runs if _possible_exposure(index, r)]
    unresolved = tuple(sorted(r.run_id for r in exposures if not is_outcome_revealing_run(r)))
    outcome_revealing_runs = len(exposures)
    outcome_blind_runs = sum(
        1
        for r in data.runs
        if _run_produced_results(r)
        and classify_kernel(r.kernel_id, execution_lane=r.execution_lane) == "outcome_blind"
    )
    exploratory_or_runs = sum(
        1
        for r in exposures
        if r.purpose == "exploratory" or r.execution_lane == "tier2_exploratory"
    )
    retired_or_runs = sum(1 for r in exposures if index.branch_status(r.branch_id) == "retired")

    confirmatory_runs = sorted(
        (r for r in data.runs if r.purpose == "confirmatory" and _run_produced_results(r)),
        key=_run_sort_key,
    )
    audits = tuple(
        _audit_confirmatory_run(index, run, verified_splits, rejected_splits)
        for run in confirmatory_runs
    )
    flagged = tuple(a.target_run_id for a in audits if a.requires_l1_cap)
    clean = tuple(a.target_run_id for a in audits if not a.requires_l1_cap)
    any_cap = bool(flagged)
    disclosure: str | None = None
    if any_cap:
        flagged_str = ", ".join(flagged)
        disclosure = (
            f"Session {data.session_id} has {len(flagged)} confirmatory runs capped at L1 "
            f"due to possible prior cohort exposure ({flagged_str}). Interpretation is conditional "
            "on exploration and selection."
        )

    return SessionForkingPathsSummary(
        session_id=data.session_id,
        total_runs=len(data.runs),
        completed_runs=completed_runs,
        non_completed_runs_excluded=len(data.runs) - outcome_revealing_runs - outcome_blind_runs,
        unresolved_access_run_ids=unresolved,
        outcome_revealing_runs=outcome_revealing_runs,
        outcome_blind_runs=outcome_blind_runs,
        exploratory_outcome_revealing_runs=exploratory_or_runs,
        retired_branch_outcome_revealing_runs=retired_or_runs,
        retired_branch_count=sum(1 for b in data.branches if b.status == "retired"),
        active_branch_count=sum(1 for b in data.branches if b.status == "active"),
        verified_countsplit_runs=tuple(vs.run.run_id for vs in verified_splits),
        flagged_confirmatory_run_ids=flagged,
        clean_confirmatory_run_ids=clean,
        any_l1_cap_active=any_cap,
        confirmatory_audits=audits,
        disclosure=disclosure,
    )
