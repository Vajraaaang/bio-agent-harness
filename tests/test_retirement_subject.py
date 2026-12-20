"""RET-03/06. An L1 critic review must concern the original proposed aim."""

import json
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from devharness.custody.canonical import sha256_json
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.interfaces.mcp_server import DevHarnessMcpController

DE = "differential_expression"
CAUSAL = "perturbation_causal"
MISMATCH = "critic_claim_or_design_disagrees_with_original_aim"
UNVERIFIED = "critic_requires_verified_perturbation_assignment"
QUESTION = "How does expression differ between synthetic arms B and A?"


@pytest.fixture
def ctrl(tmp_path: Path) -> Iterator[DevHarnessMcpController]:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "public_only")
    samples = [f"S{i}" for i in range(10)]
    counts = np.random.default_rng(843).negative_binomial(12, 0.1, (60, 10))
    matrix = pd.DataFrame(counts, columns=samples)
    matrix.insert(0, "gene_id", [f"G{i}" for i in range(len(counts))])
    matrix.to_csv(ws / "counts.csv", index=False)
    # Distinct synthetic donors, no intervention assignment record.
    pd.DataFrame(
        {"sample_id": samples, "donor_id": [f"D{i}" for i in range(10)], "arm": list("AAAAABBBBB")}
    ).to_csv(ws / "units.csv", index=False)
    controller = DevHarnessMcpController(ws)
    try:
        controller.ledger.create_session(session_id="s", title="Test", workspace_mode="public_only")
        yield controller
    finally:
        controller.close()


def _call(ctrl: DevHarnessMcpController, name: str, **args: Any) -> dict[str, Any]:
    block = ctrl.call_tool(name, {"session_id": "s", **args})[0]
    assert block.type == "text"
    return dict(json.loads(block.text))


def _approve(ctrl: DevHarnessMcpController, args: dict[str, Any]) -> str:
    pairs = []
    for role in ("author", "reviewer"):
        private, public = generate_ed25519_keypair()
        signer = TrustedSigner(
            key_id=role,
            subject_id=role,
            role="author" if role == "author" else "reviewer",
            public_key_pem=public,
        )
        pairs.append((signer, private))
    init_trust_store(ctrl.workspace, [s for s, _ in pairs])
    plan = _call(ctrl, "plan_freeze", **args)
    assert plan["ok"] and plan["calibration_status"] == "operator_acknowledged_L1", plan
    approvals = [
        sign_approval(
            build_approval_payload(
                plan_id=plan["plan_id"],
                plan_sha256=plan["plan_sha256"],
                session_id="s",
                revision=plan["session_revision"],
                signer=signer,
            ),
            private,
        ).model_dump(mode="json")
        for signer, private in pairs
    ]
    e5 = _call(
        ctrl,
        "aim_transition",
        aim_id="a",
        target_state="E5",
        plan_id=plan["plan_id"],
        approvals=approvals,
    )
    assert e5["ok"] and e5["claim_tier"] == "L1", e5
    return str(plan["plan_id"])


@pytest.mark.parametrize("ack", [False, True], ids=["exploratory", "acknowledged"])
@pytest.mark.parametrize(
    "original,declared,requested,design,expected",
    [
        (DE, None, DE, "observational", set()),
        (DE, "observational", DE, "perturbation", {MISMATCH}),
        (CAUSAL, None, DE, "observational", {MISMATCH}),
        (
            CAUSAL,
            None,
            CAUSAL,
            "observational",
            {UNVERIFIED, "causal_claim_requires_perturbation_design"},
        ),
        (CAUSAL, None, CAUSAL, "perturbation", {MISMATCH, UNVERIFIED}),
        (CAUSAL, "perturbation", CAUSAL, "perturbation", {UNVERIFIED}),
    ],
)
def test_review_subject_through_seal(
    ctrl: DevHarnessMcpController,
    ack: bool,
    original: str,
    declared: str | None,
    requested: str,
    design: str,
    expected: set[str],
) -> None:
    definition = {"design_kind": declared} if declared else {}
    aim = _call(
        ctrl,
        "aim_propose",
        aim_id="a",
        kind="bulk_de",
        question=QUESTION,
        estimand="log2FC",
        claim_type=original,
        definition=definition,
    )
    assert aim["ok"], aim
    for state in ("E1", "E2"):
        assert _call(ctrl, "aim_transition", aim_id="a", target_state=state)["ok"]
    args: dict[str, Any] = {
        "aim_id": "a",
        "kernel_id": "bulk_de",
        "purpose": "confirmatory" if ack else "exploratory",
        "parameters": {
            "expression": "counts.csv",
            "metadata": "units.csv",
            "formula": "~ arm",
            "target_term": "arm",
            "unit_column": "donor_id",
        },
    }
    if ack:
        args["operator_acknowledged_l1"] = True
        args["plan_id"] = _approve(ctrl, args)
    run = _call(ctrl, "kernel_run", **args)
    assert run["ok"] and run["status"] == "completed" and run["evidence_tier"] == "L1", run
    assert run["calibration_status"] == ("operator_acknowledged_L1" if ack else "uncalibrated_L1")
    subject = {"aim_id": "a", "run_id": run["run_id"]}
    result = _call(ctrl, "aim_transition", target_state="E3", **subject)
    assert result["ok"] and result["epistemic_state"] == "E3", result
    review = _call(
        ctrl,
        "critic_review",
        **subject,
        claim_type=requested,
        design_kind=design,
        requested_tier="L1",
    )
    assert review["ok"] and review["estimate_census"]["estimated"] > 0, review
    seal = _call(
        ctrl,
        "aim_transition",
        **subject,
        target_state="E6",
        review_id=review["review_id"],
        requested_tier="L1",
    )
    if expected:
        assert not seal["ok"] and "PASS" in str(seal), seal
        assert review["verdict"] == "VETO" and review["claim_tier"] == "none"
    else:
        assert seal["ok"] and seal["epistemic_state"] == "E6" and seal["claim_tier"] == "L1", seal
        assert review["verdict"] == "PASS" and review["claim_tier"] == "L1"
    assert set(review["holds"]) == expected
    assert review["clinical_release_allowed"] is False
    assert review["aim_id"] == "a" and review["claim_type"] == requested
    assert review["design_kind"] == design
    assert review["reviewed_aim_sha256"] == sha256_json(
        {
            "aim_id": "a",
            "branch_id": "s:main",
            "kind": "bulk_de",
            "estimand": "log2FC",
            "claim_type": original,
            "question_sha256": sha256(QUESTION.encode()).hexdigest(),
            "definition_sha256": sha256_json(definition),
            "design_kind": declared or "observational",
        }
    )
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


@pytest.mark.parametrize(
    "question,definition",
    [
        ("A different question", {}),
        (QUESTION, {"design_kind": "perturbation"}),
    ],
)
def test_review_aim_rejects_drift_from_proposal(
    ctrl: DevHarnessMcpController, question: str, definition: dict[str, str]
) -> None:
    """A changed materialized row cannot replace the chained proposal."""
    aim = _call(
        ctrl,
        "aim_propose",
        aim_id="a",
        kind="bulk_de",
        question=QUESTION,
        estimand="log2FC",
        claim_type=DE,
    )
    assert aim["ok"], aim
    original = ctrl.ops._review_aim("s", "a")
    assert original["question_sha256"] == sha256(QUESTION.encode()).hexdigest()
    assert original["design_kind"] == "observational"
    with ctrl.ledger.transaction() as conn:
        conn.execute(
            "UPDATE aims SET question=?, definition_json=? WHERE session_id='s' AND aim_id='a'",
            (question, json.dumps(definition, separators=(",", ":"))),
        )
    assert ctrl.ops._review_aim("s", "a") == {}
