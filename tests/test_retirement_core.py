"""RET-01/02/03/05. Offline software authority checks, no scientific evidence."""

import sqlite3
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from devharness.bio.calibration import (
    MANIFEST_PATH,
    load_calibration_manifest,
    lookup_calibration_status,
)
from devharness.bio.kernels.registry import list_kernels
from devharness.custody.canonical import parse_strict_json
from devharness.custody.epistemic import propose_aim, transition_aim
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime import (
    DaemonStartupConfig,
    ExecutionRequest,
    RuntimeExecutor,
    WorkspaceDaemon,
)

POLICY = "devharness.v2.retirement/1"


def test_signed_history_is_not_current_authority(tmp_path: Path) -> None:
    raw = MANIFEST_PATH.read_bytes()
    assert (
        sha256(raw).hexdigest()
        == "94b97b54ce7ccecffa73a285a195199d2018828e23669b73677923f96c2dfc38"
    )
    old = load_calibration_manifest()
    assert old and [(e.kernel_id, e.design_regime) for e in old.entries] == [
        ("bulk_de", "two_arm_independent_counts"),
        ("scrna_pseudobulk_dreamlet", "two_arm_donor_pseudobulk"),
    ]
    for entry in old.entries:
        assert (
            entry.runtime_digest
            == "1df6181b8f80b083d93160dc4722658e5104f9282bea0724f9540d05a388a627"
        )
        assert entry.calibration_status == "calibrated_L2"
        for ack in (False, True):
            assert lookup_calibration_status(
                kernel_id=entry.kernel_id,
                design_regime=entry.design_regime,
                runtime_digest=entry.runtime_digest,
                manifest=old,
                operator_acknowledged_l1=ack,
            ) == ("operator_acknowledged_L1" if ack else "uncalibrated_L1")
    assert all(k["calibration_status"] == "uncalibrated_L1" for k in list_kernels())
    changed = tmp_path / "altered.json"
    changed.write_bytes(raw.replace(b'"seed":2026', b'"seed":2027'))
    with pytest.raises(ValueError, match="signature"):
        load_calibration_manifest(changed)


class Trial:
    def __init__(self, d: WorkspaceDaemon) -> None:
        self.d = d
        self.calls = 0
        self.keys: dict[str, str] = {}
        self.trust: dict[str, TrustedSigner] = {}
        for role in ("author", "reviewer"):
            priv, pub = generate_ed25519_keypair()
            self.keys[role] = priv
            self.trust[role] = TrustedSigner(
                key_id=role,
                public_key_pem=pub,
                subject_id=role,
                role="author" if role == "author" else "reviewer",
            )
        init_trust_store(d.workspace, list(self.trust.values()))
        self.exe = RuntimeExecutor(
            workspace=d.workspace,
            ledger=d.ledger,
            dag=d.dag,
            policy=d.policy,
            tier1_handlers={"matrix_audit": self.audit},
        )
        self.ops = WorkspaceKernelService(
            workspace=d.workspace,
            ledger=d.ledger,
            dag=d.dag,
            outputs_dir=d.workspace / ".devharness-daemon" / "outputs",
        )
        d.ledger.create_session(session_id="s", title="test", workspace_mode="public_only")
        propose_aim(
            d.ledger,
            session_id="s",
            aim_id="a",
            kind="exploratory",
            question="test",
            estimand="test",
            claim_type="correlative_program",
            definition={},
        )
        self.rev = transition_aim(d.ledger, session_id="s", aim_id="a", target_state="E1")[
            "revision"
        ]
        self.req = ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            aim_id="a",
            kernel_id="matrix_audit",
            execution_lane="tier1_curated",
            operator_acknowledged_l1=True,
        )

    def audit(self) -> dict[str, Any]:
        self.calls += 1
        return {"kernel_id": "matrix_audit", "audit": self.calls}

    def approve(self, plan: dict[str, Any], role: str, revision: int | None = None) -> None:
        args = dict(plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"], session_id="s")
        app = sign_approval(
            build_approval_payload(
                **args, revision=self.rev if revision is None else revision, signer=self.trust[role]
            ),
            self.keys[role],
        )
        self.d.record_signed_approval(**args, approval=app, trusted_signers=self.trust)


@pytest.fixture
def trial(tmp_path: Path) -> Iterator[Trial]:
    ws = tmp_path / "trial"
    init_workspace_policy(ws, "public_only")
    daemon = WorkspaceDaemon(
        workspace=ws,
        mode="mcp_public",
        startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="t" * 32),
    )
    try:
        yield Trial(daemon)
    finally:
        daemon.close()


def test_unacknowledged_cannot_approve_or_invoke(trial: Trial) -> None:
    t = trial
    req = t.req.model_copy(update={"operator_acknowledged_l1": False})
    plan = t.exe.freeze_plan(req)
    assert plan["calibration_status"] == "uncalibrated_L1"
    with pytest.raises(PermissionError, match="operator_acknowledged_l1"):
        t.approve(plan, "author")
    for candidate in (req, t.req):
        with pytest.raises(PermissionError, match="operator_acknowledged_l1"):
            t.exe.execute_tier1(candidate.model_copy(update={"plan_id": plan["plan_id"]}))
    with pytest.raises(ValueError, match="operator_acknowledged_l1"):
        t.exe.freeze_plan(req.model_copy(update={"operator_acknowledged_l1": 1}))
    assert t.calls == 0
    assert t.d.ledger.verify_chain()[0]


@pytest.mark.parametrize("via_result", [False, True])
def test_live_dual_approval_and_seal(trial: Trial, via_result: bool) -> None:
    t = trial
    plan = t.exe.freeze_plan(t.req)
    pid = plan["plan_id"]
    req = t.req.model_copy(update={"plan_id": pid})
    with pytest.raises(ValueError, match="revision"):
        t.approve(plan, "author", t.rev - 1)
    t.approve(plan, "author")
    with pytest.raises(PermissionError, match="dual verified"):
        t.exe.execute_tier1(req)
    t.approve(plan, "reviewer")
    ledger = t.d.ledger
    with pytest.raises(ValueError, match="retired"):
        transition_aim(
            ledger, session_id="s", aim_id="a", target_state="E5", plan_id=pid, requested_tier="L2"
        )
    assert (
        transition_aim(ledger, session_id="s", aim_id="a", target_state="E5", plan_id=pid)[
            "claim_tier"
        ]
        == "L1"
    )
    init_trust_store(t.d.workspace, [t.trust["author"]], overwrite=True)
    with pytest.raises(PermissionError, match="dual verified"):
        t.exe.execute_tier1(req)
    assert t.calls == 0
    init_trust_store(t.d.workspace, list(t.trust.values()), overwrite=True)
    run = t.exe.execute_tier1(req)
    assert run.evidence_tier == "L1" and run.status == "completed"
    assert run.calibration_status == "operator_acknowledged_L1"
    if via_result:
        with pytest.raises((ValueError, PermissionError), match="plan"):
            transition_aim(
                ledger,
                session_id="s",
                aim_id="a",
                target_state="E3",
                run_id=run.run_id,
                plan_id="unrelated",
            )
        result = transition_aim(
            ledger, session_id="s", aim_id="a", target_state="E3", run_id=run.run_id
        )
        assert result["claim_tier"] == "L1"
    review = t.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=run.run_id,
        claim_type="correlative_program",
        requested_tier="L1",
    )
    assert review["verdict"] == "PASS"

    def seal() -> str:
        return str(
            transition_aim(
                ledger,
                session_id="s",
                aim_id="a",
                target_state="E6",
                run_id=run.run_id,
                review_id=review["review_id"],
                requested_tier="L1",
            )["claim_tier"]
        )

    init_trust_store(t.d.workspace, [t.trust["reviewer"]], overwrite=True)
    with pytest.raises(PermissionError, match="dual verified"):
        seal()
    init_trust_store(t.d.workspace, list(t.trust.values()), overwrite=True)
    assert seal() == "L1"
    assert ledger.verify_chain()[0] and t.d.dag.verify_root()[0]
    with ledger.transaction() as conn:
        body, receipt = conn.execute(
            "SELECT plan_json,receipt_json FROM plans JOIN runs USING(plan_id)"
        ).fetchone()
        assert (
            parse_strict_json(body)["retirement_policy"]
            == parse_strict_json(receipt)["retirement_policy"]
            == POLICY
        )


def test_exploration_reuse_and_lowest_writes(trial: Trial) -> None:
    t = trial
    req = t.req.model_copy(
        update={"purpose": "exploratory", "operator_acknowledged_l1": False, "use_cache": True}
    )
    first = t.exe.execute_tier1(req)
    hit = t.exe.execute_tier1(req)
    assert first.status == hit.status == "completed" and hit.cache_source_run_id == first.run_id
    assert t.calls == 1 and hit.evidence_tier == "L1"
    ledger = t.d.ledger
    with pytest.raises(sqlite3.IntegrityError, match="retired"), ledger.transaction() as conn:
        conn.execute("UPDATE aims SET claim_tier='L2'")
    with pytest.raises(ValueError, match="retired"), ledger.transaction() as conn:
        ledger.append_event(
            conn, session_id="s", kind="critic_reviewed", payload={"claim_tier": "L3"}
        )
    assert ledger.verify_chain()[0]
