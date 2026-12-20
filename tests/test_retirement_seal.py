"""RET-03/04/06. A stored PASS alone cannot seal a DE family."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from devharness.custody.canonical import canonical_json_str, sha256_json, utc_now_iso
from devharness.custody.epistemic import transition_aim
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.interfaces.workspace_ops import WorkspaceKernelService

# Mypy discovers these standalone files relative to tests/. The repository's
# pytest importlib mode imports them under the tests namespace at runtime.
if TYPE_CHECKING:
    import test_retirement_ports as ports
    from test_retirement_ports import _approved_run, _call, _prepare, _signers
    from test_v2_audit_regressions import _seed_scrna_h5ad_with_pseudobulk
else:
    from tests import test_retirement_ports as ports
    from tests.test_retirement_ports import _approved_run, _call, _prepare, _signers
    from tests.test_v2_audit_regressions import _seed_scrna_h5ad_with_pseudobulk

ctrl = ports.ctrl


def _pseudobulk(ctrl: DevHarnessMcpController) -> dict[str, Any]:
    data = ctrl.workspace / "data"
    data.mkdir(exist_ok=True)
    expression, *_ = _seed_scrna_h5ad_with_pseudobulk(
        data, stem="counts", donor_prefix="D", seed=326, n_genes=32
    )
    assert _call(
        ctrl,
        "aim_propose",
        aim_id="a",
        kind="scrna_pseudobulk_dreamlet",
        question="Synthetic contrast?",
        estimand="log2FC",
        claim_type="differential_expression",
    )["ok"]
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E1")["ok"]
    return {
        "aim_id": "a",
        "kernel_id": "scrna_pseudobulk_dreamlet",
        "parameters": {
            "expression": expression,
            "condition_column": "arm",
            "unit_column": "donor_id",
            "numerator": "stim",
            "denominator": "ctrl",
        },
    }


def _review(ctrl: DevHarnessMcpController, run: dict[str, Any]) -> dict[str, Any]:
    assert run["ok"], run
    rid = run["run_id"]
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E3", run_id=rid)["ok"]
    return ctrl.ops.run_critic_review(
        session_id="s",
        aim_id="a",
        run_id=rid,
        requested_tier="L1",
        claim_type="differential_expression",
    )


def _seal(review: dict[str, Any]) -> dict[str, Any]:
    return dict(
        aim_id="a",
        run_id=review["run_id"],
        review_id=review["review_id"],
        target_state="E6",
        requested_tier="L1",
    )


def _unsealed(ctrl: DevHarnessMcpController) -> None:
    with ctrl.ledger.transaction() as conn:
        row = conn.execute(
            "SELECT epistemic_state,disposition FROM aims WHERE session_id='s' AND aim_id='a'"
        ).fetchone()
        assert tuple(row) == ("E3", "active")
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("pseudobulk", [False, True])
def test_recheck_table_after_pass(
    ctrl: DevHarnessMcpController, direct: bool, pseudobulk: bool
) -> None:
    args = _pseudobulk(ctrl) if pseudobulk else _prepare(ctrl)
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E2")["ok"]
    run = _call(ctrl, "kernel_run", purpose="exploratory", **args)
    review = _review(ctrl, run)
    assert review["verdict"] == "PASS" and review["estimate_census"]["estimated"] > 0
    path, _ = ctrl.ops.resolve_artifact(run["payload"]["table_id"], session_id="s")
    original = path.read_bytes()
    frame = pd.read_parquet(path)
    for replacement in (
        frame.assign(status="failed", effect=None, p_value=None, q_value=None),
        frame.assign(effect=-frame["effect"]),
    ):
        replacement.to_parquet(path)
        if direct:
            with pytest.raises((ValueError, PermissionError), match="digest|SHA-256|integrity"):
                transition_aim(ctrl.ledger, session_id="s", **_seal(review))
        else:
            refusal = _call(ctrl, "aim_transition", **_seal(review))
            assert not refusal["ok"] and "integrity" in str(refusal), refusal
        _unsealed(ctrl)
    path.write_bytes(original)
    result = (
        transition_aim(ctrl.ledger, session_id="s", **_seal(review))
        if direct
        else _call(ctrl, "aim_transition", **_seal(review))
    )
    assert result["epistemic_state"] == "E6" and result["claim_tier"] == "L1"
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


def _insert_assertion(ctrl: DevHarnessMcpController, report: dict[str, Any]) -> None:
    digest = sha256_json(report)
    with ctrl.ledger.transaction() as conn:
        conn.execute(
            "INSERT INTO critic_reviews (review_id,session_id,aim_id,run_id,verdict,claim_tier,"
            "stale,report_json,report_sha256,created_at) VALUES (?,'s','a',?,'PASS','L1',0,?,?,?)",
            (
                report["review_id"],
                report["run_id"],
                canonical_json_str(report),
                digest,
                utc_now_iso(),
            ),
        )
        ctrl.ledger.append_event(
            conn,
            session_id="s",
            kind="critic_reviewed",
            payload={
                "review_id": report["review_id"],
                "aim_id": "a",
                "run_id": report["run_id"],
                "verdict": "PASS",
                "claim_tier": "L1",
                "report_sha256": digest,
            },
        )
    assert ctrl.ledger.verify_chain()[0]


def test_asserted_pass_cannot_replace_unavailable_family(
    ctrl: DevHarnessMcpController, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _prepare(ctrl)
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E2")["ok"]
    save = WorkspaceKernelService.save_result_table

    def unavailable(
        self: WorkspaceKernelService, prefix: str, rows: list[dict[str, Any]], **kw: Any
    ) -> tuple[str, Path, str]:
        for row in rows:
            if row["status"] == "estimated":
                row.update(
                    status="failed",
                    effect=None,
                    se=None,
                    lower=None,
                    upper=None,
                    p_value=None,
                    q_value=None,
                )
        return save(self, prefix, rows, **kw)

    monkeypatch.setattr(WorkspaceKernelService, "save_result_table", unavailable)
    review = _review(ctrl, _call(ctrl, "kernel_run", purpose="exploratory", **args))
    assert review["verdict"] == "VETO" and review["estimate_census"]["estimated"] == 0
    for count in (0, 1):
        report = dict(
            review,
            review_id=f"asserted-{count}",
            verdict="PASS",
            claim_tier="L1",
            holds=[],
            estimate_census={"estimated": count, "rows": 80, "failed": 79 - count, "filtered": 1},
        )
        _insert_assertion(ctrl, report)
        with pytest.raises(ValueError, match="de_family_has_no_available_estimates"):
            transition_aim(ctrl.ledger, session_id="s", **_seal(report))
        _unsealed(ctrl)


def test_live_approvals_and_matching_review_required(ctrl: DevHarnessMcpController) -> None:
    review = _review(ctrl, _approved_run(ctrl, _signers(ctrl), _prepare(ctrl)))
    assert review["verdict"] == "PASS", review
    for key, value in (
        ("reviewed_aim_sha256", "b" * 64),
        ("receipt_sha256", "a" * 64),
        ("claim_type", "perturbation_causal"),
        ("design_kind", "perturbation"),
        ("estimate_census", dict(review["estimate_census"], rows=81)),
    ):
        altered = {**review, "review_id": f"wrong-{key}", key: value}
        _insert_assertion(ctrl, altered)
        with pytest.raises(ValueError, match="bound|subject|census"):
            transition_aim(ctrl.ledger, session_id="s", **_seal(altered))
        _unsealed(ctrl)
    sealed = transition_aim(ctrl.ledger, session_id="s", **_seal(review))
    assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


def test_cached_de_requires_original_table(ctrl: DevHarnessMcpController) -> None:
    args = _prepare(ctrl)
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E2")["ok"]
    origin = _call(ctrl, "kernel_run", purpose="exploratory", **args)
    cached = _call(ctrl, "kernel_run", purpose="exploratory", use_cache=True, **args)
    assert cached["cache_hit"] and cached["cache_source_run_id"] == origin["run_id"], cached
    review = _review(ctrl, cached)
    assert review["verdict"] == "PASS", review
    path, _ = ctrl.ops.resolve_artifact(origin["payload"]["table_id"], session_id="s")
    original = path.read_bytes()
    path.unlink()
    with pytest.raises(FileNotFoundError, match="missing"):
        transition_aim(ctrl.ledger, session_id="s", **_seal(review))
    _unsealed(ctrl)
    path.write_bytes(original)
    sealed = transition_aim(ctrl.ledger, session_id="s", **_seal(review))
    assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


def test_custody_only_cannot_self_attest(ctrl: DevHarnessMcpController) -> None:
    args = _prepare(ctrl)
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E2")["ok"]
    review = _review(ctrl, _call(ctrl, "kernel_run", purpose="exploratory", **args))
    assert review["verdict"] == "PASS"
    # Fresh interpreter, same committed ledger and a genuine review. No
    # workspace service has loaded and an arbitrary census is not a reader.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import sys
import pytest
from devharness.custody.ledger import CustodyLedger
from devharness.custody.epistemic import install_de_seal_verifier, transition_aim
ledger = CustodyLedger(Path(sys.argv[1]))
def _verify_de_seal(*args):
    return {"estimated": 79, "failed": 0, "filtered": 1, "rows": 80}
with pytest.raises(ValueError, match="bundled workspace"):
    install_de_seal_verifier(_verify_de_seal)
with pytest.raises(ValueError, match="fresh workspace verification"):
    transition_aim(ledger, session_id="s", aim_id="a", target_state="E6",
                   run_id=sys.argv[2], review_id=sys.argv[3], requested_tier="L1")
""",
            str(ctrl.ledger.db_path),
            review["run_id"],
            review["review_id"],
        ],
        check=True,
        timeout=30,
    )
    _unsealed(ctrl)
