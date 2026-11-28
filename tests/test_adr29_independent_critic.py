"""Gate-specific independent critic, local signed reviews, and durable vetoes."""

from __future__ import annotations

import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from devbench.analysis import independent_critic as ic
from devbench.core._hashing import canonical_sha256
from devbench.core.thesis_blinded_review import (
    BlindedAimAssessment,
    BlindedAimSubject,
    BlindedAimSubjectV2,
)
from devbench.engine.workflow_operations import WorkflowOperationLedger
from rna_kernels.canonical import canonical_json
from tests.test_mcp_13_tool_control_plane import NAMES, _ok, control
from tests.test_research_daemon import _admission

__all__ = ["control"]


def facts():
    base = dict.fromkeys(ic._BOOLEAN_CHECKS, True)
    probes = {
        key: {
            "phase": "post_fit",
            "probe_id": key,
            "conclusion": "weakened",
            "hold_codes": [],
            "receipt_sha256": canonical_sha256(key),
        }
        for key in ("FP-LODO", "FP-COMP", "FP-NULL")
    }
    return {
        **base,
        "scientific_design": {
            "estimand": "Difference between arms",
            "biological_unit": "donor_id",
            "contrast": {
                "factor": "condition",
                "numerator": "treated",
                "denominator": "control",
            },
            "unit_counts": {"treated": 3, "control": 3},
            "method": "edgeR",
            "alternatives": ["DESeq2"],
            "probe_plan": ["FP-COMP", "FP-NULL", "FP-LODO"],
            "fdr": 0.05,
            "adjustment": "BH",
        },
        "claim_status": "supported",
        "design_rank": 2,
        "design_columns": 2,
        "marker_policy": "not_cluster_markers",
        "tested_universe": ["gene"],
        "tested_universe_sha256": canonical_sha256(["gene"]),
        "rows": [{"hypothesis_id": "gene", "p_value": 0.03, "q_value": 0.05}],
        "probes": probes,
        "required_probes": list(probes),
        "figure_pairs": [],
        "analysis_family": "B1",
        "literature_statuses": [],
        "claim_text": "Expression was associated with condition.",
    }


def run(data=None, **kwargs):
    default = dict(
        gate=ic.RELEASE,
        critic_origin=ic.VERIFIER,
        aim_id="aim",
        aim_version=1,
        aim_sha256="a" * 64,
        classification="synthetic",
        offline_only=False,
        contributors={"author"},
        facts=facts() if data is None else data,
    )
    return ic.run_critic(**{**default, **kwargs})


def ledger(path):
    log = WorkflowOperationLedger(path, scientific=True)
    binding = dict.fromkeys(
        (
            "cohort_sha256",
            "design_sha256",
            "procedure_sha256",
            "family_allocation_sha256",
            "exposure_basis_sha256",
            "policy_sha256",
        ),
        "a" * 64,
    )
    log.scientific.commit(
        "study",
        expected_revision=0,
        record={"kind": "binding", "record_id": "binding-1", **binding},
    )
    return log


def test_v1_canonical_replay_and_v2_quorum():
    raw = {
        "format": "devbench.blinded-aim-subject/1",
        "aim_id": "aim",
        "aim_version": 1,
        "approved_aim_sha256": "a" * 64,
        "outcome_sha256": "b" * 64,
        "masked_packet_sha256": "c" * 64,
        "reviewers": ["one", "two"],
    }
    assert BlindedAimSubject.model_validate(raw).sha256() == canonical_sha256(raw)
    new = {
        **raw,
        "format": "devbench.blinded-aim-subject/2",
        "gate": ic.RELEASE,
        "critic_origin": ic.HUMAN,
        "constituents": {"one": ic.HUMAN, "two": ic.HUMAN},
    }
    assert BlindedAimSubjectV2.model_validate(new).sha256() != canonical_sha256(raw)
    with pytest.raises(ValueError):
        BlindedAimSubjectV2.model_validate(
            {**new, "reviewers": ["one"], "constituents": {"one": ic.HUMAN}}
        )
    with pytest.raises(ValueError):
        BlindedAimSubjectV2.model_validate({**new, "critic_origin": "hybrid"})
    with pytest.raises(ValueError):
        BlindedAimSubjectV2.model_validate({**new, "gate": ic.DESIGN})


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("a1_verified", False, "VETO_DONOR_FORENSICS"),
        ("count1_verified", False, "VETO_COUNT1_VIOLATION"),
        ("independent_units", False, "VETO_PSEUDOREPLICATION"),
        ("design_rank", 1, "VETO_CONFOUNDED_DESIGN"),
        ("representation_admitted", False, "VETO_REPRESENTATION_NOT_ADMITTED"),
        ("classical_baseline_verified", False, "VETO_MISSING_CLASSICAL_BASELINE"),
        ("marker_policy", "unsplit", "VETO_DOUBLE_DIPPING"),
        ("actor_approval_verified", 1, "VETO_UNATTRIBUTED_APPROVAL"),
        ("probe_plan_frozen", False, "VETO_UNFROZEN_PROBES"),
        ("outcome_blind_qc", False, "VETO_QC_RETENTION"),
        ("multiplicity_frozen", False, "VETO_MULTIPLICITY"),
    ],
)
def test_design_gate_rejects_missing_proof(field, value, code):
    result = run({**facts(), field: value}, gate=ic.DESIGN)
    assert result["status"] == "vetoed" and code in result["veto_codes"]
    assert len(result["assessments"][0]["ratings"]) == 6


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("tested_universe_sha256", "0" * 64, "VETO_TESTED_UNIVERSE_MISMATCH"),
        (
            "rows",
            [{"hypothesis_id": "alien", "p_value": 0.5, "q_value": 0.6}],
            "VETO_TESTED_UNIVERSE_MISMATCH",
        ),
        (
            "rows",
            [{"hypothesis_id": "gene", "p_value": 0.7, "q_value": 0.6}],
            "VETO_INVALID_PROBABILITIES",
        ),
        (
            "rows",
            [{"hypothesis_id": "gene", "p_value": float("nan"), "q_value": 0.6}],
            "VETO_NONFINITE_RESULT",
        ),
        ("literature_statuses", ["retracted"], "VETO_LITERATURE_RETRACTED"),
        (
            "literature_statuses",
            ["correction_unreviewed"],
            "literature_corpus_correction_unreviewed",
        ),
        ("probes", {}, "VETO_UNASSESSED_LODO"),
    ],
)
def test_release_evidence(field, value, code):
    assert code in run({**facts(), field: value})["veto_codes"]


@pytest.mark.parametrize("family", ["B5", "B6", "B9"])
def test_associative_claim_overreach(family):
    data = {
        **facts(),
        "analysis_family": family,
        "claim_text": "The inferred program directly regulates cell death.",
    }
    assert "VETO_CAUSAL_OVERREACH" in run(data)["veto_codes"]


def test_asymmetric_lodo_and_infeasibility():
    data = facts()
    lodo = data["probes"]["FP-LODO"]
    lodo["hold_codes"] = ["single_donor_driven_signal"]
    assert "VETO_SINGLE_DONOR_DRIVEN" in run(data)["veto_codes"]
    lodo.update(
        hold_codes=[],
        conclusion="inconclusive",
        infeasibility_reason="insufficient_df_for_lodo",
    )
    assert run(data)["status"] == "passed"
    lodo.update(
        infeasibility_reason=None, advisories=["small_n_lodo_power_sensitivity"]
    )
    assert run(data)["status"] == "passed"
    lodo.update(infeasibility_reason="missing_lodo_refits", advisories=[])
    assert "VETO_UNASSESSED_LODO" in run(data)["veto_codes"]
    data["probes"].pop("FP-LODO")
    data["required_probes"] = []
    assert "VETO_UNASSESSED_LODO" in run(data)["veto_codes"]


def test_independent_numeric_sidecar():
    def artifact(data, kind, representation):
        return SimpleNamespace(
            kind=kind,
            representation=representation,
            sha256=hashlib.sha256(data).hexdigest(),
            data=data,
        )

    figure = artifact(b"%PDF-1.4\n", "figure", "pdf")
    numeric = artifact(b"id,value\ng1,2\n", "table", "csv")
    rendering = {
        "plot": {
            "status": "rendered",
            "image_sha256": figure.sha256,
            "data_sha256": numeric.sha256,
            "plot_state": {"render_verified": True},
        }
    }
    pair = {
        "reference": {
            "step_id": "plot",
            "figure_port": "figure",
            "numeric_port": "numeric",
            "report_port": "report",
            "figure_suffix": ".pdf",
        },
        "figure": figure,
        "numeric": numeric,
        "report": artifact(canonical_json(rendering), "table", "json"),
        "opener": lambda art: io.BytesIO(art.data),
        "expected_numeric_sha256": numeric.sha256,
    }
    data = {**facts(), "figure_pairs": [pair]}
    assert run(data)["status"] == "passed"
    pair["expected_numeric_sha256"] = hashlib.sha256(b"id,value\ng1,4\n").hexdigest()
    assert "VETO_PLOT_SIDECAR_MISMATCH" in run(data)["veto_codes"]


def test_gate1_exposes_only_allowlisted_design():
    captured = []

    def assess(subject, packet):
        captured.append(packet)
        return BlindedAimAssessment(
            reviewer="isolated",
            subject_sha256=subject.sha256(),
            receipt_sha256="d" * 64,
            ratings=dict.fromkeys(ic.DIMENSIONS, "supports"),
            rationale="Design reviewed",
        )

    data = {
        **facts(),
        "scratchpad": "SECRET-REASONING",
        "claim_text": "SECRET-OUTCOME",
        "rows": object(),
    }
    kwargs = {
        "critic_origin": "hybrid",
        "challenger": ic.IsolatedChallenger("isolated", assess),
        "gate": ic.DESIGN,
    }
    assert run(data, **kwargs)["status"] == "passed"
    assert "SECRET" not in json.dumps(captured)
    assert "rows" not in captured[0] and "claim_text" not in captured[0]
    with pytest.raises(PermissionError, match="Blinded reviewers must be independent"):
        run(data, contributors=iter(["ISOLATED"]), **kwargs)


@pytest.mark.parametrize(
    ("classification", "offline_only"),
    [
        ("private", False),
        ("clinical", False),
        ("unclassified", False),
        ("public", True),
    ],
)
def test_ai_rejected_before_dispatch(classification, offline_only):
    def denied(*args):
        pytest.fail("Private or offline review dispatched")

    with pytest.raises(PermissionError):
        run(
            classification=classification,
            offline_only=offline_only,
            critic_origin=ic.AI,
            challenger=ic.IsolatedChallenger("isolated", denied),
        )


def test_automated_release_ceiling_and_human_requirement():
    auto = run({**facts(), "independent_corroboration": True})
    assert (
        auto["claim_tier"],
        auto["ai_critic_verified"],
        auto["clinical_release_allowed"],
    ) == ("L2_statistically_calibrated", True, False)
    assert run(classification="private")["status"] == "needs_evidence"
    assert run(critic_origin=ic.AI)["status"] == "needs_evidence"


def signed_envelope(key, reviewer, subject):
    body = {
        "reviewer": reviewer,
        "subject_sha256": subject,
        "ratings": dict.fromkeys(ic.DIMENSIONS, "supports"),
        "rationale": "Reviewed the masked evidence.",
        "veto_codes": [],
    }
    return {"assessment": body, "signature": key.sign(canonical_json(body)).hex()}


def test_signed_local_panel_l3_and_tamper(tmp_path):
    private = {name: Ed25519PrivateKey.generate() for name in ("member-A", "member-B")}
    enrolled = {
        name: k.public_key().public_bytes_raw().hex() for name, k in private.items()
    }
    panel = ic.local_panel(tmp_path, enrolled)
    data = facts()
    kwargs = dict(panel=panel, critic_origin=ic.HUMAN, classification="clinical")
    opened = run(data, **kwargs)
    assert opened["status"] == "needs_evidence"
    subject = opened["subject_sha256"]
    for i, (name, key) in enumerate(private.items()):
        envelope = signed_envelope(key, name, subject)
        if i == 0:
            wrong = {
                **envelope,
                "assessment": {**envelope["assessment"], "rationale": "forged"},
            }
            with pytest.raises(PermissionError):
                ic.submit_signed_assessment(tmp_path, enrolled, wrong)
        ic.submit_signed_assessment(tmp_path, enrolled, envelope)
        assert run(data, **kwargs)["status"] == (
            "needs_evidence" if i == 0 else "passed"
        )
    assert run(data, **kwargs)["claim_tier"] == "L2_statistically_calibrated"
    assert (
        run({**data, "independent_corroboration": True}, **kwargs)["claim_tier"]
        == "L2_statistically_calibrated"
    )
    validated = {
        **data,
        "independent_corroboration": True,
        "independent_corroboration_sha256": "f" * 64,
    }
    resubject = run(validated, **kwargs)
    assert (
        resubject["status"] == "needs_evidence"
        and resubject["subject_sha256"] != subject
    )
    for name, key in private.items():
        ic.submit_signed_assessment(
            tmp_path, enrolled, signed_envelope(key, name, resubject["subject_sha256"])
        )
    supported = run(validated, **kwargs)
    assert supported["claim_tier"] == "L3_scientifically_supported"
    assert supported["clinical_release_allowed"] is False
    with pytest.raises(PermissionError):
        run(data, **kwargs, contributors={"MEMBER-B"})
    with pytest.raises(ValueError):
        ic.local_panel(
            tmp_path, {"member-A": enrolled["member-A"], "alias": enrolled["member-A"]}
        )


def test_hold_coupling_replay_and_rollback(tmp_path):
    log = ledger(tmp_path / "authority.sqlite")
    lifecycle = ic.CriticReviewHoldLifecycle(log.scientific, "study")
    result = run({**facts(), "count1_verified": False})
    with pytest.raises(RuntimeError), log.scientific._execution_tx("study") as db:
        lifecycle.open_critic_hold(
            aim_id="aim", gate=ic.RELEASE, review=result, connection=db
        )
        raise RuntimeError("rollback")
    assert not lifecycle.state()["holds"]
    hold = lifecycle.open_critic_hold(aim_id="aim", gate=ic.RELEASE, review=result)
    assert hold == lifecycle.open_critic_hold(
        aim_id="aim", gate=ic.RELEASE, review=result
    )
    record = lifecycle.state()["holds"][hold]
    assert record["status"] == "open"
    assert record["objection"]["predicate"]["kind"] == "CounterevidenceResolved"


def test_entitled_subprocess_boundary_and_response(control, monkeypatch):
    ctx = control
    counts = ctx.input_root / "counts.csv"
    counts.write_text("gene,s1,s2\na,1,2\n")
    registration = _ok(ctx, NAMES[2], _admission(counts))
    sid = registration["session_id"]
    sha = registration["artifact"]["sha256"]
    ctx.offline_only = False
    ctx.config.update(
        critic_endpoint="https://critic.example/review",
        critic_model_execution_authorized=True,
    )
    sent = []

    def child(args, *, input, capture_output, env, cwd, timeout, check):
        assert "-I" in args and "-S" in args and env == {}
        req = json.loads(input)
        sent.append(req)
        return SimpleNamespace(
            stdout=canonical_json(
                {
                    "ratings": dict.fromkeys(ic.DIMENSIONS, "supports"),
                    "rationale": "Design examined.",
                    "veto_codes": [],
                }
            )
        )

    monkeypatch.setattr(ic.subprocess, "run", child)
    challenger = ic.host_challenger(ctx, sid, evidence_roots=[sha])
    result = run(gate=ic.DESIGN, critic_origin=ic.AI, challenger=challenger)
    assert result["status"] == "passed" and sent[0]["role"] == "challenger"
    assert "probabilities" not in sent[0]["evidence"]
    assert len(sent[0]["response_schema"]["properties"]["ratings"]["required"]) == 6
    monkeypatch.setattr(
        ic.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=b'{"ratings":{}}'),
    )
    with pytest.raises(ValueError):
        run(gate=ic.DESIGN, critic_origin=ic.AI, challenger=challenger)


def test_actual_private_digest_prevents_egress(control, monkeypatch):
    ctx = control
    counts = ctx.input_root / "pub.csv"
    counts.write_text("gene,s1,s2\na,1,2\n")
    reg = _ok(ctx, NAMES[2], _admission(counts))
    sid, sha = reg["session_id"], reg["artifact"]["sha256"]
    ctx.offline_only = False
    ctx.config.update(
        critic_endpoint="https://critic.example/review",
        critic_model_execution_authorized=True,
    )
    challenger = ic.host_challenger(ctx, sid, evidence_roots=[sha])
    with ctx.authority.daemon_transaction() as db:
        db.execute("INSERT INTO mcp_private_digests VALUES (?)", (sha,))

    def denied(*args, **kwargs):
        pytest.fail("Taint reached provider")

    monkeypatch.setattr(ic.subprocess, "run", denied)
    with pytest.raises(PermissionError):
        run(gate=ic.DESIGN, critic_origin=ic.AI, challenger=challenger)


def test_owner_only_daemon_policy(workspace_tmp_path):
    from devbench.daemon.auth import STATE_DIR, state_directory, write_file

    folder = workspace_tmp_path
    ctx = SimpleNamespace(config={}, workspace=folder)
    with state_directory(folder, create=True) as fd:
        write_file(
            fd,
            "critic-policy.json",
            canonical_json({"critic_model_execution_authorized": False}),
        )
    assert ic._host_policy(ctx)["critic_model_execution_authorized"] is False
    (folder / STATE_DIR / "critic-policy.json").chmod(0o644)
    with pytest.raises(PermissionError):
        ic._host_policy(ctx)


def test_causal_limit_acknowledged():
    result = run(
        {
            **facts(),
            "analysis_family": "B5",
            "claim_text": (
                "Expression was associated with order. These data do not "
                "establish direct promoter binding or causality."
            ),
        }
    )
    assert "VETO_CAUSAL_OVERREACH" not in result["veto_codes"]


def test_needs_evidence_blocks_without_veto():
    def partial(subject, _):
        ratings = dict.fromkeys(ic.DIMENSIONS, "supports")
        ratings["units"] = "needs_evidence"
        return BlindedAimAssessment(
            reviewer="challenger",
            subject_sha256=subject.sha256(),
            receipt_sha256="d" * 64,
            ratings=ratings,
            rationale="Biological independence remains unresolved.",
        )

    result = run(
        challenger=ic.IsolatedChallenger("challenger", partial), critic_origin="hybrid"
    )
    assert result["status"] == "needs_evidence"
    assert not result["veto_codes"] and result["clinical_release_allowed"] is False


def test_scientific_context_design_and_intelligible_release():
    data = facts()
    data["rows"] = [
        {
            "hypothesis_id": "ENSG00000141510",
            "p_value": 0.001,
            "q_value": 0.005,
            "log2fc": 1.4,
        }
    ]
    data["tested_universe"] = ["ENSG00000141510"]
    data["tested_universe_sha256"] = canonical_sha256(data["tested_universe"])
    data["claim_text"] = (
        "ENSG00000141510 expression was higher in treated donors. /Patients/Jane-Doe"
    )
    data["scientific_design"]["covariates"] = ["batch", "Jane-Doe-Sentinel"]
    design, failures = ic._inspect(ic.DESIGN, data)
    assert not any(failures.values())
    context = design["scientific_design"]
    assert context["estimand"] == "difference between arms"
    assert context["biological_unit"] == "donor id"
    assert context["contrast"]["numerator"] == {
        "label": "treated",
        "independent_units": 3,
    }
    assert (
        context["method"]["method"] == "edgeR"
        and context["alternative_methods"][0]["method"] == "DESeq2"
    )
    assert "FP-LODO" in context["threats"]
    assert "Jane-Doe" not in json.dumps(design) and "ENSG" not in json.dumps(design)
    release, failures = ic._inspect(ic.RELEASE, data)
    assert not any(failures.values())
    assert release["probabilities"][0]["feature_id"] == "ENSG00000141510"
    assert release["probabilities"][0]["log2fc"] == 1.4
    assert (
        "ENSG00000141510 expression was higher in treated donors"
        in release["claim_excerpt"]
    )
    assert "Jane" not in json.dumps(release) and "Jane-Doe" not in json.dumps(release)


@pytest.mark.parametrize(
    ("field", "outcome"),
    [
        ("estimand", "15 significant discoveries in arm A"),
        ("method", "padj=0.0005"),
        ("target_discoveries", ["ENSG00000141510"]),
    ],
)
def test_target_contaminated_design_prevents_dispatch(field, outcome):
    data = facts()
    data["scientific_design"][field] = outcome

    def no_dispatch(*args):
        pytest.fail("Target-contaminated gate dispatched a challenger")

    result = run(
        data,
        gate=ic.DESIGN,
        critic_origin=ic.AI,
        challenger=ic.IsolatedChallenger("reviewer", no_dispatch),
    )
    assert result["status"] == "vetoed"
    assert "VETO_UNVERIFIED_SCIENTIFIC_DESIGN" in result["veto_codes"]


def test_hybrid_private_panel_authorization_at_consumption(tmp_path):
    signers = {r: Ed25519PrivateKey.generate() for r in ("one", "two")}
    keys = {r: k.public_key().public_bytes_raw().hex() for r, k in signers.items()}
    kwargs = dict(
        panel=ic.local_panel(tmp_path, keys),
        critic_origin="hybrid",
        classification="private",
        offline_only=True,
    )
    request = run(**kwargs)
    for r, k in signers.items():
        ic.submit_signed_assessment(
            tmp_path, keys, signed_envelope(k, r, request["subject_sha256"])
        )
    review = run(**kwargs)
    auth = dict(
        contributors={"author"},
        classification="private",
        offline_only=True,
        gate=ic.RELEASE,
    )
    assert review["status"] == "passed" and ic.recheck_critic_authorization(
        review, **auth
    )
    with pytest.raises(PermissionError, match="independent"):
        ic.recheck_critic_authorization(review, **{**auth, "contributors": {"ONE"}})
    with pytest.raises(PermissionError):
        ic.recheck_critic_authorization(
            review, **{**auth, "classification": "clinical"}
        )
    shortened = {**review, "assessments": review["assessments"][:-1]}
    with pytest.raises(PermissionError):
        ic.recheck_critic_authorization(shortened, **auth)
    changed = {**review, "critic_origin": ic.AI}
    with pytest.raises(PermissionError):
        ic.recheck_critic_authorization(changed, **auth)
    with pytest.raises(PermissionError):
        ic.recheck_critic_authorization(
            review, **auth, expected_subject_sha256="0" * 64
        )
    with pytest.raises(PermissionError):
        run(**kwargs, challenger=ic.IsolatedChallenger("ai", lambda *_: None))


def test_unexecuted_probe_and_foreign_measurements_never_exempt():
    data = facts()
    data["probes"]["FP-LODO"].update(
        conclusion="inconclusive",
        infeasibility_reason="insufficient_covariate_observations",
    )
    assert "VETO_UNASSESSED_LODO" in run(data)["veto_codes"]


def test_claim_contradicting_retained_estimates_blocks_release():
    assert (
        "VETO_CONTRADICTED_CLAIM"
        in run({**facts(), "claim_status": "no_significant_finding"})["veto_codes"]
    )


def test_ambient_exemption_requires_independent_inventory():
    data = facts()
    data["required_probes"].append("FP-AMBIENT")
    data["probes"]["FP-AMBIENT"] = {
        "probe_id": "FP-AMBIENT",
        "phase": "post_fit",
        "conclusion": "inconclusive",
        "infeasibility_reason": "missing_raw_droplet_matrix",
        "receipt_sha256": "f" * 64,
        "hold_codes": [],
    }
    assert "VETO_UNASSESSED_AMBIENT" in run(data)["veto_codes"]
    data["unavailable_probe_inputs"] = {"FP-AMBIENT": "missing_raw_droplet_matrix"}
    assert run(data)["status"] == "passed"


@pytest.mark.parametrize(
    "origin,online", [(ic.HUMAN, False), ("hybrid", False), ("hybrid", True)]
)
@pytest.mark.parametrize(
    "ratings",
    [
        ("supports", "supports"),
        ("supports", "needs_evidence"),
        ("supports", "veto"),
        ("veto", "supports"),
    ],
)
def test_signed_panel_hold_survives_poll_and_admits_disposition(
    tmp_path, origin, online, ratings
):
    log = ledger(tmp_path / "authority.sqlite")
    lifecycle = ic.CriticReviewHoldLifecycle(log.scientific, "study")
    keys = {r: Ed25519PrivateKey.generate() for r in ("one", "two")}
    enrollment = {r: k.public_key().public_bytes_raw().hex() for r, k in keys.items()}
    registry = tmp_path / "panel"
    kwargs = dict(
        panel=ic.local_panel(registry, enrollment),
        critic_origin=origin,
        classification="private",
        offline_only=True,
    )
    if online:

        def challenge(subject, packet):
            return BlindedAimAssessment(
                reviewer="challenger",
                subject_sha256=subject.sha256(),
                receipt_sha256="d" * 64,
                ratings=dict.fromkeys(ic.DIMENSIONS, "supports"),
                rationale="Independent public assessment.",
            )

        kwargs.update(
            classification="public",
            offline_only=False,
            challenger=ic.IsolatedChallenger("challenger", challenge),
        )
    opened = run(**kwargs)
    subject = opened["subject_sha256"]

    def hold(review):
        return lifecycle.open_critic_hold(aim_id="aim", gate=ic.RELEASE, review=review)

    wait = hold(opened)
    assert (
        lifecycle.state()["holds"][wait]["objection"]["predicate"]["owner_id"]
        == "signed-panel-quorum"
    )
    adverse_hold = None
    for name, rating in zip(("one", "two"), ratings, strict=True):
        envelope = signed_envelope(keys[name], name, subject)
        assessment = envelope["assessment"]
        assessment["ratings"]["claim_scope"] = rating
        if rating == "veto":
            assessment["veto_codes"] = ["VETO_HUMAN_CLAIM"]
        envelope["signature"] = keys[name].sign(canonical_json(assessment)).hex()
        ic.submit_signed_assessment(registry, enrollment, envelope)
        reviewed = run(**kwargs)
        if name == "one" and rating == "veto":
            assert reviewed["status"] == "vetoed"
            adverse_hold = hold(reviewed)
        elif name == "one":
            assert reviewed["status"] == "needs_evidence"
            assert hold(reviewed) == wait
            with log.scientific._execution_tx("study") as db:
                assert not lifecycle.resolve_panel_quorum(db, wait, reviewed)
    if set(ratings) == {"supports"}:
        assert reviewed["status"] == "passed"
        with log.scientific._execution_tx("study") as db:
            assert lifecycle.resolve_panel_quorum(db, wait, reviewed)
    else:
        assert reviewed["status"] == (
            "vetoed" if "veto" in ratings else "needs_evidence"
        )
        replacement = hold(reviewed)
        assert replacement != wait
        if adverse_hold:
            assert replacement == adverse_hold
        substance = lifecycle.state()["holds"][replacement]
        assert substance["status"] == "open"
        assert substance["objection"]["predicate"]["kind"] == "CounterevidenceResolved"
        assert hold(reviewed) == replacement
    assert lifecycle.state()["holds"][wait]["status"] == "resolved"


@pytest.mark.parametrize("status", ["supported", "partially_supported"])
def test_positive_claim_requires_discovery_at_frozen_fdr(status):
    data = facts()
    data.update(
        claim_status=status,
        rows=[{"hypothesis_id": "gene", "p_value": 0.1, "q_value": 0.2}],
    )
    review = run(data)
    assert review["status"] == "vetoed"
    assert review["assessments"][0]["ratings"]["claim_scope"] == "veto"
    assert "VETO_CONTRADICTED_CLAIM" in review["veto_codes"]
