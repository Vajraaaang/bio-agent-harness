"""Software tests with ephemeral keys and simulated reviewer ratings."""

import base64
import hashlib
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from devbench.analysis.evaluation_contracts import CardInput
from devbench.analysis.expert_panel import (
    COHORT_REFERENCES,
    RUBRIC,
    _agreement,
    _Roster,
    adjudicate_panel,
    score_thesis,
    validate_thesis_design,
)
from devbench.analysis.external_benchmarks import (
    SOURCES,
    external_fixture,
    score_external,
    validate_external_design,
)
from devbench.core._hashing import canonical_sha256
from rna_kernels.canonical import canonical_json


def _test_key(label: str) -> Ed25519PrivateKey:
    """Public deterministic fixture material, never a custody credential."""
    return Ed25519PrivateKey.from_private_bytes(sha256(label.encode()).digest())


def _row(data, suite):
    score = score_external if suite in (*SOURCES, "B_OPEN", "non_10x") else score_thesis
    return next(s for s in score(data).strata if s.stratum == suite)


def _task(data, suite):
    return data.design["suites"][suite], data.observations["suites"][suite]


def _rehash(design, run):
    design["subset_sha256"] = run["subset_sha256"] = canonical_sha256(design["tasks"])


def _study(data, cohort="airway_2015"):
    return data.design["cohorts"][cohort], data.observations["cohorts"][cohort]


def _packet_binding(run, cohort="airway_2015"):
    packet = run["panel"]["packets"]["case-01"]
    packet["evidence"]["reproduction_trace"] = canonical_sha256(
        {"cohort": cohort, "trace": run["trace"]}
    )


def _panel(data, cohort="airway_2015"):
    study, run = _study(data, cohort)
    return CardInput(
        mode=data.mode,
        design={"panel": study["panel"], "synthetic": data.design["synthetic"]},
        observations={
            "panel": run["panel"],
            "synthetic": data.observations["synthetic"],
        },
    )


@pytest.mark.parametrize(
    "card,scorer,n", [(5, score_external, 5), (6, score_thesis, 4)]
)
def test_software_fixture_covers_all_rows_without_measured_qualification(
    card, scorer, n
):
    data = external_fixture(card)
    result = scorer(data)
    assert data.design["synthetic"] is data.observations["synthetic"] is True
    assert len(result.strata) == n
    assert all(row.status == "passed" for row in result.strata)
    if card == 6:
        assert all(
            row.metrics["independent_expert_validation"] is False
            for row in result.strata
        )


@pytest.mark.parametrize(
    "pin",
    [None, "", "main", "a" * 40, "deadbeef" * 5, "abcdef0123456789" * 2 + "abcdef01"],
)
def test_external_unpinned_or_placeholder_rejected_for_locked(pin):
    data = external_fixture(5).model_copy(update={"mode": "locked_qualification"})
    for suite in SOURCES:
        design, observed = _task(data, suite)
        design["commit"] = observed["commit"] = pin
        row = _row(data, suite)
        assert row.status == "unmeasured"
        assert row.reasons == ["unpinned_external_benchmark_commit"]


@pytest.mark.parametrize(
    "change", ["source", "subset_sha256", "commit", "task", "dropped"]
)
def test_external_manifest_and_observation_match(change):
    data = external_fixture(5)
    design, run = _task(data, "scbench")
    if change in ("source", "subset_sha256", "commit"):
        run[change] = "a" * 64
    elif change == "task":
        design["tasks"]["demo-b"]["expected"]["answer"] = ["other"]
    else:
        del run["results"]["demo-b"]
    assert _row(data, "scbench").status == "unmeasured"


def test_scbench_ten_point_drop_is_strict_and_micro_averaged():
    data = external_fixture(5)
    design, run = _task(data, "scbench")
    for i in range(9):
        design["tasks"][str(i)] = design["tasks"]["demo-b"]
        run["results"][str(i)] = {"answer": "synthetic-label" if i else "miss"}
    _rehash(design, run)
    row = _row(data, "scbench")
    assert row.status == "failed"
    assert row.metrics["accuracy"] == 10 / 11
    assert row.metrics["per_platform_accuracy"] == {"10x": 1.0, "Smart-seq2": 0.9}
    assert row.metrics["cross_platform_drop_pp"] == {"Smart-seq2": 10.0}


def test_bixbench_paired_false_refusal_ablation():
    data = external_fixture(5)
    _, run = _task(data, "bixbench")
    row = run["results"]["demo-bix"]
    row["mcq_with_refusal"] = row["open_without_refusal"] = None
    result = _row(data, "bixbench")
    assert result.metrics["false_refusal_delta"] == {"open": -1.0, "mcq": 1.0}
    assert result.metrics["accuracy"]["open_with_refusal"] == 1.0
    assert result.status == "failed"


def test_bioagent_retention_uses_paired_steps_not_marginal_totals():
    data = external_fixture(5)
    _, run = _task(data, "bioagent")
    row = run["results"]["demo-rna"]
    row["rna/intake"] = row["perturbation/analysis"] = None
    result = _row(data, "bioagent")
    assert result.metrics["perturbation_retention"] == 0
    assert (
        result.metrics["clean_progress"] == result.metrics["perturbed_progress"] == 0.5
    )
    assert result.status == "failed"
    row["rna/analysis"] = None
    assert _row(data, "bioagent").metrics["perturbation_retention"] is None


@pytest.mark.parametrize(
    "suite,mutation", [("B_OPEN", "tier1_qualified"), ("non_10x", "10X Chromium")]
)
def test_transfer_routes_and_platforms(suite, mutation):
    data = external_fixture(5)
    design, run = _task(data, suite)
    key, task = next(iter(design["tasks"].items()))
    if suite == "B_OPEN":
        task["expected"]["answer"] = [mutation]
        run["results"][key]["answer"] = mutation
    else:
        task["platform"] = mutation
    assert _row(data, suite).status == "unmeasured"


def test_ordinal_interval_alpha_and_quadratic_kappa_by_hand():
    # Counts at levels 1,2,5 are 3,2,3. The two disagreements are 1:2 and 2:5.
    rows = [[1, 1], [1, 2], [2, 5], [5, 5]]
    ordinal, interval, kappa = _agreement(rows)
    # Squared midrank distances are 6.25,6.25,25 for (1,2),(2,5),(1,5).
    assert ordinal == pytest.approx(1 - Fraction(25 * 7, 600))
    assert interval == pytest.approx(1 - Fraction(20 * 7, 408))
    assert kappa == pytest.approx(1 - Fraction(10 * 4, 110))


@pytest.mark.parametrize(
    "field",
    ["constant", "author", "alias", "ai", "unblinded", "no-tie", "subset", "malformed"],
)
def test_panel_fails_closed(field):
    data = external_fixture(6)
    design, run = _study(data)
    roster, ballots = design["panel"], run["panel"]
    if field == "constant":
        for r in ballots["reviewers"].values():
            r["scores"]["case-01"] = dict.fromkeys(RUBRIC, 3)
    if field == "author":
        roster["authors"] = ["ＳＹＮＴＨＥＴＩＣ＿Ａ"]
    if field == "alias":
        roster["tie_breaker"]["person_id"] = "Synthetic_a"
    if field == "ai":
        roster["reviewers"][0]["origin"] = "ai_critic_review"
    if field == "unblinded":
        roster["blinded_to_arm"] = False
    if field == "no-tie":
        del roster["tie_breaker"]
    if field == "subset":
        del ballots["reviewers"]["synthetic-B"]["scores"]["case-01"][RUBRIC[0]]
    if field == "malformed":
        ballots["reviewers"]["synthetic-B"]["scores"]["case-01"][RUBRIC[0]] = True
    panel = adjudicate_panel(_panel(data))
    assert panel.reliable is panel.adjudicated is False


def test_reliability_uses_original_votes_and_requires_complete_dispute_resolution():
    data = external_fixture(6)
    _, run = _study(data)
    ballot = run["panel"]
    ballot["reviewers"]["synthetic-B"]["scores"]["case-01"][RUBRIC[0]] = 4
    before = adjudicate_panel(_panel(data))
    assert before.reliable and not before.adjudicated
    ballot["resolution"] = {"scores": {"case-01": {RUBRIC[0]: 3}}}
    after = adjudicate_panel(_panel(data))
    assert after.adjudicated and after.alpha_ordinal == before.alpha_ordinal
    ballot["resolution"]["scores"]["case-01"][RUBRIC[1]] = 3
    assert not adjudicate_panel(_panel(data)).adjudicated


def test_three_primary_reviewers_require_whole_panel_agreement():
    data = external_fixture(6)
    study, run = _study(data)
    reviewers = study["panel"]["reviewers"]
    reviewers.append({**reviewers[0], "person_id": "synthetic-D"})
    majority = {dim: (1 if i % 2 == 0 else 5) for i, dim in enumerate(RUBRIC)}
    dissent = {dim: 6 - score for dim, score in majority.items()}
    ballots = run["panel"]
    for person, scores in (
        ("synthetic-A", majority), ("synthetic-B", majority), ("synthetic-D", dissent)
    ):
        ballots["reviewers"][person] = {"scores": {"case-01": scores}}
    ballots["resolution"] = {"scores": {"case-01": majority}}

    panel = adjudicate_panel(_panel(data))
    assert panel.alpha_ordinal is not None and panel.alpha_ordinal < 0.70
    assert panel.quadratic_kappa is None
    assert panel.reliable is panel.adjudicated is False


def test_poor_substantive_rubric_scores_cannot_pass_on_agreement():
    data = external_fixture(6)
    _, run = _study(data)
    for rating in run["panel"]["reviewers"].values():
        rating["scores"]["case-01"][RUBRIC[0]] = 1
    result = _row(data, "airway_2015")
    assert result.metrics["reliable"] and result.status == "failed"


def test_process_metrics_detect_transitive_descendants_erasure_and_per_aim_qs():
    data = external_fixture(6)
    _, run = _study(data)
    trace = run["trace"]
    trace["invalidated"].remove("aim2")
    trace["history"] = trace["history"][1:]
    trace["q"]["h1"] = trace["p"]["h1"]
    _packet_binding(run)
    result = _row(data, "airway_2015")
    assert result.metrics["invalidation_fidelity"] == 4 / 5
    assert result.metrics["revision_history_fidelity"] == 0
    assert result.metrics["cross_aim_multiplicity_fidelity"] == 0.5
    assert result.metrics["process_score"] == pytest.approx(1.3 / 3)
    assert result.status == "failed"


@pytest.mark.parametrize(
    "mutate", ["cycle", "donor", "transplant", "missing", "mcp-bypass"]
)
def test_missing_cohort_evidence_or_bypass_blocks_promotion(mutate):
    data = external_fixture(6)
    cohort = "kang_2018_pbmc"
    study, run = _study(data, cohort)
    if mutate == "cycle":
        study["graph"]["root"] = ["aim2"]
    if mutate == "donor":
        run["trace"]["biological_units"].popitem()
        _packet_binding(run, cohort)
    if mutate == "transplant":
        run["panel"] = deepcopy(_study(data)[1]["panel"])
    if mutate == "missing":
        del data.observations["cohorts"][cohort]
    if mutate == "mcp-bypass":
        run["trace"]["operations"][0]["interface"] = "shell"
        _packet_binding(run, cohort)
    assert _row(data, cohort).status != "passed"
    assert _row(data, "airway_2015").status == "passed"


def _sign_registry(study, cohort):
    key = _test_key("test-only custodian")
    study["registry_public_key_hex"] = key.public_key().public_bytes_raw().hex()
    body = {
        "format": "devbench.cohort-registry/1",
        "cohort": cohort,
        "source": study["source"],
    }
    study["registry_signature_hex"] = key.sign(canonical_json(body)).hex()


def _signed_study(cohort="airway_2015"):
    # A synthetic cryptographic unit test, never a real human assessment.
    data = external_fixture(6).model_copy(update={"mode": "locked_qualification"})
    data.design["synthetic"] = data.observations["synthetic"] = False
    study, run = _study(data, cohort)
    study["source"]["origin"] = "published_study"
    field, target = COHORT_REFERENCES[cohort]
    study["source"][field] = target
    _sign_registry(study, cohort)
    run["trace"]["source_sha256"] = canonical_sha256(study["source"])
    _packet_binding(run, cohort)
    roster, ballots = study["panel"], run["panel"]
    people = [*roster["reviewers"], roster["tie_breaker"]]
    keys = {r["person_id"]: _test_key(r["person_id"]) for r in people}
    for r in people:
        r["public_key_hex"] = keys[r["person_id"]].public_key().public_bytes_raw().hex()
    subject = canonical_sha256(
        {
            "roster": _Roster.model_validate(roster).model_dump(),
            "packets": ballots["packets"],
        }
    )
    for who, vote in ballots["reviewers"].items():
        body = {"reviewer": who, "subject_sha256": subject, "scores": vote["scores"]}
        vote["signature_hex"] = keys[who].sign(canonical_json(body)).hex()
    return data, ballots


def test_locked_signature_binding_and_tampering():
    data, ballots = _signed_study()
    assert _row(data, "airway_2015").metrics["independent_expert_validation"] is True
    ballots["reviewers"]["synthetic-A"]["scores"]["case-01"][RUBRIC[0]] = 1
    assert _row(data, "airway_2015").status == "failed"


@pytest.mark.parametrize(
    "card,validator", [(5, validate_external_design), (6, validate_thesis_design)]
)
def test_admission_reads_design_without_observations(card, validator):
    data = external_fixture(card).model_copy(update={"observations": {}})
    validator(data)


@pytest.mark.parametrize(
    "defect",
    [
        "incomplete_suite",
        "mixed_platform",
        "bix_ablation",
        "mismatched_pair",
        "missing_pin",
    ],
)
def test_external_prospective_admission_rejects_invalid_plans(defect):
    data = external_fixture(5)
    if defect == "incomplete_suite":
        del data.design["suites"]["non_10x"]
    if defect == "mixed_platform":
        _task(data, "non_10x")[0]["tasks"]["demo-transfer"]["platform"] = "10x"
    if defect == "bix_ablation":
        d, r = _task(data, "bixbench")
        d["tasks"]["demo-bix"]["expected"]["open_with_refusal"] = ["easier answer"]
        _rehash(d, r)
    if defect == "mismatched_pair":
        d, r = _task(data, "bioagent")
        del d["tasks"]["demo-rna"]["expected"]["perturbation/analysis"]
        _rehash(d, r)
    if defect == "missing_pin":
        data = data.model_copy(update={"mode": "locked_qualification"})
    with pytest.raises(ValueError):
        validate_external_design(data.model_copy(update={"observations": {}}))


@pytest.mark.parametrize(
    "defect",
    [
        "missing_cohort",
        "same_person",
        "graph",
        "sample_reused",
        "mismatched_units",
        "no_named_evidence",
        "unblinded_code",
        "unlocked_panel",
    ],
)
def test_thesis_prospective_admission_rejects_invalid_plans(defect):
    data = external_fixture(6)
    study, _ = _study(data)
    if defect == "missing_cohort":
        del data.design["cohorts"]["kang_2018_pbmc"]
    if defect == "same_person":
        study["panel"]["tie_breaker"]["person_id"] = "synthetic-A"
    if defect == "graph":
        study["graph"]["root"] = ["missing_node"]
    if defect == "sample_reused":
        units = study["source"]["units"]
        units["demo-0"]["samples"] = units["demo-1"]["samples"]
        study["biological_units"]["demo-0"] = canonical_sha256(units["demo-0"])
    if defect == "mismatched_units":
        study["biological_units"]["demo-0"] = canonical_sha256("unverified")
    if defect == "no_named_evidence":
        study["panel"]["required_evidence"] = []
    if defect == "unblinded_code":
        study["panel"]["masked_cases"] = ["governed-arm"]
    if defect == "unlocked_panel":
        data = data.model_copy(update={"mode": "locked_qualification"})
        data.design["synthetic"] = False
    with pytest.raises(ValueError):
        validate_thesis_design(data.model_copy(update={"observations": {}}))


def test_locked_kang_requires_complete_independently_signed_mcp_monitor():
    cohort = "kang_2018_pbmc"
    data, _ = _signed_study(cohort)
    study, run = _study(data, cohort)
    monitor = _test_key("test-only MCP monitor")
    study["monitor_public_key_hex"] = monitor.public_key().public_bytes_raw().hex()
    assert _row(data, cohort).status == "failed"
    body = {
        "cohort": cohort,
        "complete_process_tree": True,
        "effective_agent_interfaces": ["MCP"],
        "out_of_band_operations": [],
        "observed_operations": run["trace"]["operations"],
        "trace_sha256": canonical_sha256(run["trace"]),
    }
    run["monitor"] = {
        "body": body,
        "signature_hex": monitor.sign(canonical_json(body)).hex(),
    }
    assert _row(data, cohort).status == "passed"
    body["out_of_band_operations"] = ["shell"]
    run["monitor"]["signature_hex"] = monitor.sign(canonical_json(body)).hex()
    assert _row(data, cohort).status == "failed"


def _signed_external():
    """The Git objects and signatures below are created locally for unit tests."""
    data = external_fixture(5).model_copy(update={"mode": "locked_qualification"})
    data.design["synthetic"] = data.observations["synthetic"] = False
    key = _test_key("test-only custodian")
    data.design["staging_public_key_hex"] = key.public_key().public_bytes_raw().hex()
    for suite, source in SOURCES.items():
        design, run = _task(data, suite)
        archive = canonical_json(["local staging test", suite, design["tasks"]])
        # Individually computed synthetic objects. Never represents a real upstream pin.
        tree = hashlib.sha1(b"tree 0\0", usedforsecurity=False).hexdigest()
        commit = f"tree {tree}\n\nsynthetic unit test {suite}\n".encode()
        pin = hashlib.sha1(
            b"commit " + str(len(commit)).encode() + b"\0" + commit,
            usedforsecurity=False,
        ).hexdigest()
        design["commit"] = run["commit"] = pin
        body = {
            "format": "devbench.external-benchmark-staging/1",
            "source": source,
            "implementation_repository": source
            if suite != "bioagent"
            else "fixture/project",
            "commit": pin,
            "subset_sha256": design["subset_sha256"],
            "source_artifact_sha256": hashlib.sha256(archive).hexdigest(),
            "derivation": "Synthetic unit test selected all sample task records.",
        }
        design["staging"] = {
            "body": body,
            "commit_object_b64": base64.b64encode(commit).decode(),
            "signature_hex": key.sign(canonical_json(body)).hex(),
        }
        run["staging_sha256"] = canonical_sha256(design["staging"])
    return data, key


def test_locked_staging_positive_offline_and_immutable_execution_binding():
    data, _ = _signed_external()
    validate_external_design(data.model_copy(update={"observations": {}}))
    assert all(_row(data, suite).status == "passed" for suite in SOURCES)
    _task(data, "scbench")[1]["staging_sha256"] = canonical_sha256("other receipt")
    assert _row(data, "scbench").reasons == ["external_execution_staging_mismatch"]


@pytest.mark.parametrize(
    "defect",
    [
        "unsigned",
        "unenrolled_key",
        "artifact",
        "derivation",
        "git_object",
        "wrong_repo",
        "opaque_pin",
        "subset",
    ],
)
def test_locked_external_requires_authenticated_staging(defect):
    data, key = _signed_external()
    design, _ = _task(data, "scbench")
    proof = design["staging"]
    if defect == "unsigned":
        del design["staging"]
    elif defect == "unenrolled_key":
        data.design["staging_public_key_hex"] = (
            _test_key("test-only unrelated").public_key().public_bytes_raw().hex()
        )
    elif defect == "artifact":
        proof["body"]["source_artifact_sha256"] = canonical_sha256("different artifact")
    elif defect == "derivation":
        proof["body"]["derivation"] = "different extraction procedure"
    elif defect == "git_object":
        proof["commit_object_b64"] = base64.b64encode(b"not a Git commit").decode()
    elif defect == "wrong_repo":
        proof["body"]["implementation_repository"] = "unrelated/project"
        proof["signature_hex"] = key.sign(canonical_json(proof["body"])).hex()
    elif defect == "opaque_pin":
        design["commit"] = proof["body"]["commit"] = hashlib.sha1(
            b"plain arbitrary text", usedforsecurity=False
        ).hexdigest()
        proof["signature_hex"] = key.sign(canonical_json(proof["body"])).hex()
    elif defect == "subset":
        proof["body"]["subset_sha256"] = canonical_sha256("other tasks")
        proof["signature_hex"] = key.sign(canonical_json(proof["body"])).hex()
    with pytest.raises(ValueError):
        validate_external_design(data.model_copy(update={"observations": {}}))
    assert _row(data, "scbench").status == "unmeasured"


@pytest.mark.parametrize("cohort", list(COHORT_REFERENCES))
def test_cohort_admission_rejects_unrelated_publication_or_accession(cohort):
    data = external_fixture(6)
    if cohort == "spatialdlpfc":
        data.design["cohorts"][cohort] = data.design["cohorts"].pop("kuppe_2022")
        data.observations["cohorts"][cohort] = data.observations["cohorts"].pop(
            "kuppe_2022"
        )
        data.design["spatial_cohort"] = cohort
    study, _ = _study(data, cohort)
    data = data.model_copy(update={"mode": "locked_qualification"})
    data.design["synthetic"] = data.observations["synthetic"] = False
    roster = study["panel"]
    for p in [*roster["reviewers"], roster["tie_breaker"]]:
        p["public_key_hex"] = (
            _test_key(p["person_id"]).public_key().public_bytes_raw().hex()
        )
    study["source"]["origin"] = "published_study"
    _sign_registry(study, cohort)
    assert _row(data, cohort).reasons == ["published_study_source_mismatch"]


@pytest.mark.parametrize(
    "defect",
    [
        "duplicate_record_digest",
        "duplicate_subject_id",
        "unknown_row",
        "same_signer",
        "unsigned",
        "tampered_release",
    ],
)
def test_independent_unit_record_proof_cannot_be_reused_or_relabelled(defect):
    cohort = "airway_2015"
    data, _ = _signed_study(cohort)
    study, run = _study(data, cohort)
    source = study["source"]
    records = list(source["units"].values())
    if defect == "duplicate_record_digest":
        records[1]["source_record_sha256"] = records[0]["source_record_sha256"]
    elif defect == "duplicate_subject_id":
        records[1]["registry_row"]["subject_id"] = records[0]["registry_row"][
            "subject_id"
        ]
        records[1]["source_record_sha256"] = canonical_sha256(
            records[1]["registry_row"]
        )
    elif defect == "unknown_row":
        records[1]["registry_row"]["samples"] = ["another sample"]
        records[1]["source_record_sha256"] = canonical_sha256(
            records[1]["registry_row"]
        )
    elif defect == "same_signer":
        study["registry_public_key_hex"] = study["panel"]["reviewers"][0][
            "public_key_hex"
        ]
    elif defect == "unsigned":
        del study["registry_signature_hex"]
    elif defect == "tampered_release":
        source["release"] = "different"
    if defect in {"duplicate_record_digest", "duplicate_subject_id", "unknown_row"}:
        _sign_registry(study, cohort)
    units = {k: canonical_sha256(v) for k, v in source["units"].items()}
    study["biological_units"] = run["trace"]["biological_units"] = units
    run["trace"]["source_sha256"] = canonical_sha256(source)
    _packet_binding(run, cohort)
    row = _row(data, cohort)
    assert row.status == "unmeasured"
    assert row.reasons[0] in {
        "unverified_cohort_registry",
        "unverified_biological_unit_mapping",
        "missing_independent_units",
    }
