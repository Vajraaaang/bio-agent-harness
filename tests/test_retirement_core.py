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
from devharness.custody.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    parse_strict_json,
    sha256_json,
)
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
from devharness.runtime.cache import lookup_cached_run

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
        self.rev = propose_aim(
            d.ledger,
            session_id="s",
            aim_id="a",
            kind="exploratory",
            question="test",
            estimand="test",
            claim_type="correlative_program",
            definition={},
        )["revision"]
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
    t.rev = transition_aim(t.d.ledger, session_id="s", aim_id="a", target_state="E1")["revision"]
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


@pytest.mark.parametrize("historical_status", ["calibrated_L2", "operator_acknowledged_L1"])
def test_old_receipt_can_be_read_but_never_reused(trial: Trial, historical_status: str) -> None:
    """Restore a synthetic pre-policy prefix using the original event encoding."""
    t = trial
    ledger = t.d.ledger
    req = t.req.model_copy(update={"plan_id": "old", "purpose": "exploratory"})
    body = req.model_dump(mode="json", exclude={"use_cache", "force_retry_reason"})
    plan_sha = sha256_json(body)
    tier = "L2" if historical_status == "calibrated_L2" else "L1"
    old_key = "1" * 64
    result = t.d.dag.store_bytes(canonical_json_bytes({"historical": True}))
    receipt = dict(
        schema_version="devharness.receipt/2",
        session_id="s",
        branch_id="s:main",
        plan_id="old",
        run_id="prior",
        aim_id="a",
        kernel_id="matrix_audit",
        execution_lane="tier1_curated",
        workspace_mode="public_only",
        calibration_status=historical_status,
        evidence_tier=tier,
        status="completed",
        clinical_release_allowed=False,
        result_sha256=result,
        cache_key_sha256=old_key,
    )
    freeze = dict(
        plan_id="old",
        plan_sha256=plan_sha,
        aim_id="a",
        kernel_id="matrix_audit",
        branch_id="s:main",
        purpose="exploratory",
        calibration_status=historical_status,
    )
    # Restore historical bytes in this disposable directory, without a live grant.
    dag = t.d.dag
    node = dag.head()
    for kind, payload, objects in (
        ("plan_frozen", freeze, []),
        ("run_completed", receipt, [result]),
    ):
        data_bytes = canonical_json_bytes(
            dict(
                schema_version="devharness.dag-node/2",
                kind=kind,
                previous=node,
                parents=[],
                objects=objects,
                payload=payload,
                recorded_at="2026-01-01T00:00:00Z",
            )
        )
        node = sha256(data_bytes).hexdigest()
        path = dag.nodes_dir / f"{node}.json"
        path.write_bytes(data_bytes)
        path.chmod(0o600)
    dag.root_file.write_text(node + "\n", encoding="ascii")
    dag.root_file.chmod(0o600)
    completed = dict(
        run_id="prior",
        plan_id="old",
        plan_sha256=plan_sha,
        branch_id="s:main",
        status="completed",
        evidence_tier=tier,
        calibration_status=historical_status,
        receipt_sha256=sha256_json(receipt),
        dag_node_sha256=node,
    )
    # This isolated fixture predates the successor contract. No active writer constructs it.
    db = sqlite3.connect(ledger.db_path)
    try:
        with db:
            db.execute(
                "INSERT INTO plans VALUES('old','s','a','s:main','exploratory',"
                "'tier1_curated','matrix_audit',?,?,?,0,'then')",
                (historical_status, canonical_json_str(body), plan_sha),
            )
            db.execute(
                "INSERT INTO runs VALUES('prior','s','old',?,'completed','tier1_python',"
                "'[]',?,?,?,0,'then','then')",
                (plan_sha, canonical_json_str(receipt), sha256_json(receipt), tier),
            )
            for kind, data in (("plan_frozen", freeze), ("run_completed", completed)):
                prev = db.execute(
                    "SELECT event_sha256 FROM events ORDER BY seq DESC LIMIT 1"
                ).fetchone()[0]
                event = dict(
                    event_id=kind,
                    kind=kind,
                    session_id="s",
                    prev_sha256=prev,
                    created_at="then",
                    payload_sha256=sha256_json(data),
                )
                db.execute(
                    "INSERT INTO events(event_id,session_id,kind,payload_json,"
                    "payload_sha256,prev_sha256,event_sha256,created_at) "
                    "VALUES(?,'s',?,?,?,?,?,'then')",
                    (
                        kind,
                        kind,
                        canonical_json_str(data),
                        sha256_json(data),
                        prev,
                        sha256_json(event),
                    ),
                )
    finally:
        db.close()
    before = ledger.verify_chain()
    assert before[0] and t.d.dag.verify_root()[0]
    with pytest.raises(PermissionError, match="retired"):
        t.exe.execute_tier1(req)
    with pytest.raises(PermissionError, match="retired"):
        t.approve(freeze, "author")
    assert (
        lookup_cached_run(
            workspace=t.d.workspace,
            ledger=ledger,
            dag=t.d.dag,
            session_id="s",
            branch_id="s:main",
            kernel_id="matrix_audit",
            cache_key_sha256=old_key,
        )
        is None
    )
    with pytest.raises(PermissionError, match="historical parent"):
        t.exe.execute_tier1(req.model_copy(update={"plan_id": None, "parent_run_id": "prior"}))
    assert t.calls == 0 and ledger.verify_chain() == before
    artifact = b"id,metric\na,1\n"
    (t.d.workspace / "old.csv").write_bytes(artifact)
    ledger.register_artifact(
        artifact_id="historical",
        session_id="s",
        relative_path="old.csv",
        sha256=sha256(artifact).hexdigest(),
        fmt="csv",
        measurement_class="derived_result",
        count_1_verified=False,
        tainted_noncount=True,
        privacy_class="public",
        source_lane="tier1_curated",
        metadata={"run_id": "prior", "branch_id": "s:main"},
    )
    with pytest.raises(PermissionError, match="not visible"):
        t.exe.execute_tier1(
            req.model_copy(update={"plan_id": None, "input_artifact_ids": ("historical",)})
        )
    assert t.calls == 0
    assert t.exe.execute_tier1(req.model_copy(update={"plan_id": None})).status == "completed"
    assert ledger.verify_chain()[0] and t.calls == 1


def test_direct_dual_approval_requires_live_scope(trial: Trial) -> None:
    t = trial
    plan = t.exe.freeze_plan(t.req)
    for role in t.trust:
        t.approve(plan, role)
    signed = t.req.model_copy(update={"plan_id": plan["plan_id"]})
    for mutation in ({"operator_acknowledged_l1": False}, {"step_name": "different"}):
        with pytest.raises(PermissionError):
            t.exe.execute_tier1(signed.model_copy(update=mutation))
    assert t.calls == 0
    assert t.exe.execute_tier1(signed).evidence_tier == "L1"
    transition_aim(t.d.ledger, session_id="s", aim_id="a", target_state="E1")
    with pytest.raises(PermissionError, match="revision"):
        t.exe.execute_tier1(signed)
    assert t.calls == 1 and t.d.ledger.verify_chain()[0]


def test_refuse_wrong_plan_before_execution_and_commit(trial: Trial) -> None:
    t = trial
    t.rev = transition_aim(t.d.ledger, session_id="s", aim_id="a", target_state="E1")["revision"]
    active, other = (t.exe.freeze_plan(t.req) for _ in range(2))
    for plan in (active, other):
        for role in t.trust:
            t.approve(plan, role)
    transition_aim(
        t.d.ledger, session_id="s", aim_id="a", target_state="E5", plan_id=active["plan_id"]
    )
    before = t.d.ledger.verify_chain()
    with pytest.raises(PermissionError, match="current E5"):
        t.exe.execute_tier1(t.req.model_copy(update={"plan_id": other["plan_id"]}))
    assert t.calls == 0 and t.d.ledger.verify_chain() == before
    run = t.exe.execute_tier1(t.req.model_copy(update={"plan_id": active["plan_id"]}))
    assert run.evidence_tier == "L1" and t.calls == 1
    init_trust_store(t.d.workspace, [t.trust["author"]], overwrite=True)
    with pytest.raises(PermissionError, match="approved aim|dual verified"):
        t.ops.run_critic_review(
            session_id="s",
            aim_id="a",
            run_id=run.run_id,
            claim_type="correlative_program",
            requested_tier="L1",
        )
    with t.d.ledger.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM critic_reviews").fetchone()[0] == 0
    assert t.d.ledger.verify_chain()[0]


def test_explicit_tier_two_confirmation_refused_before_oci(trial: Trial) -> None:
    t = trial
    denied = t.req.model_copy(update={"execution_lane": "tier2_exploratory", "inline_code": "pass"})
    before = t.d.ledger.verify_chain()
    with pytest.raises(PermissionError, match="confirmatory"):
        t.exe.execute_tier2_oci(denied)
    assert t.d.ledger.verify_chain() == before


@pytest.mark.parametrize(
    "assertion",
    [
        {"claim_tier": "L3"},
        {"calibration_status": "calibrated_L2"},
        {"evidence_level": "L2"},
        {"clinical_release_allowed": True},
        {"highest_evidence_tier": "L3"},
        {"tier": "L2", "current": True},
    ],
)
def test_nested_authority_is_never_current(trial: Trial, assertion: dict[str, object]) -> None:
    req = trial.req.model_copy(
        update={"purpose": "exploratory", "operator_acknowledged_l1": False, "use_cache": True}
    )
    nested = {"assessment": [{"details": (assertion,)}]}
    trial.exe._tier1_handlers["matrix_audit"] = lambda: nested
    with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
        trial.exe.execute_tier1(req)
    # A refused packet must not be cached. Ordinary text and a requested tier
    # are not grants. A valid result can still be committed and reused.
    trial.exe._tier1_handlers["matrix_audit"] = lambda: {
        "assessment": [{"details": {"claim_tier": "L1", "requested_tier": "L3", "notes": "L2"}}]
    }
    first = trial.exe.execute_tier1(req)
    hit = trial.exe.execute_tier1(req)
    assert first.status == hit.status == "completed"
    assert not first.cache_hit and hit.cache_source_run_id == first.run_id
    assert trial.d.ledger.verify_chain()[0] and trial.d.dag.verify_root()[0]
