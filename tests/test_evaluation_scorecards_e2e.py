"""Public entry points exercised exclusively with synthetic evaluator-owned evidence."""

import json
from copy import deepcopy

import pytest

from devbench.analysis import evaluation_campaign as campaign
from devbench.analysis.evaluation_contracts import AdmissionPolicy
from devbench.analysis.external_benchmarks import external_fixture
from devbench.analysis.rna_release_evaluation import canonical_json_bytes, record_digest
from devbench.analysis.scorecard_fixtures import fixture_card
from scripts.run_rna_investigation_evaluation import main
from tests.test_evaluation_admission_and_bounds import (
    make_fixture_ledger,
    make_fixture_policy,
)
from tests.test_external_benchmarks_and_expert_panel import _panel


@pytest.fixture(scope="module")
def records():
    policy = make_fixture_policy().model_dump()
    observations = {}
    for i in range(1, 7):
        card = (fixture_card if i < 5 else external_fixture)(i)
        policy["designs"][str(i)] = card.design
        observations[str(i)] = card.observations
        for stratum in card.design.get("strata", {}).values():
            for endpoint, delta in stratum.get("deltas", {}).items():
                policy["claims"].append(
                    dict(card=i, endpoint=endpoint, delta=delta, kind="confirmatory")
                )
    # Executed alternatives intentionally missing in one comparison.
    row = observations["4"]["strata"]["spatial_depth"]["studies"]
    next(iter(row.values()))["receipts"].clear()
    policy["axes_b"].append("untested")
    ledger = make_fixture_ledger(AdmissionPolicy.model_validate(policy))
    return policy, dict(
        policy_sha256=record_digest(policy), ledger=ledger, observations=observations
    )


@pytest.mark.parametrize("rule", range(1, 9))
def test_all_eight_preconditions(records, rule):
    policy, data = records
    p, ledger = deepcopy(policy), deepcopy(data["ledger"])
    if rule == 1:
        p["protocol"]["candidate_source"] = None
    elif rule == 2:
        p["governance"]["tier"] = "solo"
    elif rule == 3:
        p["protocol"]["tolerances"].pop()
    elif rule == 4:
        s = p["protocol"]["studies"][-1]
        p["protocol"]["studies"].append(
            {**s, "study_id": "related", "partition": "pilot"}
        )
    elif rule == 5:
        p["claims"][0]["delta"] = 0.05
    elif rule == 6:
        p["protocol"]["arms"][0]["invocation_receipt"] = None
    elif rule == 7:
        ledger["attempts"][0]["status"] = "blocked"
        ledger["attempts"].pop(0)
    else:
        p["protocol"]["utility_floor"] = 0.99
    root = record_digest(policy if rule == 8 else p)
    with pytest.raises(ValueError):
        campaign.validate_campaign_admission(
            AdmissionPolicy.model_validate(p), root, ledger
        )


def test_program_entrypoints_and_replay(records, tmp_path, capsys):
    policy, evidence = records
    for name, data in [("policy", policy), ("evidence", evidence)]:
        (tmp_path / name).write_bytes(canonical_json_bytes(data))
    args = [
        "--workspace",
        str(tmp_path),
        "--policy",
        str(tmp_path / "policy"),
        "--expected-policy-root",
        record_digest(policy),
    ]
    assert main(["validate-admission", *args]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "software_fixture"
    package, replay = tmp_path / "package", tmp_path / "replay"
    assert (
        main(
            [
                "score-campaign",
                *args,
                "--expected-evidence-root",
                record_digest(evidence),
                "--evidence",
                str(tmp_path / "evidence"),
                "--output",
                str(package),
            ]
        )
        == 0
    )
    root = json.loads(capsys.readouterr().out)["root_sha256"]
    result = json.loads((package / "envelope.json").read_bytes())
    assert (
        result["clinical_release_allowed"] is result["clinically_validated_L4"] is False
    )
    assert [c["card"] for c in result["scorecards"]] == list(range(1, 7))
    assert [c["claim"] for c in result["cells"]] == ["uncalibrated_L1", "unmeasured"]
    assert "composite" not in result
    assert any(
        s["status"] == "failed" and s["stratum"] == "spatial_depth"
        for s in result["scorecards"][3]["strata"]
    )
    receipt = campaign.replay_release_scores(package, root, replay, workspace=tmp_path)
    assert receipt["original_root_sha256"] == root
    assert (package / "dossier.md").read_bytes() == (replay / "dossier.md").read_bytes()
    (package / "dossier.md").write_text("modified")
    with pytest.raises(ValueError, match="member changed"):
        campaign.replay_release_scores(
            package, root, tmp_path / "invalid", workspace=tmp_path
        )


@pytest.mark.parametrize("case", ["agreement", "disagreement", "ai"])
def test_panel_cli(case, tmp_path, capsys):
    panel = _panel(external_fixture(6)).model_dump()
    if case == "ai":
        panel["design"]["panel"]["reviewers"][0]["origin"] = "ai_critic_review"
    if case == "disagreement":
        rows = panel["observations"]["panel"]["reviewers"]
        votes = rows["synthetic-B"]["scores"]["case-01"]
        for dim, value in votes.items():
            votes[dim] = 6 - value
    path = tmp_path / "panel"
    path.write_bytes(canonical_json_bytes(panel))
    status = main(
        [
            "adjudicate-panel",
            "--workspace",
            str(tmp_path),
            "--panel",
            str(path),
            "--expected-panel-root",
            record_digest(panel),
        ]
    )
    decision = json.loads(capsys.readouterr().out)
    assert (status == 0) == decision["adjudicated"] == (case == "agreement")
    assert decision["reliable"] == (case == "agreement")


def test_runtime_captures_bind_live_opportunities_to_terminal_attempts():
    # Test the custody contract alone using synthetic records; no L3 output.
    raw = make_fixture_policy().model_dump()
    a = raw["assignments"][0]
    spec = {
        "cell": raw["controls"]["execution_bindings"][0]["cell"],
        "opportunities": ["one"],
        "assignment_ids": {"one": a["assignment_id"]},
        "execution": "full_agent",
    }
    raw["designs"] = {str(i): {"strata": {}} for i in range(1, 7)}
    raw["designs"]["1"]["strata"]["agent.negative_finding"] = spec
    policy = AdmissionPolicy.model_validate(raw)
    lgr = make_fixture_ledger(policy)
    obs = {"status": "completed", "exposed_discoveries": []}
    tid = a["attempt_ids"][0]
    capture = {
        "attempt_id": tid,
        "observation_hashes": {
            "1": {"agent.negative_finding": {"one": record_digest(obs)}}
        },
    }
    evidence = {
        "observations": {
            "1": {"strata": {"agent.negative_finding": {"studies": {"one": obs}}}}
        },
        "execution_captures": {tid: capture},
        "ledger": lgr,
    }
    lgr["attempts"][0]["invocation"]["sha256"] = record_digest(capture)
    campaign._verify_agent_records(policy, evidence)
    lgr["attempts"][0]["status"] = "timeout"
    with pytest.raises(ValueError, match="contradicts"):
        campaign._verify_agent_records(policy, evidence)
    lgr["attempts"][0]["status"] = "completed"
    obs["exposed_discoveries"] = ["new"]
    with pytest.raises(ValueError, match="cumulative ledger exposures"):
        campaign._verify_agent_records(policy, evidence)


def test_live_paired_diagnostics_use_one_terminal_observation_per_cluster():
    from devbench.analysis.evaluation_bounds import matched_arm_diagnostics

    raw = make_fixture_policy()
    ledger = make_fixture_ledger(raw)
    # Restrict this arithmetic test to one 30-study stratum and three matched arms.
    studies, assignments, attempts, outcomes = [], [], [], []
    for index in range(30):
        sid = f"study-{index}"
        study = deepcopy(raw.protocol["studies"][0])
        study.update(study_id=sid, underlying_study_id=sid, biological_source_ids=[sid])
        studies.append(study)
        for arm in ("B", "C", "D"):
            aid, tid = f"{sid}-{arm}", f"{sid}-{arm}-attempt"
            assignments.append(
                dict(
                    study_id=sid,
                    assignment_id=aid,
                    arm_id=arm,
                    expected_attempt_ids=[tid],
                )
            )
            x = deepcopy(ledger["attempts"][0])
            x.update(attempt_id=tid, assignment_id=aid)
            x["usage"]["spend_usd"] = float(index + 1) if arm == "D" else 0.0
            if index == 0 and arm == "C":
                x["usage"]["spend_usd"] = None
            attempts.append(x)
            o = deepcopy(ledger["outcomes"][0])
            o.update(assignment_id=aid, terminal_attempt_id=tid, useful=arm == "D")
            outcomes.append(o)
    rows = matched_arm_diagnostics(
        {"studies": studies},
        dict(assignments=assignments, attempts=attempts, outcomes=outcomes),
    )
    assert [r["confidence_scope"] for r in rows] == ["nominal", "nominal"]
    assert rows[0]["useful_completion"][0]["interval"][0] > 0.85
    assert rows[0]["paired_completion"]["n"] == rows[0]["paired_spend"]["n"] == 30
    assert rows[1]["paired_spend"] is None


def test_partial_exposure_survives_successful_retry():
    a = (
        make_fixture_policy()
        .assignments[0]
        .model_copy(update={"attempt_ids": ["first", "retry"]})
    )
    attempts = {
        "first": {
            "exposures_known": True,
            "hypotheses": [
                {"hypothesis_id": "gene", "exposed": True, "retained": False}
            ],
        },
        "retry": {"exposures_known": True, "hypotheses": []},
    }
    row = {"status": "completed", "exposed_discoveries": []}
    with pytest.raises(ValueError, match="cumulative ledger"):
        campaign._verify_exposure_history(row, a, attempts)
    row["exposed_discoveries"] = ["gene"]
    campaign._verify_exposure_history(row, a, attempts)
    attempts["first"]["exposures_known"] = False
    with pytest.raises(ValueError, match="unknown prior exposure"):
        campaign._verify_exposure_history(row, a, attempts)


def test_pooled_endpoint_cannot_qualify_two_capability_cells():
    from devbench.analysis.capability_envelope import _protocol_checks
    from devbench.analysis.rna_release_evaluation import account_release_campaign

    policy = make_fixture_policy()
    ledger = make_fixture_ledger(policy)
    accounting = account_release_campaign(policy.protocol, ledger)
    # Feed the projection the same high pooled estimate for two cells.
    bindings = policy.controls["execution_bindings"]
    split_id = bindings[0]["assignment_ids"].pop(0)
    bindings.append(
        {
            "cell": {"axis_a": "other", "axis_b": "research"},
            "assignment_ids": [split_id],
        }
    )
    key = next(iter(accounting["endpoint_scores"]))
    report = accounting["endpoint_scores"][key]
    same_arm = next(
        a
        for a in ledger["assignments"]
        if a["arm_id"] == "A0" and a["assignment_id"] != split_id
    )
    report["assignment_ids"] = [split_id, same_arm["assignment_id"]]
    _, passed = _protocol_checks(policy, ledger, accounting)
    assert not any(passed.values())


@pytest.mark.parametrize("seat", ["reviewer", "tie_breaker"])
def test_campaign_participant_excluded_from_panel(records, seat):
    protocol = deepcopy(records[0])
    panel = protocol["designs"]["6"]["cohorts"]["kang_2018_pbmc"]["panel"]
    reviewer = panel["reviewers"][0] if seat == "reviewer" else panel["tie_breaker"]
    reviewer["person_id"] = protocol["governance"]["participants"][0].upper() + "_"
    with pytest.raises(ValueError, match="participants cannot serve on expert panel"):
        campaign.validate_campaign_admission(
            AdmissionPolicy.model_validate(protocol), record_digest(protocol)
        )


def _verify_captured_row(monkeypatch, card, status, observations, row=None):
    policy = make_fixture_policy()
    assignment = policy.assignments[0]
    ledger = make_fixture_ledger(policy)
    attempt = ledger["attempts"][0]
    attempt["status"] = status
    monkeypatch.setattr(
        campaign,
        "_agent_opportunities",
        lambda _: [(card, "stratum", "study", assignment)],
    )
    tid = attempt["attempt_id"]
    capture = {
        "attempt_id": tid,
        "observation_hashes": {card: {"stratum": {"study": record_digest(row)}}},
    }
    attempt["invocation"]["sha256"] = record_digest(capture)
    campaign._verify_agent_records(
        policy,
        {
            "ledger": ledger,
            "observations": observations,
            "execution_captures": {tid: capture},
        },
    )


@pytest.mark.parametrize(
    ("card", "status", "row", "valid"),
    [
        ("1", "completed", {"status": "failed"}, False),
        ("2", "completed", {"status": "failed"}, False),
        ("3", "failed", {"answerable": {"terminal": "failed"}}, True),
        (
            "3",
            "failed",
            {"status": "failed", "answerable": {"terminal": "complete"}},
            False,
        ),
        (
            "3",
            "timeout",
            {"status": "failed", "answerable": {"terminal": "failed"}},
            False,
        ),
        ("4", "failed", {"receipts": {"m": {"execution": {"status": "failed"}}}}, True),
        (
            "4",
            "failed",
            {
                "status": "failed",
                "receipts": {"m": {"execution": {"status": "completed"}}},
            },
            False,
        ),
        ("4", "timeout", {"status": "failed", "receipts": {}}, False),
    ],
)
def test_terminal_receipt_consistency(monkeypatch, card, status, row, valid):
    observations = {card: {"strata": {"stratum": {"studies": {"study": row}}}}}
    if valid:
        _verify_captured_row(monkeypatch, card, status, observations, row)
    else:
        with pytest.raises(ValueError, match="contradicts terminal disposition"):
            _verify_captured_row(monkeypatch, card, status, observations, row)


@pytest.mark.parametrize(
    "observations",
    [
        [],
        {"1": None},
        {"1": {"strata": None}},
        {"1": {"strata": {"stratum": []}}},
        {"1": {"strata": {"stratum": {"studies": False}}}},
        {"1": {"strata": {"stratum": {"studies": {"study": None}}}}},
        {"1": {"strata": {"stratum": {"studies": {"study": 1}}}}},
    ],
)
def test_malformed_observation_path(monkeypatch, observations):
    with pytest.raises(ValueError, match="malformed agent observation"):
        _verify_captured_row(monkeypatch, "1", "completed", observations)


def test_raw_policy_root_required(records, tmp_path):
    protocol, evidence = records
    root = record_digest(protocol)
    raw = deepcopy(protocol)
    raw["axes_a"][0] += " "
    path = tmp_path / "policy.json"
    path.write_bytes(canonical_json_bytes(raw))
    with pytest.raises(SystemExit, match="externally held root mismatch"):
        main(
            [
                "validate-admission",
                "--workspace",
                str(tmp_path),
                "--policy",
                str(path),
                "--expected-policy-root",
                root,
            ]
        )
    with pytest.raises(ValueError, match="externally held root mismatch"):
        campaign.write_score_package(
            tmp_path / "package",
            protocol=raw,
            ledger=evidence,
            workspace=tmp_path,
            expected_root=root,
            expected_evidence_root=record_digest(evidence),
        )
    assert not (tmp_path / "package").exists()


@pytest.mark.parametrize("command", ["score-campaign", "build-envelope"])
def test_non_object_policy_rejected(tmp_path, command):
    path = tmp_path / "policy.json"
    path.write_text("[]")
    with pytest.raises(SystemExit, match="policy must be a JSON object"):
        main(
            [
                command,
                "--workspace",
                str(tmp_path),
                "--policy",
                str(path),
                "--evidence",
                str(path),
                "--expected-policy-root",
                "0" * 64,
                "--expected-evidence-root",
                "0" * 64,
                "--output",
                str(tmp_path / "pkg"),
            ]
        )
    with pytest.raises(ValueError, match="policy must be a JSON object"):
        campaign.write_score_package(
            tmp_path / "pkg", protocol=[], ledger={}, workspace=tmp_path
        )
