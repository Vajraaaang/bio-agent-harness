"""Prospective research aims and receipt-backed revisions in the scientific ledger."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    StringConstraints,
    TypeAdapter,
    model_serializer,
    model_validator,
)

from devbench.adaptive.models import AdaptiveRecord
from devbench.core._hashing import canonical_sha256
from devbench.core.thesis_blinded_review import (
    BlindedAimAssessment,
    BlindedAimSubject,
    BlindedReviewVerifier,
    panel_projection,
    review_metrics,
)
from devbench.engine.epistemic_graph import add_edge, invalidation_record
from devbench.engine.partition_authority import PartitionAuthority, embargoed
from devbench.engine.scientific_authority import (
    _check_lineage,
    _projection_event,
    append_scientific_projection_event,
    load_scientific_projection,
    require_same_ledger_transaction,
)
from devbench.engine.workflow_operations import (
    OperationBlocked,
    OperationConflict,
    WorkflowOperationLedger,
    _digest,
    _json,
)

from .adaptive_workflow import AdaptiveWorkflow
from .adaptive_workflow_state import Digest, Identity
from .adaptive_workflow_state import _State as AdaptiveState

_STREAM = "thesis_aims"
_FORMAT = "devbench.thesis-aim-lifecycle/1"
OUTCOME_DISPOSITIONS = {
    "supported": "supported_confirmatory",
    "no_significant_finding": "negative_finding",
    "provisional_exploratory": "provisional_exploratory",
    "refused": "scientific_refusal",
    "unresolved": "awaiting_information",
}
_BASIS_PREFIX = "thesis-aim:"
_POSITIVE_OUTCOMES = frozenset({"supported", "no_significant_finding"})

Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
]
AimKind = Literal["confirmatory", "exploratory"]
OutcomeStatus = Literal[
    "supported",
    "no_significant_finding",
    "unresolved",
    "refused",
    "failed",  # Historical operational failures remain available to replay.
    "provisional_exploratory",
]
_Document = dict[str, Any]


class AimRequirement(AdaptiveRecord):
    """Retain requirement identity and value without copying the source text."""

    name: Identity
    value_sha256: Digest
    origin: Literal[
        "user_prespecified",
        "operator_approved",
        "assistant_proposed",
        "fixture_default",
        "derived",
    ]
    source_sha256: Digest


class ResearchAimSpec(AdaptiveRecord):
    """Scientific framing supplied with a new or revised research question."""

    inference_class: Literal[
        "B1",
        "B2",
        "B3",
        "B4",
        "B5",
        "B6",
        "B7",
        "B8",
        "B9",
        "B10",
        "B11",
        "B12",
        "B_OPEN",
    ]
    target_estimand: Text
    biological_unit: Text
    unit_independence_status: Literal["observed", "declared", "unknown"]
    required_measurements: tuple[Identity, ...] = Field(min_length=1)
    epistemic_designation: AimKind = "exploratory"
    falsification_criteria: tuple[Text, ...] = Field(min_length=1)
    requirement_sources: tuple[AimRequirement, ...]

    @model_validator(mode="after")
    def validate_criteria(self) -> ResearchAimSpec:
        if len(set(self.falsification_criteria)) < (
            2 if self.inference_class == "B_OPEN" else 1
        ):
            raise ValueError("Open aims require two distinct falsification criteria")
        return self


class CompetingExplanation(AdaptiveRecord):
    explanation_id: Identity
    explanation: Text
    discriminating_check: Text


class AimMultiplicity(AdaptiveRecord):
    """One declared BH testing scope, possibly shared by several aims."""

    family_id: Identity
    aim_ids: tuple[Identity, ...] = Field(min_length=1)
    hypotheses_sha256: Digest
    adjustment: Literal["BH", "BY", "holm", "stageR_OFDR"] = "BH"
    fdr: float = Field(gt=0, lt=1, strict=True)

    @model_validator(mode="after")
    def _order_members(self) -> AimMultiplicity:
        if len(set(self.aim_ids)) != len(self.aim_ids):
            raise ValueError("A multiplicity family requires distinct aim identities")
        object.__setattr__(self, "aim_ids", tuple(sorted(self.aim_ids)))
        return self


class AimDefinition(AdaptiveRecord):
    aim_id: Identity
    kind: AimKind
    question: Text
    estimand: Text
    input_sha256s: tuple[Digest, ...] = Field(default=(), max_length=16)
    depends_on: tuple[Identity, ...] = Field(default=(), max_length=16)
    evaluation_sha256s: tuple[Digest, ...] = Field(default=(), max_length=16)
    multiplicity: AimMultiplicity | None = None
    competing_explanations: tuple[CompetingExplanation, ...] = Field(
        default=(), max_length=8
    )
    requirement_sources: tuple[AimRequirement, ...] = Field(default=(), max_length=16)
    research_spec: ResearchAimSpec | None = None
    blinded_review_required: bool = Field(default=False, strict=True)

    @model_serializer(mode="wrap")
    def retain_legacy_aim_digest(self, handler):
        data = handler(self)
        if self.research_spec is None:
            data.pop("research_spec", None)
        if not self.blinded_review_required:
            data.pop("blinded_review_required", None)
        return data

    @model_validator(mode="after")
    def _scope(self) -> AimDefinition:
        if (spec := self.research_spec) and (
            spec.target_estimand != self.estimand
            or spec.epistemic_designation != self.kind
            or spec.requirement_sources != self.requirement_sources
        ):
            raise ValueError(
                "Structured research scope must match its retained aim definition"
            )
        groups = (
            self.input_sha256s,
            self.evaluation_sha256s,
            self.depends_on,
            tuple(row.explanation_id for row in self.competing_explanations),
            tuple(row.name for row in self.requirement_sources),
        )
        if any(len(set(group)) != len(group) for group in groups):
            raise ValueError(
                "Research aim identities must be distinct within each scope"
            )
        if self.kind == "exploratory":
            if self.multiplicity is not None or self.evaluation_sha256s:
                raise ValueError(
                    "Exploratory aims cannot claim confirmatory multiplicity"
                )
        elif (
            self.multiplicity is None
            or self.aim_id not in self.multiplicity.aim_ids
            or not self.evaluation_sha256s
            or not set(self.evaluation_sha256s) <= set(self.input_sha256s)
        ):
            raise ValueError(
                "Confirmatory aims require an exact evaluation and multiplicity scope"
            )
        return self


class AimApproval(AdaptiveRecord):
    actor: Identity
    rationale: Text
    approved_at: int = Field(gt=0)
    aim_sha256: Digest


class AimEvidence(AdaptiveRecord):
    """A current accepted artifact or the retained receipt of a failed step."""

    step_id: Identity
    receipt_sha256: Digest
    artifact_sha256: Digest | None = None


class AimOutcome(AdaptiveRecord):
    status: OutcomeStatus
    rationale: Text
    evidence: tuple[AimEvidence, ...] = Field(default=(), max_length=16)
    uncertainty: Text

    @model_validator(mode="after")
    def _require_evidence(self) -> AimOutcome:
        if self.status in _POSITIVE_OUTCOMES | {"provisional_exploratory"} and (
            not self.evidence
            or any(ref.artifact_sha256 is None for ref in self.evidence)
        ):
            raise ValueError("A finding or negative result requires accepted artifacts")
        return self


class ExplanationAssessment(AdaptiveRecord):
    explanation_id: Identity
    conclusion: Literal["supported", "weakened", "inconclusive"]
    evidence: AimEvidence
    rationale: Text
    probe_receipt_sha256: Digest | None = Field(
        default=None, exclude_if=lambda x: x is None
    )
    infeasibility_reason: Text | None = Field(
        default=None, exclude_if=lambda x: x is None
    )


class AimBinding(AdaptiveRecord):
    aim_id: Identity
    version: int = Field(gt=0)
    aim_sha256: Digest
    basis_id: Identity
    basis_sha256: Digest
    kind: AimKind
    multiplicity: AimMultiplicity | None


class _BlindedAimPanel(AdaptiveRecord):
    subject: BlindedAimSubject
    evidence: tuple[AimEvidence, ...] = Field(min_length=1, max_length=16)
    assessments: tuple[BlindedAimAssessment, ...] = Field(default=(), max_length=8)

    def public_state(self) -> _Document:
        return panel_projection(self.subject, self.assessments)


class _Aim(AdaptiveRecord):
    definition: AimDefinition
    version: int = Field(default=1, gt=0)
    approval: AimApproval | None = None
    outcome: AimOutcome | None = None
    assessed_explanations: tuple[ExplanationAssessment, ...] = ()
    invalidated_by: Identity | None = None
    review_panel: _BlindedAimPanel | None = None

    @model_serializer(mode="wrap")
    def retain_legacy_event_encoding(self, handler):
        data = handler(self)
        if self.review_panel is None:
            data.pop("review_panel", None)
        return data


class _Projection(AdaptiveRecord):
    aims: dict[str, _Aim] = Field(default_factory=dict)
    family_locks: dict[str, Digest] = Field(default_factory=dict)
    history: list[_Document] = Field(default_factory=list)


def _apply_event(state: _Projection, row: _Document) -> None:
    record = row["record"]
    event = record["state"]
    if record["event"] != _STREAM or event["format"] != _FORMAT:
        raise OperationConflict("Unexpected research aim event")
    changed = _Aim.model_validate(event["aim"])
    identity = changed.definition.aim_id
    state.aims[identity] = changed
    state.history.append(
        {
            **{
                key: event[key]
                for key in (
                    "action",
                    "invalidated",
                    "actor",
                    "rationale",
                    "recorded_at",
                )
            },
            "revision": row["revision"],
            "aim_id": identity,
            "aim_version": changed.version,
            "aim_sha256": canonical_sha256(changed.definition.model_dump(mode="json")),
            **(
                {"outcome": event["aim"]["outcome"]}
                if event["action"] == "outcome"
                else {}
            ),
            **_review_history_transition(event["action"], changed.review_panel),
        }
    )
    for other in event["invalidated"]:
        state.aims[other] = state.aims[other].model_copy(
            update={"invalidated_by": identity}
        )
    if event["action"] == "approve" and (family := changed.definition.multiplicity):
        state.family_locks[family.family_id] = canonical_sha256(
            family.model_dump(mode="json")
        )


def _review_history_transition(action: str, panel: _BlindedAimPanel | None):
    if action == "review_opened" and panel is not None:
        return {"review_subject": panel.subject.model_dump(mode="json")}
    if action == "review_assessed" and panel is not None:
        return {"review_assessment": panel.assessments[-1].model_dump(mode="json")}
    return {}


def _basis_id(aim: _Aim) -> str:
    return _BASIS_PREFIX + canonical_sha256([aim.definition.aim_id, aim.version])


def _binding(aim: _Aim) -> AimBinding:
    if aim.approval is None or aim.invalidated_by is not None:
        raise OperationBlocked("thesis_aim_approval_or_revision_required")
    return AimBinding(
        aim_id=aim.definition.aim_id,
        version=aim.version,
        aim_sha256=aim.approval.aim_sha256,
        basis_id=_basis_id(aim),
        basis_sha256=canonical_sha256(aim.approval.model_dump(mode="json")),
        kind=aim.definition.kind,
        multiplicity=aim.definition.multiplicity,
    )


def _lookup_aim(state: _Projection, identity: str) -> _Aim:
    try:
        return state.aims[identity]
    except KeyError as error:
        raise OperationConflict("Research aim is unregistered") from error


def _validate_dependencies(state: _Projection, proposed: AimDefinition) -> None:
    edges = {
        identity: aim.definition.depends_on for identity, aim in state.aims.items()
    }
    edges[proposed.aim_id] = proposed.depends_on
    if set(proposed.depends_on) - edges.keys():
        raise ValueError("A research aim requires registered dependencies")
    remaining = set(edges)
    while remaining:
        ready = {key for key in remaining if remaining.isdisjoint(edges[key])}
        if not ready:
            raise ValueError("Research aims require acyclic dependencies")
        remaining -= ready


def _require_frozen_family(state: _Projection, definition: AimDefinition) -> None:
    family = definition.multiplicity
    if family is None:
        return
    frozen = state.family_locks.get(family.family_id)
    if frozen is not None and frozen != canonical_sha256(
        family.model_dump(mode="json")
    ):
        raise OperationConflict("A frozen family cannot change its scope")


def _check_family_members(state: _Projection, aim: _Aim, *, all_approved: bool) -> None:
    if (family := aim.definition.multiplicity) is None:
        return
    for identity in family.aim_ids:
        member = state.aims.get(identity)
        if (
            member is None
            or member.definition.multiplicity != family
            or member.invalidated_by is not None
        ):
            raise OperationBlocked("thesis_confirmatory_family_scope_incomplete")
        if all_approved and member.approval is None:
            raise OperationBlocked("thesis_confirmatory_family_approval_incomplete")


def _invalidated(state: _Projection, origin: str) -> list[str]:
    affected = {origin}
    while True:
        dependent = {
            key
            for key, item in state.aims.items()
            if affected.intersection(item.definition.depends_on)
            or (
                item.definition.multiplicity is not None
                and affected.intersection(item.definition.multiplicity.aim_ids)
            )
        }
        if dependent <= affected:
            # An unapproved proposal has no acquired evidence to invalidate.
            return sorted(
                key
                for key in affected - {origin}
                if state.aims[key].approval is not None
            )
        affected |= dependent


@dataclass(frozen=True, slots=True)
class _EvidenceContext:
    workflow: AdaptiveWorkflow
    db: Connection
    adaptive: AdaptiveState


def _daemon_evidence(ref, context):
    node = context.adaptive.nodes.get(ref.step_id)
    return ref.step_id.startswith("plugin-") and (
        node is None or node.profile.profile_id == "daemon-frozen-plan"
    )


def _verify_evidence(ref: AimEvidence, aim: _Aim, context: _EvidenceContext) -> None:
    if aim.definition.kind == "confirmatory" and _daemon_evidence(ref, context):
        from devbench.mcp.aim_evidence import verify_confirmatory_evidence

        verify_confirmatory_evidence(
            context.db,
            context.workflow.lineage_id,
            aim.definition.aim_id,
            aim.version,
            ref,
        )
        return
    adaptive = context.adaptive
    if ref.step_id not in adaptive.nodes:
        raise OperationBlocked("thesis_aim_evidence_step_unregistered")
    current = adaptive.outcome(ref.step_id)
    if current is None:
        raise OperationBlocked("thesis_aim_evidence_receipt_stale")
    envelope = adaptive.dispatches[current["attempt_id"]]["envelope"]
    binding = _binding(aim)
    provenance = envelope["basis"].get(binding.basis_id)
    direct = {ref["basis_id"] for ref in envelope["step"]["basis"]}
    if (
        binding.basis_id not in direct
        or provenance is None
        or provenance["sha256"] != binding.basis_sha256
    ):
        raise OperationBlocked("thesis_aim_evidence_wrong_approval_basis")
    current = _bind_evidence_receipt(ref, context, current, envelope)
    if ref.artifact_sha256 is None and current["status"] == "failed":
        return
    _verify_artifact(ref, aim, adaptive, current, envelope)


def _bind_evidence_receipt(
    ref: AimEvidence,
    context: _EvidenceContext,
    current: _Document,
    envelope: _Document,
) -> _Document:
    if current["receipt_sha256"] == ref.receipt_sha256:
        return current
    if "joint_bh" not in envelope.get("thesis_scope", {}):
        raise OperationBlocked("thesis_aim_evidence_receipt_stale")
    from .thesis_joint_bh_release import current_joint_bh_release

    release, aim_id = current_joint_bh_release(
        context.workflow, context.db, context.adaptive, current, claim=False
    )
    if release.receipt_sha256() != ref.receipt_sha256:
        raise OperationBlocked("thesis_aim_evidence_receipt_stale")
    return {
        **current,
        "outputs": {"result": release.outputs[aim_id].model_dump(mode="json")},
    }


def _verify_artifact(ref, aim, adaptive, current, envelope) -> None:
    admitted = {"qualified_inference", "admitted_research_inference"}
    node = adaptive.nodes[ref.step_id]
    if (
        current["status"] != "succeeded"
        or node.branch_id in adaptive.retired
        or ref.step_id in adaptive.holds
        or (ref.step_id, adaptive.generations[ref.step_id]) in adaptive.claim_stale
    ):
        raise OperationBlocked("thesis_aim_evidence_not_current")
    for item in current["outputs"].values():
        if item["sha256"] == ref.artifact_sha256 and (
            item["version_id"] not in adaptive.stale_versions
        ):
            if aim.definition.kind != "confirmatory":
                return
            pins = {pin["sha256"] for pin in envelope["pins"]}
            if (
                set(item["permitted_uses"]) & admitted
                and envelope["step"]["purpose"] in admitted
                and set(aim.definition.evaluation_sha256s) <= pins
            ):
                return
    raise OperationBlocked("thesis_aim_evidence_artifact_unadmitted")


def _claim_stale(aim: _Aim, context: _EvidenceContext) -> bool:
    if not context.db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='aim_epistemic_state'"
    ).fetchone():
        return False
    return (
        context.db.execute(
            "SELECT 1 FROM aim_epistemic_state WHERE lineage_id=? AND aim_id=? "
            "AND aim_version=? AND invalidated_by_basis IS NOT NULL",
            (context.workflow.lineage_id, aim.definition.aim_id, aim.version),
        ).fetchone()
        is not None
    )


def _outcome_current(aim: _Aim, context: _EvidenceContext) -> bool:
    if (
        aim.outcome is None
        or aim.invalidated_by is not None
        or _claim_stale(aim, context)
    ):
        return False
    try:
        if aim.outcome.status in _POSITIVE_OUTCOMES:
            _require_blinded_outcome(aim, aim.outcome, context)
        _check_outcome_evidence(aim, aim.outcome, context)
    except OperationBlocked:
        return False
    return True


def _require_blinded_outcome(aim: _Aim, outcome: AimOutcome, context=None) -> None:
    if not aim.definition.blinded_review_required:
        return
    panel = aim.review_panel
    if panel is None:
        if (
            context
            and len(outcome.evidence) == 1
            and outcome.evidence[0].step_id.startswith("plugin-")
        ):
            from devbench.mcp.critic import RELEASE, current_review
            from devbench.mcp.review_evidence import frozen

            plan = frozen(
                context.db,
                context.workflow.lineage_id,
                outcome.evidence[0].step_id.removeprefix("plugin-"),
                aim.definition.aim_id,
                aim.version,
            )
            bound = current_review(
                context.db,
                plan,
                RELEASE,
                canonical_sha256(outcome.model_dump(mode="json")),
            )
            if bound and bound["review"]["status"] == "passed":
                return
        raise OperationBlocked("thesis_blinded_review_required")
    outcome_digest = canonical_sha256(outcome.model_dump(mode="json"))
    if panel.subject.outcome_sha256 != outcome_digest:
        raise OperationBlocked("thesis_reviewed_outcome_changed")
    status = panel.public_state()["status"]
    if status != "passed":
        raise OperationBlocked("thesis_blinded_review_" + status)


def _verify_explanation_evidence(
    assessment: ExplanationAssessment,
    aim: _Aim,
    context: _EvidenceContext,
) -> None:
    node = context.adaptive.nodes.get(assessment.evidence.step_id)
    if node is not None and node.branch_id in context.adaptive.retired:
        raise OperationBlocked("thesis_aim_evidence_not_current")
    if assessment.probe_receipt_sha256 is not None:
        receipt = current_probe_receipt(
            context.db, context.workflow.lineage_id, assessment.probe_receipt_sha256
        )
        result = receipt["result"]
        if (
            receipt["aim_id"] != aim.definition.aim_id
            or receipt["aim_version"] != aim.version
            or receipt["explanation_id"] != assessment.explanation_id
            or receipt["evidence"] != assessment.evidence.model_dump(mode="json")
            or result["conclusion"] != assessment.conclusion
            or result["infeasibility_reason"] != assessment.infeasibility_reason
        ):
            raise OperationBlocked("thesis_probe_conclusion_mismatch")
        if _daemon_evidence(assessment.evidence, context):
            from devbench.mcp.aim_evidence import verify_descriptive_evidence

            verify_descriptive_evidence(
                context.db,
                context.workflow.lineage_id,
                aim.definition.aim_id,
                aim.version,
                assessment.evidence,
            )
            return
    _verify_evidence(assessment.evidence, aim, context)


def _stale_explanation_evidence(aim: _Aim, context: _EvidenceContext) -> dict[str, str]:
    stale = {}
    for assessment in aim.assessed_explanations:
        try:
            _verify_explanation_evidence(assessment, aim, context)
        except OperationBlocked as error:
            stale[assessment.explanation_id] = error.state
    return stale


def _check_competing_explanations(aim: _Aim, context: _EvidenceContext) -> None:
    declared = {item.explanation_id for item in aim.definition.competing_explanations}
    assessed = {item.explanation_id for item in aim.assessed_explanations}
    if declared - assessed:
        raise OperationBlocked("thesis_aim_competing_explanations_unassessed")
    if _stale_explanation_evidence(aim, context):
        raise OperationBlocked("thesis_aim_competing_explanation_evidence_stale")


def _check_positive_evidence(
    aim: _Aim,
    evidence: Sequence[AimEvidence],
    context: _EvidenceContext,
) -> None:
    for reference in evidence:
        _verify_evidence(reference, aim, context)
        if aim.definition.blinded_review_required and (
            reference.artifact_sha256 is None
            or embargoed(context.db, reference.artifact_sha256)
        ):
            raise OperationBlocked("thesis_blinded_review_evidence_unavailable")
    if aim.definition.kind == "confirmatory" and not any(
        _daemon_evidence(reference, context)
        or context.adaptive.nodes[reference.step_id].primary
        for reference in evidence
    ):
        raise OperationBlocked("thesis_aim_primary_evidence_required")
    _check_competing_explanations(aim, context)


def _check_outcome_evidence(aim: _Aim, outcome: AimOutcome, context) -> None:
    if outcome.status in _POSITIVE_OUTCOMES:
        _check_positive_evidence(aim, outcome.evidence, context)
    else:
        for reference in outcome.evidence:
            node = context.adaptive.nodes.get(reference.step_id)
            if (
                outcome.status == "provisional_exploratory"
                and reference.step_id.startswith("plugin-")
                and (node is None or node.profile.profile_id == "daemon-frozen-plan")
            ):
                from devbench.mcp.aim_evidence import verify_descriptive_evidence

                verify_descriptive_evidence(
                    context.db,
                    context.workflow.lineage_id,
                    aim.definition.aim_id,
                    aim.version,
                    reference,
                )
            else:
                _verify_evidence(reference, aim, context)


def _review_contributors(state, aim, context, evidence, opener) -> set[str]:
    contributors = {opener, aim.approval.actor}
    contributors.update(
        row["actor"]
        for row in state.history
        if row["aim_id"] == aim.definition.aim_id
        and row["aim_version"] == aim.version
        and row["actor"] is not None
    )
    for assessment in aim.assessed_explanations:
        if assessment.probe_receipt_sha256:
            receipt = current_probe_receipt(
                context.db, context.workflow.lineage_id, assessment.probe_receipt_sha256
            )
            contributors.add(receipt["actor"])
    for ref in (*evidence, *(item.evidence for item in aim.assessed_explanations)):
        if _daemon_evidence(ref, context):
            for author, approver in context.db.execute(
                """SELECT COALESCE(json_extract(p.plan_json,'$.author_id'),
                                'mcp-scientist'), a.actor_id
                   FROM mcp_frozen_plans p LEFT JOIN scientific_plan_approvals a
                   USING(session_id,plan_id,plan_sha256)
                   WHERE p.session_id=? AND p.plan_id=?""",
                (context.workflow.lineage_id, ref.step_id.removeprefix("plugin-")),
            ):
                contributors.add(author)
                if approver:
                    contributors.add(approver)
            continue
        result = context.adaptive.outcome(ref.step_id)
        dispatch = context.adaptive.dispatches[result["attempt_id"]]
        contributors.add(dispatch["envelope"]["actor"])
    return {actor.casefold() for actor in contributors}


def _check_dependencies(
    state: _Projection, aim: _Aim, context: _EvidenceContext
) -> None:
    pending = list(aim.definition.depends_on)
    visited = set()
    while pending:
        identity = pending.pop()
        if identity in visited:
            continue
        parent = _lookup_aim(state, identity)
        if (
            parent.outcome is None
            or parent.outcome.status
            not in _POSITIVE_OUTCOMES | {"provisional_exploratory"}
            or not _outcome_current(parent, context)
        ):
            raise OperationBlocked("thesis_aim_dependency_not_current")
        visited.add(identity)
        pending.extend(parent.definition.depends_on)


def _load_aims(db, lineage):
    return load_scientific_projection(
        db,
        lineage,
        _STREAM,
        initial=_Projection,
        apply=_apply_event,
        restore=_Projection.model_validate,
    )


def _active_aim_count(state):
    return sum(
        aim.outcome is None and aim.invalidated_by is None
        for aim in state.aims.values()
    )


def _budget(db, lineage):
    db.execute(
        "INSERT OR IGNORE INTO "
        "investigation_metadata(lineage_id,privacy_floor,updated_revision) "
        "VALUES (?,'private',0)",
        (lineage,),
    )
    row = db.execute(
        "SELECT max_aims,max_aim_revisions FROM investigation_metadata WHERE "
        "lineage_id=?",
        (lineage,),
    ).fetchone()
    return {"max_aims": row[0], "max_aim_revisions": row[1]}


def _evidence_edges(db, lineage, evidence, target, key, use):
    from .thesis_joint_bh_release import cited_pooled_version

    yield "step", evidence.step_id, target, key, use
    version = cited_pooled_version(db, lineage, evidence)
    if version:
        yield "artifact", version, target, key, use


def _aim_edges(db, lineage, aim):
    definition = aim.definition
    key = definition.aim_id
    yield "basis", _basis_id(aim), "aim", key, "compute"
    for parent in definition.depends_on:
        yield "aim", parent, "aim", key, "compute"
    if family := definition.multiplicity:
        yield "aim", key, "joint_bh_family", family.family_id, "multiplicity"
    for evidence in aim.outcome.evidence if aim.outcome else ():
        yield from _evidence_edges(db, lineage, evidence, "aim", key, "compute")
    for assessment in aim.assessed_explanations:
        # An open aim can replace a stale assessment. A closed outcome and any
        # review of it depend on all the assessments used for the conclusion.
        explanation = "explanation:" + canonical_sha256(
            [key, aim.version, assessment.model_dump(mode="json")]
        )
        yield from _evidence_edges(
            db, lineage, assessment.evidence, "artifact", explanation, "compute"
        )
        if aim.outcome:
            yield "artifact", explanation, "aim", key, "claim"
        if aim.review_panel:
            yield (
                "artifact",
                explanation,
                "critic_review",
                aim.review_panel.subject.sha256(),
                "claim",
            )
    if panel := aim.review_panel:
        yield "aim", key, "critic_review", panel.subject.sha256(), "claim"
        for evidence in panel.evidence:
            yield from _evidence_edges(
                db, lineage, evidence, "critic_review", panel.subject.sha256(), "claim"
            )


def _remove_aim_edges(db, lineage, aim):
    # Delete only the superseded version's current dependency index. The immutable
    # aim event, approvals, and past results remain in scientific_records.
    db.executemany(
        "DELETE FROM dependency_edges WHERE lineage_id=? AND source_kind=? "
        "AND source_id=? AND target_kind=? AND target_id=? AND edge_use=?",
        ((lineage, *edge) for edge in _aim_edges(db, lineage, aim)),
    )


def _project_aim(db, lineage, aim, action, revision):
    key = aim.definition.aim_id
    spec = aim.definition.research_spec
    if action in {"propose", "revise", "backfill"}:
        db.execute(
            """INSERT INTO aim_epistemic_state(
              lineage_id,aim_id,aim_version,inference_class,epistemic_state,claim_tier,
              invalidated_by_basis,updated_revision) VALUES (?,?,?,?,'E0','none',?,?)
              ON CONFLICT(lineage_id,aim_id) DO UPDATE SET
              aim_version=excluded.aim_version,
              inference_class=excluded.inference_class,
              epistemic_state='E0',claim_tier='none',
              ai_critic_verified=0,l3_corroboration_basis='none',disposition=NULL,
              primary_branch_id=NULL,invalidated_by_basis=excluded.invalidated_by_basis,
              updated_revision=excluded.updated_revision""",
            (
                lineage,
                key,
                aim.version,
                spec.inference_class if spec else "B_OPEN",
                aim.invalidated_by,
                revision,
            ),
        )
    else:
        db.execute(
            "UPDATE aim_epistemic_state SET updated_revision=? WHERE lineage_id=? "
            "AND aim_id=?",
            (revision, lineage, key),
        )
    if (
        aim.outcome
        and not aim.invalidated_by
        and (
            spec
            or aim.definition.kind != "confirmatory"
            or aim.outcome.status not in _POSITIVE_OUTCOMES
        )
        and (disposition := OUTCOME_DISPOSITIONS.get(aim.outcome.status))
    ):
        # Preserve exploratory claim ceilings on migration.
        if (
            not spec
            and aim.definition.kind == "exploratory"
            and aim.outcome.status in _POSITIVE_OUTCOMES
        ):
            disposition = "provisional_exploratory"
        phase = (
            "E_ABSTAIN"
            if disposition in {"awaiting_information", "scientific_refusal"}
            else "E6"
        )
        db.execute(
            "UPDATE aim_epistemic_state SET disposition=?,epistemic_state=? WHERE "
            "lineage_id=? AND aim_id=?",
            (disposition, phase, lineage, key),
        )
    if (
        db.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_sessions'").fetchone()
        and db.execute(
            "SELECT 1 FROM mcp_sessions WHERE session_id=?", (lineage,)
        ).fetchone()
    ):
        status = (
            "invalidated"
            if aim.invalidated_by
            else "outcome_recorded"
            if aim.outcome
            else "approved"
            if aim.approval
            else "proposed"
        )
        db.execute(
            """INSERT INTO mcp_aims VALUES (?,?,?,?,?)
                 ON CONFLICT(session_id,aim_id) DO UPDATE SET version=excluded.version,
                      status=excluded.status,body=excluded.body""",
            (
                lineage,
                key,
                aim.version,
                status,
                _json(aim.definition.model_dump(mode="json")),
            ),
        )
    for edge in _aim_edges(db, lineage, aim):
        add_edge(db, lineage, *edge)
    if panel := aim.review_panel:
        view = panel.public_state()
        status = (
            "awaiting_reviews"
            if view["status"] == "awaiting_independent_reviews"
            else view["status"]
        )
        db.execute(
            """INSERT INTO critic_reviews VALUES (?,?,?,?,
              'claim_release_E6','human_expert_panel',?,?,?,?,?)
              ON CONFLICT(lineage_id,review_id) DO UPDATE SET status=excluded.status,
              veto_codes_json=excluded.veto_codes_json,
              updated_revision=excluded.updated_revision
              WHERE critic_reviews.status!='stale_evidence'""",
            (
                lineage,
                panel.subject.sha256(),
                key,
                aim.version,
                panel.subject.sha256(),
                panel.subject.masked_packet_sha256,
                "stale_evidence" if aim.invalidated_by else status,
                _json(sorted(view["veto_codes"])),
                revision,
            ),
        )


def backfill_aim_graph(db: Connection, lineage: str) -> None:
    """Rebuild current edges and snapshot state while preserving sealed v1 events."""
    from .thesis_joint_bh import _project_joint_plan, _read_plan
    from .thesis_joint_bh_release import _decode_release, _project_joint_release

    state, head = _load_aims(db, lineage)
    for aim in state.aims.values():
        _project_aim(db, lineage, aim, "backfill", head.revision)
    for entry in state.history:
        if "review_subject" not in entry:
            continue
        subject = BlindedAimSubject.model_validate(entry["review_subject"])
        current = state.aims[subject.aim_id]
        if current.version == subject.aim_version:
            continue
        db.execute(
            """INSERT OR IGNORE INTO critic_reviews VALUES (
                   ?,?,?,?,'claim_release_E6','human_expert_panel',?,?,
                   'stale_evidence','[]',?)""",
            (
                lineage,
                subject.sha256(),
                subject.aim_id,
                subject.aim_version,
                subject.sha256(),
                subject.masked_packet_sha256,
                head.revision,
            ),
        )
    rows = db.execute(
        "SELECT json_extract(payload,'$.state.plan.family_id') FROM scientific_records "
        "WHERE lineage_id=? AND record_id GLOB 'thesis-joint-bh-*' "
        "AND json_extract(payload,'$.event')='thesis_joint_bh_plan'",
        (lineage,),
    )
    for (family_id,) in rows:
        _, retained, _ = _read_plan(db, lineage, family_id)
        if retained:
            _project_joint_plan(db, lineage, retained.plan)
    from .thesis_joint_bh import read_joint_event

    for (key,) in db.execute(
        "SELECT record_id FROM scientific_records WHERE lineage_id=? AND record_id "
        "GLOB "
        "'thesis-joint-bh-result-*'",
        (lineage,),
    ):
        row = read_joint_event(db, lineage, key)
        if row is None:
            raise OperationConflict("Joint BH release disappeared during migration")
        _project_joint_release(db, _decode_release(row))


class ThesisAimLifecycle:
    """Bind research aims to the adaptive workflow's ledger and outbox."""

    def __init__(
        self,
        ledger: WorkflowOperationLedger,
        lineage_id: str,
        *,
        authorize_operator: Callable[[str], bool] | None = None,
        user_requirements: Sequence[_Document] = (),
        verify_blinded_review: BlindedReviewVerifier | None = None,
    ) -> None:
        _check_lineage(lineage_id)
        self.ledger = ledger
        self.authority = ledger.scientific
        self.lineage_id = lineage_id
        self.workflow = AdaptiveWorkflow(ledger, lineage_id)
        self._authorize_operator = authorize_operator
        self._verify_blinded_review = verify_blinded_review
        self._user_requirements = self._retained_requirements(user_requirements)

    @staticmethod
    def _retained_requirements(requirements: Sequence[_Document]) -> dict[str, tuple]:
        if not requirements:
            return {}
        from devbench.analysis.method_planner_contract import validate_planning_metadata

        checked = validate_planning_metadata(
            user_parameter_requirements=list(requirements),
        )["user_parameter_requirements"]
        return {
            row["name"]: (canonical_sha256(row["value"]), canonical_sha256(row))
            for row in checked
        }

    def _actor(self, actor: str, rationale: str) -> tuple[str, str]:
        actor = TypeAdapter(Identity).validate_python(actor)
        rationale = TypeAdapter(Text).validate_python(rationale)
        if (
            self._authorize_operator is None
            or self._authorize_operator(actor) is not True
        ):
            raise PermissionError("Research aim changes require an authorized operator")
        return actor, rationale

    def _projection(self, db: Connection):
        state, head = _load_aims(db, self.lineage_id)
        # Inert inspection of a v1 ledger never creates or migrates tables.
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='aim_epistemic_state'"
        ).fetchone():
            for key, version, phase, basis in db.execute(
                "SELECT aim_id,aim_version,epistemic_state,invalidated_by_basis FROM "
                "aim_epistemic_state "
                "WHERE lineage_id=? AND invalidated_by_basis IS NOT NULL",
                (self.lineage_id,),
            ):
                aim = state.aims.get(key)
                if aim and aim.version == version and not aim.invalidated_by:
                    if phase == "E3":
                        record = invalidation_record(db, self.lineage_id, "aim", key)
                        impact = record["record"]["state"] if record else {}
                        if (
                            impact.get("use") == "claim"
                            and impact.get("basis") == basis
                        ):
                            continue
                    state.aims[key] = aim.model_copy(update={"invalidated_by": basis})
        return state, head

    def _change(
        self,
        action: str,
        build: Callable,
        *,
        expected_revision: int | None,
        connection: Connection | None,
        actor: str | None = None,
        rationale: str | None = None,
        evidence_sha256: str | None = None,
    ) -> int:
        self.ledger._writable()
        _check_lineage(self.lineage_id, expected_revision)
        if connection is not None:
            require_same_ledger_transaction(connection, self.ledger)
        transaction = (
            self.authority._execution_tx(self.lineage_id)
            if connection is None
            else nullcontext(connection)
        )
        with transaction as db:
            current = self.authority._revision(db, self.lineage_id)
            if (
                current == 0
                or expected_revision is not None
                and current != expected_revision
            ):
                raise OperationConflict(
                    "Research aim mutation requires a current revision"
                )
            state, head = self._projection(db)
            snapshot = head.snapshot(
                lambda: _load_aims(db, self.lineage_id)[0].model_dump(mode="json")
            )
            changed, invalidated = build(state, db)
            event = {
                "format": _FORMAT,
                "action": action,
                "aim": changed.model_dump(mode="json"),
                "invalidated": invalidated,
                "actor": actor,
                "rationale": rationale,
                "recorded_at": time.time_ns(),
            }
            if evidence_sha256 is not None:
                event["evidence_sha256"] = TypeAdapter(Digest).validate_python(
                    evidence_sha256
                )
            record = {
                "kind": "execution_event",
                "event": _STREAM,
                "record_id": "thesis-aim-" + uuid.uuid4().hex,
                "state": event,
                "state_sha256": _digest(_json(event)),
            }
            db.execute("SAVEPOINT thesis_aim_change")
            try:
                if action in {"propose", "revise"}:
                    self._retain_requirements(db, changed.definition)
                self._sync_basis(db, action, state, changed, invalidated)
                revision = append_scientific_projection_event(
                    self.authority,
                    db,
                    self.lineage_id,
                    _STREAM,
                    record,
                    snapshot,
                )
                _project_aim(db, self.lineage_id, changed, action, revision)
                if action in {"propose", "revise"}:
                    revision = self._record_checkpoints(
                        db, state, changed, action, actor, rationale, revision
                    )
                return revision
            except BaseException:
                db.execute("ROLLBACK TO thesis_aim_change")
                raise
            finally:
                db.execute("RELEASE thesis_aim_change")

    def _record_checkpoints(
        self, db, state, changed, action, actor, rationale, revision
    ):
        checkpoint = {
            "aim_id": changed.definition.aim_id,
            "actor": actor,
            "rationale": rationale,
        }
        limits = _budget(db, self.lineage_id)
        if action == "revise":
            count = changed.version - 1
            name = "max_aim_revisions"
            if count == 3:
                revision = self.authority._event(
                    db,
                    self.lineage_id,
                    "aim_revision_audit_checkpoint",
                    {**checkpoint, "revisions": count},
                )
        else:
            count = 1 + _active_aim_count(state)
            name = "max_aims"
        if count == limits[name]:
            revision = self.authority._event(
                db,
                self.lineage_id,
                "aim_budget_checkpoint",
                {
                    **checkpoint,
                    "budget": name,
                    "limit": count,
                    "resumption": "attributed_budget_extension",
                },
            )
        return revision

    def _sync_basis(self, db, action, state, changed, invalidated) -> None:
        if action == "approve":
            binding = _binding(changed)
            self.workflow._event(
                db,
                "basis",
                {
                    "basis_id": binding.basis_id,
                    "kind": "fact",
                    "sha256": binding.basis_sha256,
                },
            )
        elif action == "revise":
            from devbench.engine.epistemic_graph import propagate_invalidation

            before = state.aims[changed.definition.aim_id]
            seeds = [
                ("basis", _basis_id(before), "compute"),
                ("aim", changed.definition.aim_id, "compute"),
            ]
            for identity in (changed.definition.aim_id, *invalidated):
                previous = state.aims[identity]
                if previous.approval is not None:
                    seeds.append(("basis", _basis_id(previous), "compute"))
                    self.workflow._event(
                        db,
                        "basis",
                        {
                            "graph_managed": True,
                            "basis_id": _basis_id(previous),
                            "kind": "fact",
                            "sha256": canonical_sha256(
                                [
                                    "invalidated",
                                    changed.definition.aim_id,
                                    changed.version,
                                    _basis_id(previous),
                                ]
                            ),
                        },
                    )

            propagate_invalidation(db, self.lineage_id, seeds, "aim_revision")
            _remove_aim_edges(db, self.lineage_id, before)

    def extend_budget(
        self,
        *,
        actor,
        rationale,
        max_aims=None,
        max_aim_revisions=None,
        expected_revision=None,
        connection=None,
    ) -> int:
        """Attribute a larger grant to the operator, retaining the previous limits."""
        actor, rationale = self._actor(actor, rationale)
        if connection is not None:
            require_same_ledger_transaction(connection, self.ledger)
        tx = (
            self.authority._execution_tx(self.lineage_id)
            if connection is None
            else nullcontext(connection)
        )
        with tx as db:
            revision = self.authority._revision(db, self.lineage_id)
            if (
                not revision
                or expected_revision is not None
                and expected_revision != revision
            ):
                raise OperationConflict(
                    "Budget extension requires the current lineage revision"
                )
            prior = _budget(db, self.lineage_id)
            grants = dict(prior)
            for name, value in (
                ("max_aims", max_aims),
                ("max_aim_revisions", max_aim_revisions),
            ):
                if value is not None:
                    if type(value) is not int or not prior[name] < value < 2**63:
                        raise ValueError(
                            "Budget extensions require strictly larger integer limits"
                        )
                    grants[name] = value
            if grants == prior:
                raise ValueError("Budget extension requires at least one increase")
            revision = self.authority._event(
                db,
                self.lineage_id,
                "aim_budget_extended",
                {
                    "actor": actor,
                    "rationale": rationale,
                    "prior": prior,
                    "limits": grants,
                },
            )
            db.execute(
                "UPDATE investigation_metadata SET "
                "max_aims=?,max_aim_revisions=?,updated_revision=? WHERE "
                "lineage_id=?",
                (
                    grants["max_aims"],
                    grants["max_aim_revisions"],
                    revision,
                    self.lineage_id,
                ),
            )
            return revision

    def _validate_definition(
        self, state: _Projection, definition: AimDefinition, db: Connection
    ) -> None:
        _validate_dependencies(state, definition)
        _require_frozen_family(state, definition)

    def _retain_requirements(self, db, definition):
        from devbench.engine.epistemic_graph import validate_attribution

        for item in definition.requirement_sources:
            if item.origin != "user_prespecified":
                continue
            key = "requirement:" + item.source_sha256
            supplied = self._user_requirements.get(item.name)
            if supplied == (item.value_sha256, item.source_sha256):
                current = self.workflow._state(db).basis.get(key)
                if current is None:
                    self.workflow._event(
                        db,
                        "basis",
                        {"basis_id": key, "kind": "fact", "sha256": item.source_sha256},
                    )
                    self.authority._event(
                        db,
                        self.lineage_id,
                        "parameter_requirement_retained",
                        {
                            "name": item.name,
                            "origin": item.origin,
                            "value_sha256": item.value_sha256,
                            "fact_sha256": item.source_sha256,
                        },
                    )
            try:
                validate_attribution(
                    db,
                    self.lineage_id,
                    item.name,
                    item.value_sha256,
                    item.source_sha256,
                )
            except ValueError as error:
                raise ValueError(
                    "A user attribution requires an exact retained user requirement "
                    "fact"
                ) from error

    def propose(
        self,
        definition: AimDefinition,
        *,
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        definition = AimDefinition.model_validate(definition)

        def build(state, db):
            if definition.aim_id in state.aims:
                raise OperationConflict(
                    "An existing aim requires an attributed revision"
                )
            if _active_aim_count(state) >= _budget(db, self.lineage_id)["max_aims"]:
                raise OperationBlocked("thesis_aim_budget_extension_required")
            self._validate_definition(state, definition, db)
            return _Aim(definition=definition), []

        return self._change(
            "propose",
            build,
            expected_revision=expected_revision,
            connection=connection,
        )

    def revise(
        self,
        definition: AimDefinition,
        *,
        actor: str,
        rationale: str,
        evidence_sha256: str | None = None,
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        actor, rationale = self._actor(actor, rationale)
        definition = AimDefinition.model_validate(definition)

        def build(state, db):
            old = _lookup_aim(state, definition.aim_id)
            limits = _budget(db, self.lineage_id)
            if (old.outcome or old.invalidated_by) and _active_aim_count(
                state
            ) >= limits["max_aims"]:
                raise OperationBlocked("thesis_aim_budget_extension_required")
            if old.version - 1 >= limits["max_aim_revisions"]:
                raise OperationBlocked("thesis_aim_revision_budget_extension_required")
            if old.definition.blinded_review_required and not (
                definition.blinded_review_required
            ):
                raise OperationBlocked("thesis_blinded_review_requirement_locked")
            self._validate_definition(state, definition, db)
            return _Aim(definition=definition, version=old.version + 1), _invalidated(
                state, definition.aim_id
            )

        return self._change(
            "revise",
            build,
            actor=actor,
            rationale=rationale,
            evidence_sha256=evidence_sha256,
            expected_revision=expected_revision,
            connection=connection,
        )

    def approve(
        self,
        aim_id: str,
        *,
        actor: str,
        rationale: str,
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        actor, rationale = self._actor(actor, rationale)

        def build(state, db):
            aim = _lookup_aim(state, aim_id)
            if aim.approval is not None or aim.invalidated_by is not None:
                raise OperationConflict(
                    "An approved or invalidated aim requires revision"
                )
            _check_family_members(state, aim, all_approved=False)
            if any(
                PartitionAuthority._prior_exposure(db, (identity, identity))
                for identity in aim.definition.evaluation_sha256s
            ):
                raise OperationBlocked("thesis_aim_evaluation_previously_exposed")
            approval = AimApproval(
                actor=actor,
                rationale=rationale,
                approved_at=int(time.time()),
                aim_sha256=canonical_sha256(aim.definition.model_dump(mode="json")),
            )
            return aim.model_copy(update={"approval": approval}), []

        return self._change(
            "approve",
            build,
            actor=actor,
            rationale=rationale,
            expected_revision=expected_revision,
            connection=connection,
        )

    def _read(self, query: Callable, connection: Connection | None):
        if connection is None:
            return self.ledger._read(query)
        require_same_ledger_transaction(connection, self.ledger)
        return query(connection)

    def require_ready(
        self,
        aim_id: str,
        *,
        connection: Connection | None = None,
    ) -> AimBinding:
        def read(db):
            state, _ = self._projection(db)
            aim = _lookup_aim(state, aim_id)
            return _check_ready(state, aim, self._evidence_context(db))

        return self._read(read, connection)

    def _evidence_context(self, db: Connection) -> _EvidenceContext:
        return _EvidenceContext(self.workflow, db, self.workflow._state(db))

    def require_step_basis(
        self,
        basis: Mapping[str, _Document],
        *,
        input_sha256s: Collection[str],
        confirmatory_fit: bool,
        connection: Connection,
        hypotheses_sha256: str | None = None,
    ) -> tuple[AimBinding, ...]:
        """Check direct aim bindings at dispatch and acceptance."""
        scoped = {key for key in basis if key.startswith(_BASIS_PREFIX)}
        if not scoped:
            return ()
        require_same_ledger_transaction(connection, self.ledger)
        state, _ = self._projection(connection)
        candidates = {_basis_id(aim): aim for aim in state.aims.values()}
        if scoped - candidates.keys():
            raise OperationBlocked("thesis_aim_basis_has_been_superseded")
        context = self._evidence_context(connection)
        bindings = []
        for key in sorted(scoped):
            aim = candidates[key]
            binding = _check_ready(state, aim, context)
            if basis[key]["sha256"] != binding.basis_sha256:
                raise OperationBlocked("thesis_aim_approval_basis_changed")
            if confirmatory_fit and (
                aim.definition.kind != "confirmatory"
                or not set(aim.definition.evaluation_sha256s) <= set(input_sha256s)
            ):
                raise OperationBlocked("thesis_aim_confirmatory_inputs_unbound")
            if (
                confirmatory_fit
                and hypotheses_sha256 is not None
                and (
                    binding.multiplicity is None
                    or binding.multiplicity.hypotheses_sha256 != hypotheses_sha256
                )
            ):
                raise OperationBlocked("thesis_aim_confirmatory_family_unbound")
            bindings.append(binding)
        return tuple(bindings)

    def open_blinded_review(
        self,
        aim_id: str,
        *,
        version: int,
        outcome: AimOutcome,
        masked_packet_sha256: Digest,
        reviewers: Sequence[Identity],
        actor: str,
        rationale: str,
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        """Freeze the masked packet before any independently verified responses."""
        actor, rationale = self._actor(actor, rationale)
        proposal = AimOutcome.model_validate(outcome.model_dump(mode="json"))
        if proposal.status not in _POSITIVE_OUTCOMES:
            raise ValueError("A blinded panel requires an evidence-backed finding")
        outcome_digest = canonical_sha256(proposal.model_dump(mode="json"))

        def build(state, db):
            aim = _lookup_aim(state, aim_id)
            if (
                version != aim.version
                or aim.outcome is not None
                or aim.review_panel is not None
            ):
                raise OperationConflict("Blinded review requires an unused current aim")
            if not aim.definition.blinded_review_required:
                raise OperationBlocked("thesis_blinded_review_not_declared")
            context = self._evidence_context(db)
            binding = _check_ready(state, aim, context)
            _check_positive_evidence(aim, proposal.evidence, context)
            original = {outcome_digest}
            for reference in proposal.evidence:
                original.update((reference.receipt_sha256, reference.artifact_sha256))
            if masked_packet_sha256 in original:
                raise ValueError("Bind a distinct masked review packet")
            subject = BlindedAimSubject(
                aim_id=aim_id,
                aim_version=version,
                approved_aim_sha256=binding.aim_sha256,
                outcome_sha256=outcome_digest,
                masked_packet_sha256=masked_packet_sha256,
                reviewers=tuple(reviewers),
            )
            contributors = _review_contributors(
                state, aim, context, proposal.evidence, actor
            )
            if contributors.intersection(item.casefold() for item in subject.reviewers):
                raise PermissionError("Blinded reviewers must be independent")
            panel = _BlindedAimPanel(subject=subject, evidence=proposal.evidence)
            return aim.model_copy(update={"review_panel": panel}), []

        return self._change(
            "review_opened",
            build,
            expected_revision=expected_revision,
            connection=connection,
            actor=actor,
            rationale=rationale,
        )

    def submit_blinded_review(
        self,
        aim_id: str,
        *,
        version: int,
        assessment: BlindedAimAssessment,
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        """Admit one exact subject-bound response from the installed verifier."""
        assessment = BlindedAimAssessment.model_validate(
            assessment.model_dump(mode="json")
        )

        def build(state, db):
            aim = _lookup_aim(state, aim_id)
            panel = aim.review_panel
            if version != aim.version or aim.outcome is not None or panel is None:
                raise OperationConflict("Blinded assessment requires the current panel")
            context = self._evidence_context(db)
            binding = _check_ready(state, aim, context)
            subject = panel.subject
            if (
                subject.sha256() != assessment.subject_sha256
                or subject.approved_aim_sha256 != binding.aim_sha256
            ):
                raise OperationBlocked("thesis_blinded_review_subject_changed")
            if assessment.reviewer not in subject.reviewers:
                raise PermissionError("Use an assigned independent reviewer")
            if any(
                old.reviewer == assessment.reviewer
                or old.receipt_sha256 == assessment.receipt_sha256
                for old in panel.assessments
            ):
                raise OperationConflict("Blinded review or receipt already recorded")
            _check_positive_evidence(aim, panel.evidence, context)
            verifier = self._verify_blinded_review
            if verifier is None or verifier(subject, assessment) is not True:
                raise PermissionError("Use an authorized independently verified review")
            updated = panel.model_copy(
                update={"assessments": (*panel.assessments, assessment)}
            )
            return aim.model_copy(update={"review_panel": updated}), []

        return self._change(
            "review_assessed",
            build,
            expected_revision=expected_revision,
            connection=connection,
            actor=assessment.reviewer,
            rationale=assessment.rationale,
        )

    def blinded_review_history(
        self,
        aim_id: str,
        *,
        version: int,
        connection: Connection | None = None,
    ) -> _Document:
        """Read the exact attributed local audit, including a superseded panel."""

        def read(db):
            state, _ = self._projection(db)
            records = [
                item
                for item in state.history
                if item["aim_id"] == aim_id and item["aim_version"] == version
            ]
            subjects = [r["review_subject"] for r in records if "review_subject" in r]
            if len(subjects) != 1:
                raise OperationBlocked("thesis_blinded_review_subject_unavailable")
            return {
                "subject": subjects[0],
                "assessments": [
                    r["review_assessment"] for r in records if "review_assessment" in r
                ],
            }

        return self._read(read, connection)

    def record_outcome(
        self,
        aim_id: str,
        *,
        version: int,
        status: OutcomeStatus,
        rationale: str,
        uncertainty: str,
        evidence: Sequence[AimEvidence | _Document] = (),
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        outcome = AimOutcome.model_validate(
            {
                "status": status,
                "rationale": rationale,
                "uncertainty": uncertainty,
                "evidence": evidence,
            }
        )

        def build(state, db):
            aim = _lookup_aim(state, aim_id)
            if version != aim.version or aim.outcome is not None:
                raise OperationConflict(
                    "Aim outcome requires an unused current version"
                )
            _binding(aim)
            if aim.definition.research_spec is not None or status in {
                "refused",
                "unresolved",
            }:
                disposition = OUTCOME_DISPOSITIONS.get(status)
                current = db.execute(
                    "SELECT epistemic_state,disposition FROM aim_epistemic_state "
                    "WHERE lineage_id=? AND aim_id=? AND aim_version=?",
                    (self.lineage_id, aim_id, version),
                ).fetchone()
                phase = "E_ABSTAIN" if status in {"refused", "unresolved"} else "E6"
                if (
                    not disposition
                    or current is None
                    or (current[0], current[1]) != (phase, disposition)
                ):
                    raise OperationBlocked("thesis_aim_guarded_disposition_required")
            context = self._evidence_context(db)
            if status in _POSITIVE_OUTCOMES:
                _check_family_members(state, aim, all_approved=True)
                _check_dependencies(state, aim, context)
                _require_blinded_outcome(aim, outcome, context)
            _check_outcome_evidence(aim, outcome, context)
            return aim.model_copy(update={"outcome": outcome}), []

        return self._change(
            "outcome",
            build,
            expected_revision=expected_revision,
            connection=connection,
        )

    def assess_explanation(
        self,
        aim_id: str,
        assessment: ExplanationAssessment,
        *,
        version: int,
        expected_revision: int | None = None,
        connection: Connection | None = None,
    ) -> int:
        assessment = ExplanationAssessment.model_validate(assessment)

        def build(state, db):
            aim = _lookup_aim(state, aim_id)
            if version != aim.version or aim.outcome is not None:
                raise OperationConflict("Explanation assessment requires an open aim")
            if aim.review_panel is not None:
                raise OperationBlocked("thesis_blinded_review_explanations_locked")
            declared = {
                item.explanation_id for item in aim.definition.competing_explanations
            }
            prior = {item.explanation_id for item in aim.assessed_explanations}
            context = self._evidence_context(db)
            if assessment.explanation_id in prior:
                prior -= _stale_explanation_evidence(aim, context).keys()
            if assessment.explanation_id not in declared - prior:
                raise OperationConflict(
                    "Explanation is unregistered or already assessed"
                )
            if (
                assessment.conclusion != "inconclusive"
                and assessment.evidence.artifact_sha256 is None
            ):
                raise ValueError(
                    "A discriminating conclusion requires an accepted artifact"
                )
            _verify_explanation_evidence(assessment, aim, context)
            previous = tuple(
                item
                for item in aim.assessed_explanations
                if item.explanation_id != assessment.explanation_id
            )
            return aim.model_copy(
                update={"assessed_explanations": (*previous, assessment)}
            ), []

        return self._change(
            "assess_explanation",
            build,
            expected_revision=expected_revision,
            connection=connection,
        )

    def scientific_context(self, *, connection: Connection | None = None) -> _Document:
        """Read current coordinator context for subsequent mediated disclosure."""

        def read(db):
            state, _ = self._projection(db)
            context = self._evidence_context(db)
            aims = [_context_row(state, aim, context) for aim in state.aims.values()]
            panels = [row["blinded_review"] for row in aims if "blinded_review" in row]
            reviews = (
                {"blinded_review_metrics": review_metrics(panels)} if panels else {}
            )
            return {
                "format": _FORMAT,
                "research_aims": aims,
                "raw_matrix_rows": 0,
                "clinical_release_allowed": False,
                **reviews,
            }

        return self._read(read, connection)

    def history(
        self,
        *,
        connection: Connection | None = None,
        include_blinded_audit: bool = True,
    ) -> list[_Document]:
        """Return detached, ordered attribution and preserved terminal outcomes."""

        def read(db):
            state, _ = self._projection(db)
            if include_blinded_audit:
                return state.history
            return [_redact_review_history(row) for row in state.history]

        return self._read(read, connection)


def _redact_review_history(row: _Document) -> _Document:
    if row["action"] not in {"review_opened", "review_assessed"}:
        return row
    excluded = {"actor", "rationale", "review_subject", "review_assessment"}
    return {key: value for key, value in row.items() if key not in excluded}


def _check_ready(
    state: _Projection,
    aim: _Aim,
    context: _EvidenceContext,
) -> AimBinding:
    if (
        aim.invalidated_by
        and aim.definition.depends_on
        and not any(
            aim.invalidated_by == parent for parent in aim.definition.depends_on
        )
    ):
        _check_dependencies(state, aim, context)
    binding = _binding(aim)
    if aim.outcome is not None:
        raise OperationBlocked("thesis_aim_outcome_requires_revision")
    _check_family_members(state, aim, all_approved=True)
    _check_dependencies(state, aim, context)
    return binding


def _context_row(state: _Projection, aim: _Aim, context: _EvidenceContext) -> _Document:
    row = aim.model_dump(mode="json", exclude={"definition", "review_panel"})
    row.update(aim.definition.model_dump(mode="json"))
    if aim.outcome:
        current = (
            context.db.execute(
                "SELECT disposition FROM aim_epistemic_state WHERE lineage_id=? AND "
                "aim_id=? AND aim_version=?",
                (context.workflow.lineage_id, aim.definition.aim_id, aim.version),
            ).fetchone()
            if context.db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='aim_epistemic_state'"
            ).fetchone()
            else None
        )
        if current:
            row["disposition"] = current[0]
    if stale := _stale_explanation_evidence(aim, context):
        row["stale_explanation_evidence"] = stale
    if aim.review_panel is not None:
        row["blinded_review"] = _current_panel_state(state, aim, context)
    if aim.invalidated_by is not None:
        row["status"] = "invalidated"
        return row
    elif aim.approval is None:
        row["status"] = "operator_review"
        return row
    if aim.outcome is not None and aim.outcome.status not in _POSITIVE_OUTCOMES:
        row["status"] = _outcome_status(aim, context)
        return row
    try:
        _check_family_members(state, aim, all_approved=True)
        _check_dependencies(state, aim, context)
    except OperationBlocked as error:
        row.update(
            status="invalidated" if aim.outcome else "blocked", reason=error.state
        )
    else:
        row["status"] = _outcome_status(aim, context)
    return row


def _current_panel_state(
    state: _Projection,
    aim: _Aim,
    context: _EvidenceContext,
) -> _Document:
    panel = aim.review_panel
    if panel is None:
        raise OperationConflict("Blinded panel is unavailable")
    recorded = panel.public_state()
    try:
        _binding(aim)
        if _claim_stale(aim, context):
            raise OperationBlocked("thesis_aim_claim_stale")
        _check_family_members(state, aim, all_approved=True)
        _check_dependencies(state, aim, context)
        _check_positive_evidence(aim, panel.evidence, context)
    except OperationBlocked as error:
        recorded.update(status="stale_evidence", adjudicated=False, reason=error.state)
    return recorded


def _outcome_status(aim: _Aim, context: _EvidenceContext) -> str:
    if aim.outcome is None:
        return "ready"
    return aim.outcome.status if _outcome_current(aim, context) else "invalidated"


def current_probe_receipt(db: Connection, lineage: str, digest: str) -> dict:
    """Read the current projection and authenticate it against the outbox event."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='falsification_probes'"
    ).fetchone():
        raise OperationBlocked("thesis_probe_receipt_stale")
    row = db.execute(
        """SELECT * FROM falsification_probes WHERE lineage_id=?
           AND receipt_sha256=? AND status='current'""",
        (lineage, digest),
    ).fetchone()
    event = db.execute(
        """SELECT r.*,o.sha256 AS outbox_digest FROM scientific_records r
           JOIN scientific_outbox o USING(lineage_id,revision) WHERE r.lineage_id=?
           AND r.kind='execution_event'
           AND json_extract(r.payload,'$.event')='falsification_probe_executed'
           AND json_extract(r.payload,'$.state.receipt_sha256')=?""",
        (lineage, digest),
    ).fetchone()
    if row is None or event is None:
        raise OperationBlocked("thesis_probe_receipt_stale")
    try:
        checked = _projection_event(event)["record"]["state"]["receipt"]
    except OperationConflict as exc:
        raise OperationBlocked("thesis_probe_receipt_mismatch") from exc
    if (
        canonical_sha256(checked) != digest
        or any(
            row[k] != checked[k]
            for k in (
                "lineage_id",
                "aim_id",
                "aim_version",
                "fit_sha256",
                "explanation_id",
                "actor",
            )
        )
        or checked["result"] != json.loads(row["result_json"])
        or checked["evidence"] != json.loads(row["evidence_json"])
        or any(checked["result"][k] != row[k] for k in ("probe_id", "phase"))
    ):
        raise OperationBlocked("thesis_probe_receipt_mismatch")
    return checked


def record_executed_probe(
    lifecycle: ThesisAimLifecycle,
    db: Connection,
    *,
    aim_id: str,
    version: int,
    explanation_id: str,
    evidence,
    result: dict,
    actor: str,
    fit_sha256: str | None,
) -> str:
    """Bind a computed result to its prospectively declared explanation.

    Use distinct explanation IDs for pre-fit retention and post-fit composition.
    Both assessments then remain visible on the aim throughout its lifecycle.
    """
    require_same_ledger_transaction(db, lifecycle.ledger)
    ref = AimEvidence.model_validate(evidence)
    if not ref.artifact_sha256:
        raise ValueError("Executed probes require a current measured artifact")
    if result["phase"] == "post_fit":
        TypeAdapter(Digest).validate_python(fit_sha256)
    elif result["phase"] != "pre_fit" or fit_sha256 is not None:
        raise ValueError("Pre-fit probes cannot reference a primary fit")
    actor = TypeAdapter(Identity).validate_python(actor)
    receipt = {
        "format": "devbench.falsification-probe/1",
        "lineage_id": lifecycle.lineage_id,
        "aim_id": aim_id,
        "aim_version": version,
        "fit_sha256": fit_sha256,
        "explanation_id": explanation_id,
        "actor": actor,
        "evidence": ref.model_dump(mode="json"),
        "result": result,
    }
    digest = canonical_sha256(receipt)
    assessment = ExplanationAssessment(
        explanation_id=explanation_id,
        evidence=ref,
        conclusion=result["conclusion"],
        probe_receipt_sha256=digest,
        infeasibility_reason=result["infeasibility_reason"],
        rationale=(
            result["infeasibility_reason"]
            or ", ".join(result["hold_codes"] or result["advisories"])
            or "Measured sensitivity did not support this explanation."
        ),
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS falsification_probes (
           lineage_id TEXT NOT NULL, aim_id TEXT NOT NULL, aim_version INTEGER NOT NULL,
           probe_id TEXT NOT NULL, phase TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
           fit_sha256 TEXT, status TEXT NOT NULL, result_json TEXT NOT NULL,
           evidence_json TEXT NOT NULL, actor TEXT NOT NULL,
           explanation_id TEXT NOT NULL,
           PRIMARY KEY (lineage_id, receipt_sha256))"""
    )
    existing = db.execute(
        "SELECT status FROM falsification_probes "
        "WHERE lineage_id=? AND receipt_sha256=?",
        (lifecycle.lineage_id, digest),
    ).fetchone()
    if existing:
        if existing[0] != "current":
            raise OperationBlocked("thesis_probe_receipt_stale")
        state, _ = lifecycle._projection(db)
        aim = _lookup_aim(state, aim_id)
        if aim.version != version or aim.invalidated_by:
            raise OperationBlocked("thesis_probe_receipt_stale")
        _verify_explanation_evidence(assessment, aim, lifecycle._evidence_context(db))
        return digest
    db.execute("SAVEPOINT retain_probe")
    try:
        db.execute(
            """INSERT INTO falsification_probes
               (lineage_id,aim_id,aim_version,probe_id,phase,receipt_sha256,fit_sha256,
                status,result_json,evidence_json,actor,explanation_id)
               VALUES (?,?,?,?,?,?,?,'current',?,?,?,?)""",
            (
                lifecycle.lineage_id,
                aim_id,
                version,
                result["probe_id"],
                result["phase"],
                digest,
                fit_sha256,
                _json(result),
                _json(receipt["evidence"]),
                actor,
                explanation_id,
            ),
        )
        lifecycle.authority._event(
            db,
            lifecycle.lineage_id,
            "falsification_probe_executed",
            {"receipt_sha256": digest, "receipt": receipt},
        )
        lifecycle.assess_explanation(aim_id, assessment, version=version, connection=db)
    except BaseException:
        db.execute("ROLLBACK TO retain_probe")
        raise
    finally:
        db.execute("RELEASE retain_probe")
    return digest
