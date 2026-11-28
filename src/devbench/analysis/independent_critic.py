"""Custody-backed independent review at design promotion and claim release."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import TypeAdapter

from devbench.core._hashing import canonical_sha256
from devbench.core.thesis_blinded_review import (
    BlindedAimAssessment,
    BlindedAimSubjectV2,
)
from devbench.engine.workflow_operations import OperationConflict
from rna_kernels.canonical import canonical_json

from .scientific_review_holds import (
    Digest,
    ReviewBinding,
    ReviewHoldLifecycle,
    obligations_digest,
)
from .thesis_synthesis_evidence import FigureRef, read_figure_pair

DESIGN = "design_promotion_E5"
RELEASE = "claim_release_E6"
VERIFIER = "deterministic_verifier"
AI = "ai_critic_review"
HUMAN = "human_expert_panel"
DIMENSIONS = (
    "units",
    "design",
    "provenance",
    "claim_scope",
    "alternatives",
    "follow_up",
)
_MARKERS = {"not_cluster_markers", "ClusterDE", "CADET", "prior_free_nb_split"}
_PROBES = {"FP-LODO", "FP-COMP", "FP-STAB", "FP-DEPTH", "FP-AMBIENT", "FP-NULL"}
_BOOLEAN_CHECKS = {
    "a1_verified": ("units", "VETO_DONOR_FORENSICS"),
    "count1_verified": ("provenance", "VETO_COUNT1_VIOLATION"),
    "independent_units": ("units", "VETO_PSEUDOREPLICATION"),
    "representation_admitted": ("provenance", "VETO_REPRESENTATION_NOT_ADMITTED"),
    "classical_baseline_verified": ("alternatives", "VETO_MISSING_CLASSICAL_BASELINE"),
    "outcome_blind_qc": ("design", "VETO_QC_RETENTION"),
    "probe_plan_frozen": ("follow_up", "VETO_UNFROZEN_PROBES"),
    "multiplicity_frozen": ("design", "VETO_MULTIPLICITY"),
    "actor_approval_verified": ("design", "VETO_UNATTRIBUTED_APPROVAL"),
}
_CAUSAL = re.compile(
    r"\b(caus(?:e[sd]?|ing|ation|al(?:ly|ity)?)|driv(?:e[sn]?|ing)|drove|"
    r"induc(?:e[sd]?|ing)|direct(?:ly)?\s+(?:bind\w*|activat\w*|inhibit\w*|regulat\w*)|"
    r"(?:promoter\s+binding|binds?\s+(?:the\s+)?promoter)|"
    r"(?:determin|mediat|regulat)(?:es?|ed|ing)|proves?\s+(?:signaling|signalling))\b",
    re.I,
)
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class RetainedCriticPanel:
    """Host assignments and receipt verification from the local Studio/CLI registry."""

    reviewers: tuple[str, ...]
    load: Callable[[BlindedAimSubjectV2], Iterable[BlindedAimAssessment]]
    verify: Callable[[BlindedAimSubjectV2, BlindedAimAssessment], bool]
    retain: Callable[[BlindedAimSubjectV2, dict], None] | None = None


@dataclass(frozen=True)
class IsolatedChallenger:
    reviewer: str
    assess: Callable[[BlindedAimSubjectV2, dict], BlindedAimAssessment]


def _sequence(value):
    return isinstance(value, (list, tuple))


def _is_digest(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value)


def _table(facts, veto):
    universe, rows = facts.get("tested_universe"), facts.get("rows")
    identifiers = (
        universe
        if _sequence(universe) and all(type(x) is str and x for x in universe)
        else []
    )
    universe_ok = bool(identifiers) and len(set(identifiers)) == len(identifiers)
    universe_ok = universe_ok and canonical_sha256(list(identifiers)) == facts.get(
        "tested_universe_sha256"
    )
    records = (
        rows if _sequence(rows) and all(isinstance(r, Mapping) for r in rows) else []
    )
    if not universe_ok or list(identifiers) != [
        r.get("hypothesis_id") for r in records
    ]:
        veto("provenance", "VETO_TESTED_UNIVERSE_MISMATCH")
    masked = []
    for row in records:
        p, q = row.get("p_value"), row.get("q_value")
        missing = (
            p is None
            and q is None
            and row.get("estimate_status")
            in ("not_estimable", "failed", "not_estimated")
        )
        if not missing and not (_probability(p) and _probability(q) and p <= q):
            veto("provenance", "VETO_INVALID_PROBABILITIES")
            continue
        numeric = {}
        for key in (
            "estimate",
            "log2fc",
            "log2_fold_change",
            "standard_error",
            "statistic",
        ):
            value = row.get(key)
            if type(value) in (int, float) and math.isfinite(value):
                numeric[key] = value
        masked.append(
            {
                "feature_id": _review_feature_id(row.get("hypothesis_id")),
                "feature_sha256": canonical_sha256(str(row.get("hypothesis_id"))),
                "p_value": p,
                "q_value": q,
                **numeric,
            }
        )
    try:
        json.dumps(records, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        veto("provenance", "VETO_NONFINITE_RESULT")
    return {
        "tested_universe_sha256": facts["tested_universe_sha256"]
        if universe_ok
        else None,
        "probabilities": masked,
    }


def _figures(facts, veto):
    pairs = facts.get("figure_pairs")
    images = []
    if not _sequence(pairs):
        veto("provenance", "VETO_PLOT_SIDECAR_MISMATCH")
        return images
    for pair in pairs:
        try:
            _, numeric, _ = read_figure_pair(
                FigureRef.model_validate(pair["reference"]),
                figure=pair["figure"],
                numeric=pair["numeric"],
                report=pair["report"],
                opener=pair["opener"],
            )
            numeric_sha = hashlib.sha256(numeric).hexdigest()
            if numeric_sha != pair["expected_numeric_sha256"]:
                raise ValueError(
                    "Receipt numeric projection differs from plotted values"
                )
            images.append(
                {"image_sha256": pair["figure"].sha256, "numeric_sha256": numeric_sha}
            )
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            OSError,
            SyntaxError,
        ):
            veto("provenance", "VETO_PLOT_SIDECAR_MISMATCH")
    return images


def _probe_metrics(metrics):
    if not isinstance(metrics, Mapping):
        return {}
    allowed = {
        "n_units",
        "n_discoveries",
        "worst_loss",
        "median_other_loss",
        "empty_droplet_enrichment_p",
        "n_lost_correlated_hits",
        "target_jaccard",
        "reversed_effects",
        "ceiling",
        "rejection_rate",
        "n_assignments",
    }
    return {
        name: value
        for name, value in metrics.items()
        if name in allowed and type(value) in (int, float) and math.isfinite(value)
    }


_PROBE_EXEMPTIONS = {
    "FP-LODO": {"insufficient_df_for_lodo"},
    "FP-NULL": {"insufficient_label_permutations"},
    # ADR-30 explicitly permits a documented missing raw droplet matrix.
    "FP-AMBIENT": {"missing_raw_droplet_matrix"},
}
_LODO_ADVISORIES = {"small_n_lodo_power_sensitivity", "single_donor_masking_warning"}


def _exemption(key, result, facts):
    reason = result.get("infeasibility_reason")
    if reason == "missing_raw_droplet_matrix" and (
        facts.get("unavailable_probe_inputs", {}).get("FP-AMBIENT") != reason
    ):
        return None
    if type(reason) is str and reason in _PROBE_EXEMPTIONS.get(key, set()):
        return reason
    warnings = result.get("advisories")
    if (
        key == "FP-LODO"
        and _sequence(warnings)
        and warnings
        and all(x in _LODO_ADVISORIES for x in warnings)
    ):
        return sorted(warnings)
    return None


def _probes(facts, veto):
    required, probes = facts.get("required_probes"), facts.get("probes")
    if (
        not _sequence(required)
        or not isinstance(probes, Mapping)
        or not all(type(k) is str and k in _PROBES for k in required)
        or len(required) != len(set(required))
    ):
        veto("follow_up", "VETO_UNASSESSED_PROBES")
        return {}
    masked = {}
    from .falsification_probes import applicable_probes

    try:
        mandatory = applicable_probes(
            phase="post_fit",
            axis_b_class=facts.get("analysis_family"),
            assay=facts.get("assay", ""),
            depth_imbalance=facts.get("depth_imbalance") is True,
        )
    except ValueError:
        mandatory = set()
    for key in sorted(mandatory | set(required)):
        result = probes.get(key)
        if not isinstance(result, Mapping) or not _is_digest(
            result.get("receipt_sha256")
        ):
            veto("follow_up", "VETO_UNASSESSED_" + key[3:])
            continue
        conclusion = result.get("conclusion")
        exemption = (
            _exemption(key, result, facts) if conclusion == "inconclusive" else None
        )
        if conclusion not in ("supported", "weakened", "refuted", "inconclusive") or (
            conclusion == "inconclusive" and not exemption
        ):
            veto("follow_up", "VETO_UNASSESSED_" + key[3:])
        if result.get("probe_id") != key or result.get("phase") != "post_fit":
            veto("follow_up", "VETO_UNASSESSED_" + key[3:])
        if result.get("hold_codes"):
            code = (
                "VETO_SINGLE_DONOR_DRIVEN"
                if "single_donor_driven_signal" in result["hold_codes"]
                else "VETO_FALSIFICATION_" + key[3:]
            )
            veto("follow_up", code)
        masked[key] = {
            "receipt_sha256": result["receipt_sha256"],
            "metrics": _probe_metrics(result.get("metrics", {})),
            "limitation": exemption,
            "conclusion": conclusion
            if conclusion in ("supported", "weakened", "refuted", "inconclusive")
            else None,
        }
    return masked


_CAUSAL_LIMIT = re.compile(
    r"\b(?:cannot|do(?:es)? not|did not) "
    r"(?:imply|infer|establish|prove|confirm|demonstrate) "
    r"(?:direct )?(?:promoter binding|causality|causation|"
    r"causal effects?|a causal relationship)"
    r"(?: (?:or|and) (?:direct )?(?:promoter binding|causality|causation))?",
    re.I,
)


def _claim_excerpt(text, tested):
    # Emit known scientific and grammatical terms only. Preserve approved namespace
    # identifiers only when the complete tested universe independently contains them.
    vocabulary = _SAFE_TERMS | set(
        "the a an this these those with by is are was were observed showed shows "
        "associated association no evidence significant at higher lower increased "
        "decreased expressed detected supported difference differences differed "
        "synthetic cohort only under after uncertain inconclusive cannot establish "
        "causality direct binding promoter regulation effect estimated results "
        "across among within compared genes findings positive negative discovered "
        "increasing decreasing did not change".split()
    )
    identifiers = {x for x in tested if type(x) is str} if _sequence(tested) else set()
    words = []
    for token in re.findall(r"[A-Za-z0-9]+", text[:1024]):
        visible = (
            _review_feature_id(token)
            if token in identifiers
            else token.lower()
            if token.lower() in vocabulary
            else "[masked]"
        )
        if visible != "[masked]" or not words or words[-1] != "[masked]":
            words.append(visible)
    return " ".join(words)


def _has_discoveries(facts):
    scope = facts.get("scientific_design")
    threshold = scope.get("fdr") if isinstance(scope, Mapping) else None
    rows = facts.get("rows")
    return (
        _probability(threshold)
        and _sequence(rows)
        and any(
            isinstance(row, Mapping)
            and _probability(row.get("q_value"))
            and row["q_value"] <= threshold
            for row in rows
        )
    )


def _claim(facts, veto):
    statuses = facts.get("literature_statuses")
    if not _sequence(statuses) or not all(
        x in ("current", "correction_reviewed") for x in statuses
    ):
        code = (
            "VETO_LITERATURE_RETRACTED"
            if _sequence(statuses) and "retracted" in statuses
            else "literature_corpus_correction_unreviewed"
        )
        veto("provenance", code)
        if _sequence(statuses):
            if "retracted" in statuses:
                veto("provenance", "literature_corpus_source_retracted")
            if "correction_unreviewed" in statuses:
                veto("provenance", "literature_corpus_correction_requires_review")
    family, claim = facts.get("analysis_family"), facts.get("claim_text")
    if (
        family not in {*(f"B{i}" for i in range(1, 13)), "B_OPEN"}
        or not isinstance(claim, str)
        or not claim.strip()
    ):
        veto("claim_scope", "VETO_CLAIM_SCOPE_UNVERIFIED")
        return {}
    if family in {"B5", "B6", "B9"} and _CAUSAL.search(_CAUSAL_LIMIT.sub("", claim)):
        veto("claim_scope", "VETO_CAUSAL_OVERREACH")
    status = facts.get("claim_status")
    claims = {
        "supported": "The proposed finding supports the prespecified contrast.",
        "partially_supported": "Partial support for the contrast.",
        "no_significant_finding": "No discoveries in the prespecified contrast.",
        "inconclusive": "The contrast is inconclusive.",
        "provisional_exploratory": "Provisional exploratory finding.",
    }
    if status == "no_significant_finding" and _has_discoveries(facts):
        veto("claim_scope", "VETO_CONTRADICTED_CLAIM")
    if status in ("supported", "partially_supported") and not _has_discoveries(facts):
        veto("claim_scope", "VETO_CONTRADICTED_CLAIM")
    if status not in claims:
        veto("claim_scope", "VETO_CLAIM_SCOPE_UNVERIFIED")
    return {
        "analysis_family": family,
        "proposed_claim": claims.get(status),
        "claim_excerpt": _claim_excerpt(claim, facts.get("tested_universe", [])),
        "claim_sha256": canonical_sha256(claim),
        "literature_statuses": [
            v
            for v in statuses
            if v
            in ("current", "correction_reviewed", "retracted", "correction_unreviewed")
        ]
        if _sequence(statuses)
        else [],
    }


_OUTCOME_TERMS = re.compile(
    r"\b(p[ -]?value|q[ -]?value|padj|discover(?:y|ies)|significant(?:ly)?|"
    r"upregulated|downregulated|log2fc|adjusted p|rejected hypotheses|top hits?)\b|"
    r"\b[pq]\s*[=<>]\s*[.0-9]",
    re.I,
)
_SAFE_TERMS = set(
    "difference between arms in mean normalized raw gene expression relative abundance "
    "of treatment treated vs versus control effects change log fold level levels "
    "differential composition fraction proportion splice usage trajectory cell type "
    "spatial interaction response effect healthy disease stimulated unstimulated "
    "placebo age adult young old older younger time point baseline followup "
    "patients donors participants mice animals libraries samples biological units "
    "donor patient mouse animal subject specimen participant sample replicate "
    "tissue condition arm group sex batch covariate id A B X Y case disease "
    "bulk single nucleus cell rna counts abundance arm1 arm2 "
    "paired unpaired".lower().split()
)
_METHOD_TERMS = {
    "edger": "edgeR",
    "deseq2": "DESeq2",
    "voom": "limma-voom",
    "limma": "limma",
    "dreamlet": "dreamlet",
    "pca": "PCA",
    "scvi": "scVI",
    "clusterde": "ClusterDE",
    "cadet": "CADET",
    "pseudobulk": "pseudobulk",
    "linear": "linear model",
    "synthetic-calibrated-fit": "synthetic calibrated fit",
}
_PROBE_QUESTIONS = {
    "FP-COMP": "Does cellular composition explain the contrast?",
    "FP-LODO": "Does one biological unit drive or mask the estimated effect?",
    "FP-NULL": "Are null controls or exchangeable permutations calibrated?",
    "FP-AMBIENT": "Is the finding sensitive to ambient RNA or doublets?",
    "FP-STAB": "Is the estimate stable under alternative representations?",
    "FP-DEPTH": "Does sequencing depth explain the contrast?",
}


def _tokens(value):
    if (
        type(value) is not str
        or not value.strip()
        or len(value) > 512
        or _OUTCOME_TERMS.search(value.replace("_", " "))
    ):
        raise ValueError("Design text must be bounded and outcome-blind")
    return re.findall(r"[a-z0-9]+", value.lower())


def _term(value, role):
    words = _tokens(value)
    if words and all(word in _SAFE_TERMS for word in words):
        return " ".join(words)
    return role + "-" + canonical_sha256(value)[:12]


_INFERENCE = {
    "B1": "Replicated differential expression or state",
    "B2": "Cell identity and selective markers",
    "B3": "Cell abundance and composition",
    "B4": "Splicing and transcript usage",
    "B5": "Expression programs and regulatory associations",
    "B6": "Temporal dynamics and trajectories",
    "B7": "Integration and comparative transcriptomics",
    "B8": "Spatial tissue organization",
    "B9": "Cell communication and niche associations",
    "B10": "Perturbation response",
    "B11": "Genetic regulation and allelic expression",
    "B12": "Predictive phenotype associations",
    "B_OPEN": "Open estimand",
}


def _method(value):
    from devbench.mcp.registry import catalog

    words = _tokens(value)
    if value in catalog():
        return {"method": value, "identifier_sha256": canonical_sha256(value)}
    names = [
        name
        for term, name in _METHOD_TERMS.items()
        if term in words or value.lower() == term
    ]
    return {
        "method": " / ".join(names) if names else "registered analysis procedure",
        "identifier_sha256": canonical_sha256(value),
    }


def _contrast(scope):
    contrast = scope["contrast"]
    if not isinstance(contrast, Mapping) or set(contrast) != {
        "factor",
        "numerator",
        "denominator",
    }:
        raise ValueError("Expected a frozen directional contrast")
    arms = [contrast["numerator"], contrast["denominator"]]
    counts = scope["unit_counts"]
    if arms[0] == arms[1] or not isinstance(counts, Mapping):
        raise ValueError("Contrast arms must differ")
    result = {"factor": _term(contrast["factor"], "factor")}
    for role, label in zip(("numerator", "denominator"), arms, strict=True):
        n = counts.get(label)
        if type(n) is not int or not 0 < n <= 10000000:
            raise ValueError("Contrast arms require measured unit counts")
        result[role] = {"label": _term(label, role), "independent_units": n}
    return result


def _design_packet(facts):
    scope = facts["scientific_design"]
    required = {
        "estimand",
        "biological_unit",
        "contrast",
        "unit_counts",
        "method",
        "alternatives",
        "probe_plan",
        "fdr",
        "adjustment",
    }
    if not isinstance(scope, Mapping) or not required <= scope.keys() <= required | {
        "covariates"
    }:
        raise ValueError("Expected only typed design evidence")
    audit = {}
    for key in ("probe_plan", "alternatives", "covariates"):
        values = scope.get(key, [])
        if not _sequence(values) or len(values) > 32:
            raise ValueError("Unbounded reviewer design fields")
        audit[key] = values
    if not _probability(scope["fdr"]) or scope["adjustment"] not in (
        "BH",
        "BY",
        "holm",
        "stageR_OFDR",
    ):
        raise ValueError("Expected frozen multiplicity control")
    contrast = _contrast(scope)
    estimand = _term(scope["estimand"], "estimand")
    if estimand.startswith("estimand-"):
        estimand = "Prespecified contrast of numerator versus denominator"
    return {
        "estimand": estimand,
        "inference": _INFERENCE[facts["analysis_family"]],
        "contrast": contrast,
        "biological_unit": _term(scope["biological_unit"], "unit"),
        "method": _method(scope["method"]),
        "alternative_methods": [_method(v) for v in audit["alternatives"]],
        "threats": {k: _PROBE_QUESTIONS[k] for k in sorted(audit["probe_plan"])},
        "covariates": [_term(v, "covariate") for v in audit["covariates"]],
        "prespecified_error_rate": scope["fdr"],
        "multiplicity_adjustment": scope["adjustment"],
    }


def _review_feature_id(value):
    if type(value) is str and re.fullmatch(
        r"(?:ENS(?:MUS)?[GT][0-9]{11}(?:\.[0-9]+)?|g[0-9]{1,7})", value
    ):
        return value
    return "feature-" + canonical_sha256(str(value))[:16]


def _inspect(gate, facts):
    failures: dict[str, set[str]] = {k: set() for k in DIMENSIONS}

    def veto(dimension, code):
        failures[dimension].add(code)

    packet = {"gate": gate}
    if facts.get("unresolved_scientific_holds"):
        veto("follow_up", "VETO_UNRESOLVED_REVIEW_HOLD")
    roots = facts.get("evidence_roots", [])
    if not _sequence(roots) or not all(_is_digest(r) for r in roots):
        veto("provenance", "VETO_UNVERIFIED_EVIDENCE_ROOT")
    else:
        packet["evidence_roots"] = sorted(set(roots))
    try:
        packet["scientific_design"] = _design_packet(facts)
    except (KeyError, TypeError, ValueError):
        veto("design", "VETO_UNVERIFIED_SCIENTIFIC_DESIGN")
    for key, (dimension, code) in _BOOLEAN_CHECKS.items():
        packet[key] = facts.get(key) is True
        if not packet[key]:
            veto(dimension, code)
    rank, columns = facts.get("design_rank"), facts.get("design_columns")
    if type(rank) is not int or type(columns) is not int or rank != columns or rank < 1:
        veto("design", "VETO_CONFOUNDED_DESIGN")
    packet.update(
        design_rank=rank if type(rank) is int else None,
        design_columns=columns if type(columns) is int else None,
    )
    marker = facts.get("marker_policy")
    if type(marker) is not str or marker not in _MARKERS:
        veto("design", "VETO_DOUBLE_DIPPING")
    packet["marker_policy"] = (
        marker if type(marker) is str and marker in _MARKERS else None
    )
    if gate == RELEASE:
        packet.update(
            _table(facts, veto),
            independent_corroboration_sha256=facts.get(
                "independent_corroboration_sha256"
            )
            if facts.get("independent_corroboration") is True
            and _is_digest(facts.get("independent_corroboration_sha256"))
            else None,
            figure_pairs=_figures(facts, veto),
            probes=_probes(facts, veto),
            **_claim(facts, veto),
        )
    return packet, failures


def _verified_assessment(value, subject, assigned):
    item = BlindedAimAssessment.model_validate(value.model_dump(mode="json"))
    if item.reviewer not in assigned or item.subject_sha256 != subject.sha256():
        raise PermissionError(
            "Critic assessment requires its exact reviewer and subject"
        )
    return item


def _validate_request(
    gate, critic_origin, classification, offline_only, challenger, panel
):
    if gate not in (DESIGN, RELEASE) or critic_origin not in (
        VERIFIER,
        AI,
        HUMAN,
        "hybrid",
    ):
        raise ValueError("Unknown critic gate or origin")
    ai_requested = (
        critic_origin == AI
        or critic_origin == "hybrid"
        and (challenger is not None or panel is None)
    )
    if ai_requested and (
        classification not in ("public", "synthetic") or offline_only is not False
    ):
        raise PermissionError(
            "AI critic requires public or synthetic evidence and online authorization"
        )
    if challenger is not None and (
        not ai_requested or type(challenger) is not IsolatedChallenger
    ):
        raise TypeError("A configured isolated challenger is required")
    if panel is not None and (
        critic_origin not in (HUMAN, "hybrid") or type(panel) is not RetainedCriticPanel
    ):
        raise TypeError("Panel requires verified local Studio or CLI submissions")


def _assign(critic_origin, contributors, challenger, panel):
    ai_requested = (
        critic_origin == AI
        or critic_origin == "hybrid"
        and (challenger is not None or panel is None)
    )
    roles = {VERIFIER: VERIFIER}
    if ai_requested:
        if challenger and challenger.reviewer.casefold() == VERIFIER:
            raise ValueError("Challenger cannot occupy the deterministic verifier seat")
        roles[challenger.reviewer if challenger else "isolated_challenger"] = AI
    if panel:
        if len(panel.reviewers) < 2 or len(
            {r.casefold() for r in panel.reviewers}
        ) != len(panel.reviewers):
            raise ValueError("A human panel needs two distinct reviewers")
        if any(r.casefold() in {a.casefold() for a in roles} for r in panel.reviewers):
            raise ValueError("A human reviewer cannot occupy another constituent role")
        roles.update(dict.fromkeys(panel.reviewers, HUMAN))
    elif critic_origin == HUMAN:
        # Unfilled seats cannot contribute an assessment.
        roles.update(dict.fromkeys(("unassigned-human-1", "unassigned-human-2"), HUMAN))
    authors = {actor.casefold() for actor in contributors}
    if authors.intersection(actor.casefold() for actor in roles):
        raise PermissionError("Blinded reviewers must be independent")
    return roles


def _panel_assessments(panel, subject, packet, assessments):
    if panel.retain:
        panel.retain(subject, packet)
    for submitted in panel.load(subject):
        item = _verified_assessment(submitted, subject, panel.reviewers)
        if any(
            a.reviewer == item.reviewer or a.receipt_sha256 == item.receipt_sha256
            for a in assessments
        ):
            raise ValueError("Duplicate critic reviewer or receipt")
        if panel.verify(subject, item) is not True:
            raise PermissionError("Independent panel submission lacks verified custody")
        assessments.append(item)
    return any(not any(a.reviewer == r for a in assessments) for r in panel.reviewers)


def run_critic(
    *,
    gate,
    critic_origin,
    aim_id,
    aim_version,
    aim_sha256,
    contributors,
    facts,
    classification,
    offline_only,
    challenger=None,
    panel=None,
):
    """Evaluate facts obtained from the local evidence custodian at this exact gate."""
    _validate_request(
        gate, critic_origin, classification, offline_only, challenger, panel
    )
    roles = _assign(critic_origin, contributors, challenger, panel)
    packet, failures = _inspect(gate, facts)
    packet_sha = canonical_sha256(packet)
    subject = BlindedAimSubjectV2(
        aim_id=aim_id,
        aim_version=aim_version,
        approved_aim_sha256=aim_sha256,
        gate=gate,
        classification=classification,
        critic_origin=critic_origin,
        reviewers=tuple(roles),
        constituents=roles,
        masked_packet_sha256=packet_sha,
        outcome_sha256=packet_sha if gate == RELEASE else None,
    )
    codes = {code for values in failures.values() for code in values}
    ratings = {k: "veto" if failures[k] else "supports" for k in DIMENSIONS}
    first = BlindedAimAssessment.model_validate(
        {
            "reviewer": VERIFIER,
            "subject_sha256": subject.sha256(),
            "receipt_sha256": canonical_sha256(
                [subject.sha256(), ratings, sorted(codes)]
            ),
            "ratings": ratings,
            "rationale": "Checked the retained gate evidence.",
            "veto_codes": sorted(codes)[:8],
        }
    )
    assessments = [first]
    needs = False
    if AI in roles.values() and not codes:
        if challenger:
            assessments.append(
                _verified_assessment(
                    challenger.assess(subject, packet), subject, {challenger.reviewer}
                )
            )
        else:
            needs = True
    if panel:
        needs |= _panel_assessments(panel, subject, packet, assessments)
    elif critic_origin == HUMAN or classification not in ("public", "synthetic"):
        needs = True
    for item in assessments:
        codes.update(item.veto_codes)
        needs |= item.disposition() == "needs_evidence"
    status = "vetoed" if codes else "needs_evidence" if needs else "passed"
    passed_release = status == "passed" and gate == RELEASE
    tier = "L2_statistically_calibrated" if passed_release else "L1_execution_verified"
    if passed_release and panel and packet.get("independent_corroboration_sha256"):
        tier = "L3_scientifically_supported"
    return {
        "status": status,
        "critic_origin": critic_origin,
        "subject": subject.model_dump(mode="json"),
        "masked_packet_sha256": packet_sha,
        "subject_sha256": subject.sha256(),
        "assessments": [a.model_dump(mode="json") for a in assessments],
        "veto_codes": sorted(codes),
        "claim_tier": tier,
        "ai_critic_verified": passed_release
        and (critic_origin == VERIFIER or AI in roles.values()),
        "clinical_release_allowed": False,
    }


def _current_assessments(review, subject):
    submitted = [BlindedAimAssessment.model_validate(a) for a in review["assessments"]]
    seats = {a.reviewer for a in submitted}
    if (
        len(seats) != len(submitted)
        or len({a.receipt_sha256 for a in submitted}) != len(submitted)
        or not seats <= set(subject.reviewers)
        or any(a.subject_sha256 != subject.sha256() for a in submitted)
    ):
        raise PermissionError(
            "Critic receipt lost its assigned reviewer or exact subject"
        )
    if review["status"] == "passed" and (
        seats != set(subject.reviewers)
        or review["veto_codes"]
        or any(a.disposition() != "supports" for a in submitted)
    ):
        raise PermissionError(
            "Passed critic receipt requires support from every assigned reviewer"
        )
    return submitted


def recheck_critic_authorization(
    review,
    *,
    contributors,
    classification,
    offline_only,
    expected_subject_sha256=None,
    gate=None,
):
    """Revalidate a retained review against current contributors and privacy policy."""
    subject = BlindedAimSubjectV2.model_validate(review["subject"])
    if (
        subject.sha256() != review["subject_sha256"]
        or expected_subject_sha256 is not None
        and subject.sha256() != expected_subject_sha256
        or gate is not None
        and subject.gate != gate
        or subject.critic_origin != review["critic_origin"]
        or subject.masked_packet_sha256 != review["masked_packet_sha256"]
        or review["clinical_release_allowed"] is not False
    ):
        raise PermissionError("Critic receipt differs from its typed subject")
    if subject.classification != classification:
        raise PermissionError("The privacy classification changed since adjudication")
    roles = subject.constituents
    if (
        roles.get(VERIFIER) != VERIFIER
        or sum(r == VERIFIER for r in roles.values()) != 1
    ):
        raise PermissionError("Critic requires one deterministic verifier")
    if {c.casefold() for c in contributors}.intersection(k.casefold() for k in roles):
        raise PermissionError("Blinded reviewers must be independent")
    private = classification not in ("public", "synthetic")
    if AI in roles.values() and (private or offline_only is not False):
        raise PermissionError(
            "AI critic is not authorized in the current privacy scope"
        )
    _current_assessments(review, subject)
    quorum = sum(r == HUMAN for r in roles.values()) >= 2
    if review["status"] == "passed" and private and not quorum:
        raise PermissionError("Private scientific adjudication requires a human panel")
    if review["claim_tier"] == "L3_scientifically_supported" and not quorum:
        raise PermissionError("Scientific support requires an independent human panel")
    return True


def has_human_panel(review):
    return HUMAN in ((review.get("subject") or {}).get("constituents") or {}).values()


def _waiting_for_panel(review):
    if review["status"] != "needs_evidence" or not has_human_panel(review):
        return False
    roles = review["subject"]["constituents"]
    submitted = {a["reviewer"] for a in review["assessments"]}
    missing = roles.keys() - submitted
    return (
        bool(missing)
        and all(roles[r] == HUMAN for r in missing)
        and all(
            set(a["ratings"].values()) == {"supports"} for a in review["assessments"]
        )
    )


class CriticReviewHoldLifecycle(ReviewHoldLifecycle):
    def resolve_panel_quorum(self, connection, hold_id, review):
        """Discharge a signature wait after quorum or a substantive panel response."""
        if not has_human_panel(review):
            return False
        subject = BlindedAimSubjectV2.model_validate(review["subject"])
        if subject.sha256() != review["subject_sha256"]:
            return False
        assessments = _current_assessments(review, subject)
        if review["status"] != "passed" and not any(
            subject.constituents[item.reviewer] == HUMAN
            and item.disposition() != "supports"
            for item in assessments
        ):
            return False
        flow = _BoundHold(self.authority, self.lineage_id, connection)
        state = flow.state(connection=connection)
        hold = state["holds"][hold_id]
        predicate = hold["objection"]["predicate"]
        if predicate["owner_id"] != "signed-panel-quorum" or hold["status"] != "open":
            return False
        cycle = state["cycles"][hold["cycle_id"]]
        if cycle["binding"]["inputs_sha256"] != review["subject_sha256"]:
            return False
        proof = canonical_sha256(review)
        evidence = "quorum-" + proof
        flow.register_evidence(evidence, proof, relevant_entity_ids=hold["scope"])
        flow.registered_verifiers["signed-panel-quorum"] = lambda record: (
            record["proof_sha256"] == proof and record["hold_id"] == hold_id
        )
        flow.resolve_mechanical(
            hold_id,
            verifier_id="signed-panel-quorum",
            proof_sha256=proof,
            evidence_ids=[*predicate["evidence_required"], evidence],
        )
        return True

    def open_critic_hold(self, *, aim_id, gate, review, connection=None):
        """Open a gate-specific hold under the caller's write lock."""

        if gate not in (DESIGN, RELEASE) or review["status"] not in (
            "vetoed",
            "needs_evidence",
        ):
            raise ValueError("Only a held gate can open a critic hold")
        subject = TypeAdapter(Digest).validate_python(review["subject_sha256"])
        packet = TypeAdapter(Digest).validate_python(review["masked_packet_sha256"])
        review_sha = canonical_sha256(review)
        cycle_id = "critic-" + review_sha
        entity_id = "critic-aim-" + canonical_sha256([aim_id, gate])[:32]
        evidence_id = "critic-evidence-" + review_sha
        reviewer = next(
            (
                a["reviewer"]
                for a in review["assessments"]
                if any(r != "supports" for r in a["ratings"].values())
            ),
            "deterministic_verifier",
        )
        with (
            self.authority._execution_tx(self.lineage_id)
            if connection is None
            else nullcontext(connection)
        ) as db:
            return _BoundHold(self.authority, self.lineage_id, db)._admit(
                aim_id,
                gate,
                review,
                subject,
                packet,
                review_sha,
                cycle_id,
                entity_id,
                evidence_id,
                reviewer,
            )


class _BoundHold(ReviewHoldLifecycle):
    def __init__(self, authority, lineage_id, db):
        super().__init__(
            authority,
            lineage_id,
            registered_verifiers={"signed-panel-quorum": lambda proof: False},
        )
        self.db = db

    def _write(self, action, build, **kwargs):
        return super()._write(action, build, connection=self.db, **kwargs)

    def _continue_panel_hold(self, state, entity_id, review, evidence_id, review_sha):
        if not has_human_panel(review):
            return None
        for hold_id, hold in state["holds"].items():
            if hold["status"] != "open" or entity_id not in hold["scope"]:
                continue
            binding = state["cycles"][hold["cycle_id"]]["binding"]
            if binding["inputs_sha256"] != review["subject_sha256"]:
                continue
            if hold["objection"]["predicate"]["owner_id"] == "signed-panel-quorum":
                lifecycle = CriticReviewHoldLifecycle(self.authority, self.lineage_id)
                if lifecycle.resolve_panel_quorum(self.db, hold_id, review):
                    return None
            if evidence_id not in state["evidence"]:
                self.register_evidence(
                    evidence_id, review_sha, relevant_entity_ids=[entity_id]
                )
            return hold_id
        return None

    def _admit(
        self,
        aim_id,
        gate,
        review,
        subject,
        packet,
        review_sha,
        cycle_id,
        entity_id,
        evidence_id,
        reviewer,
    ):
        state = self.state(connection=self.db)
        prior = next(
            (h for h in state["holds"].values() if h["cycle_id"] == cycle_id), None
        )
        if prior:
            return prior["hold_id"]
        existing = self._continue_panel_hold(
            state, entity_id, review, evidence_id, review_sha
        )
        if existing is not None:
            return existing
        self.register_entities([{"entity_id": entity_id, "kind": "claim"}])
        self.register_evidence(evidence_id, review_sha, relevant_entity_ids=[entity_id])
        binding = ReviewBinding(
            facts_sha256=packet,
            inputs_sha256=subject,
            exposure_sha256=packet,
            design_sha256=subject,
            procedure_sha256=canonical_sha256([gate, review["critic_origin"]]),
            policy_sha256=canonical_sha256("ADR-29"),
            evidence_sha256=review_sha,
            obligations_sha256=obligations_digest(()),
            claim_sha256=subject if gate == RELEASE else None,
        )
        self.open_cycle(
            cycle_id,
            "design" if gate == DESIGN else "publication",
            binding,
            reviewer_id=reviewer,
            context_id=cycle_id,
            narrative_sha256=canonical_sha256(None),
            validation_plan_sha256=subject,
            exposure="structural" if gate == DESIGN else "target_outcome",
            evidence_ids=[evidence_id],
            entity_ids=[entity_id],
        )
        waiting_quorum = _waiting_for_panel(review)
        decision = self.admit_objection(
            cycle_id,
            {
                "category": "COUNTEREVIDENCE",
                "affected_entity_ids": [entity_id],
                "evidence_ids": [evidence_id],
                "requested_resolution": "Resolve each retained critic objection.",
                "severity": "material",
                "necessity": "The independent critic withheld approval of this gate.",
                "predicate": {
                    "kind": "ArtifactVerified"
                    if waiting_quorum
                    else "CounterevidenceResolved",
                    "owner_id": "signed-panel-quorum" if waiting_quorum else reviewer,
                    "evidence_required": [evidence_id],
                    "resumption_condition": "Verify resolution evidence.",
                },
            },
        )
        if decision["status"] != "held":
            raise OperationConflict("Critic objection failed admission")
        return decision["hold_id"]


def _read_json(path: Path, limit=1024 * 1024):
    from devbench.core._hashing import decode_receipt_json

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Critic registry record exceeds its bound")
    return decode_receipt_json(data)


def _retain(directory: Path, name: str, value):
    """Publish immutable bytes atomically for concurrent offline reviewers."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.resolve() != directory:
        raise PermissionError("Critic registry requires its canonical directory")
    target = directory / name
    encoded = canonical_json(value)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temporary:
        try:
            temporary.write(encoded)
            temporary.flush()
            os.fsync(temporary.fileno())
            try:
                os.link(temporary.name, target)
            except FileExistsError:
                if _read_json(target, limit=16_000_000) != value:
                    raise ValueError("A retained critic record is immutable") from None
        finally:
            os.unlink(temporary.name)


def _signed_item(subject, envelope, keys):
    if not isinstance(envelope, dict) or envelope.keys() != {"assessment", "signature"}:
        raise ValueError("Expected a signed assessment envelope")
    body = envelope["assessment"]
    required = {"reviewer", "subject_sha256", "ratings", "rationale", "veto_codes"}
    if (
        not isinstance(body, dict)
        or body.keys() != required
        or body["subject_sha256"] != subject.sha256()
    ):
        raise ValueError("Signed assessment differs from its retained subject")
    reviewer = body["reviewer"]
    if subject.constituents.get(reviewer) != HUMAN or reviewer not in keys:
        raise PermissionError("Submit an assigned enrolled human reviewer")
    try:
        keys[reviewer].verify(
            bytes.fromhex(envelope["signature"]), canonical_json(body)
        )
    except (TypeError, ValueError, InvalidSignature):
        raise PermissionError(
            "Independent reviewer signature failed verification"
        ) from None
    return BlindedAimAssessment.model_validate(
        {**body, "receipt_sha256": canonical_sha256(envelope)}
    )


def _public_keys(enrollment):
    if not isinstance(enrollment, dict) or not 2 <= len(enrollment) <= 8:
        raise ValueError("A panel needs two to eight enrolled local reviewers")
    raw = {k: bytes.fromhex(v) for k, v in enrollment.items()}
    if (
        len({k.casefold() for k in raw}) != len(raw)
        or len(set(raw.values())) != len(raw)
        or any(not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", k) for k in raw)
    ):
        raise ValueError("Every enrolled reviewer needs a distinct identity and key")
    return {k: Ed25519PublicKey.from_public_bytes(v) for k, v in raw.items()}


def _response_name(reviewer):
    return "review-" + canonical_sha256(reviewer) + ".json"


def local_panel(registry, enrollment):
    keys = _public_keys(enrollment)
    root = Path(registry)

    def retain(subject, packet):
        directory = root / subject.sha256()
        _retain(directory, "subject.json", subject.model_dump(mode="json"))
        _retain(directory, "masked-packet.json", packet)

    def load(subject):
        for reviewer in keys:
            try:
                record = _read_json(root / subject.sha256() / _response_name(reviewer))
            except FileNotFoundError:
                continue
            yield _signed_item(subject, record, keys)

    def verify(subject, item):
        record = _read_json(root / subject.sha256() / _response_name(item.reviewer))
        return item == _signed_item(subject, record, keys)

    return RetainedCriticPanel(tuple(sorted(keys)), load, verify, retain)


def submit_signed_assessment(registry, enrollment, envelope):
    """Verify the external reviewer signature and retain the assessment."""
    subject_sha = envelope["assessment"]["subject_sha256"]
    if not _is_digest(subject_sha):
        raise ValueError("Invalid review subject")
    directory = Path(registry) / subject_sha
    subject = BlindedAimSubjectV2.model_validate(_read_json(directory / "subject.json"))
    if subject.sha256() != subject_sha:
        raise ValueError("Retained subject has changed")
    packet = _read_json(directory / "masked-packet.json", limit=16_000_000)
    if subject.masked_packet_sha256 != canonical_sha256(packet):
        raise ValueError("Retained masked packet has changed")
    item = _signed_item(subject, envelope, _public_keys(enrollment))
    _retain(directory, _response_name(item.reviewer), envelope)
    return item.receipt_sha256


def _host_policy(ctx):
    from devbench.core._hashing import decode_receipt_json
    from devbench.daemon.auth import STATE_DIR, read_file, state_directory

    policy = {}
    if not (ctx.workspace / STATE_DIR / "critic-policy.json").exists():
        return ctx.config
    try:
        with state_directory(ctx.workspace) as fd:
            policy = decode_receipt_json(read_file(fd, "critic-policy.json", 65536))
    except FileNotFoundError:
        raise PermissionError("Critic policy changed during access") from None
    if not isinstance(policy, dict) or any(
        not key.startswith("critic_") for key in policy
    ):
        raise ValueError("Invalid critic daemon policy")
    return {**policy, **ctx.config}


def host_panel(ctx, lineage_id):
    policy = _host_policy(ctx)
    enrollment = policy.get("critic_panel_public_keys")
    if enrollment is None:
        return None
    root = Path(policy.get("critic_panel_registry", ctx.workspace / ".critic-panels"))
    return local_panel(root / canonical_sha256(lineage_id), enrollment)


# A fresh interpreter, empty environment, no author session and no redirect delegation.
# The only selectable address comes from the trusted operator configuration.
_ENDPOINT_PROGRAM = """
import http.client, json, sys
from urllib.parse import urlsplit
request = json.load(sys.stdin)
address = urlsplit(request.pop("endpoint"))
client = http.client.HTTPSConnection(address.hostname, address.port, timeout=45)
client.request("POST", address.path or "/", body=json.dumps(request).encode(),
               headers={"Content-Type":"application/json"})
response = client.getresponse()
if response.status != 200:
    raise RuntimeError("Reviewer endpoint failed")
body = response.read(16385)
if len(body) > 16384:
    raise ValueError("Oversized reviewer response")
sys.stdout.buffer.write(body)
"""


def _rubric():
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["ratings", "rationale", "veto_codes"],
        "properties": {
            "ratings": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    k: {"enum": ["supports", "needs_evidence", "veto"]}
                    for k in DIMENSIONS
                },
                "required": list(DIMENSIONS),
            },
            "rationale": {"type": "string", "minLength": 1, "maxLength": 512},
            "veto_codes": {"type": "array", "maxItems": 8, "items": {"type": "string"}},
        },
    }


def configured_challenger(
    *, reviewer, endpoint, query_factory, allow_model_execution, guard=None
):
    from devbench.core._hashing import decode_receipt_json

    from .scientific_review_agent import EntitledReviewQuery

    address = urlsplit(endpoint)
    if (
        address.scheme != "https"
        or not address.hostname
        or address.username
        or address.password
        or address.query
        or address.fragment
    ):
        raise ValueError("Configure a trusted HTTPS reviewer endpoint")

    def assess(subject, packet):
        if allow_model_execution is not True:
            raise PermissionError("Challenger model execution requires authorization")
        handle = query_factory(packet)
        if (
            type(handle) is not EntitledReviewQuery
            or handle.result != packet
            or handle.descriptor().source_sha256 != subject.masked_packet_sha256
        ):
            raise PermissionError("An exact entitled challenger packet is required")

        def transmit(disclosed):
            request = {
                "endpoint": endpoint,
                "role": "challenger",
                "subject_sha256": subject.sha256(),
                "evidence": disclosed,
                "response_schema": _rubric(),
            }
            with tempfile.TemporaryDirectory() as cwd:
                proc = subprocess.run(
                    [sys.executable, "-I", "-S", "-c", _ENDPOINT_PROGRAM],
                    input=canonical_json(request),
                    capture_output=True,
                    env={},
                    cwd=cwd,
                    timeout=60,
                    check=True,
                )
            return decode_receipt_json(proc.stdout)

        action = handle.delivery.transmit(packet, transmit, _guard=guard)
        if not isinstance(action, dict) or action.keys() != {
            "ratings",
            "rationale",
            "veto_codes",
        }:
            raise ValueError("Reviewer must supply only the six-dimension assessment")
        body = {"reviewer": reviewer, "subject_sha256": subject.sha256(), **action}
        receipt = {
            "assessment": body,
            "context": handle.descriptor().model_dump(mode="json"),
            "endpoint_sha256": canonical_sha256(endpoint),
        }
        return BlindedAimAssessment.model_validate(
            {**body, "receipt_sha256": canonical_sha256(receipt)}
        )

    return IsolatedChallenger(reviewer, assess)


def host_challenger(ctx, lineage_id, *, evidence_roots):
    """Only explicit local configuration can authorize a fresh online reviewer."""
    from .evidence_access import AccessPolicy
    from .scientific_review_agent import EntitledReviewQuery

    settings = _host_policy(ctx)
    endpoint = settings.get("critic_endpoint")
    if not endpoint or settings.get("critic_model_execution_authorized") is not True:
        return None
    roots = tuple(sorted(set(evidence_roots)))
    if not roots or not all(_is_digest(x) for x in roots):
        raise ValueError("A challenger needs immutable evidence roots")
    reviewer = settings.get("critic_challenger_id", "isolated_challenger")

    def guard(db):
        if ctx.offline_only or ctx.protected(lineage_id, digests=roots, db=db):
            raise PermissionError("Challenger evidence is restricted")
        ctx.check_embargo(roots, db)

    def query(packet):
        if ctx.offline_only or ctx.session(lineage_id)["classification"] not in (
            "public",
            "synthetic",
        ):
            raise PermissionError(
                "AI critic is limited to authorized public and synthetic data"
            )
        gate = packet["gate"]
        broker = ctx.broker
        nonce = uuid.uuid4().hex
        source, context = "critic-source-" + nonce, "critic-context-" + nonce
        policy = AccessPolicy(
            "critic-" + gate,
            1,
            allow_outcomes=gate == RELEASE,
            allow_statistics=gate == RELEASE,
            allowed_roots=roots,
        )
        policy_sha = broker.register_policy(policy)
        broker.register_context(
            context,
            principal_id=reviewer,
            lineage_id=lineage_id,
            role="challenger",
            phase="design_initial" if gate == DESIGN else "publication_initial",
            policy_sha256=policy_sha,
        )
        broker.register_source(
            source,
            content_sha256=canonical_sha256(packet),
            roots=roots,
            classification="structural" if gate == DESIGN else "target_outcome",
        )
        return EntitledReviewQuery(
            "critic-query-" + nonce, packet, {}, broker.delivery(context, source)
        )

    return configured_challenger(
        guard=guard,
        reviewer=reviewer,
        endpoint=endpoint,
        query_factory=query,
        allow_model_execution=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Submit an externally signed local critic assessment."
    )
    parser.add_argument(
        "--registry",
        type=Path,
        required=True,
        help="Lineage-specific local panel directory",
    )
    parser.add_argument(
        "--public-keys",
        type=Path,
        required=True,
        help="Trusted reviewer-to-public-key JSON",
    )
    parser.add_argument(
        "--submission", type=Path, required=True, help="Signed assessment JSON"
    )
    args = parser.parse_args()
    print(
        submit_signed_assessment(
            args.registry, _read_json(args.public_keys), _read_json(args.submission)
        )
    )
