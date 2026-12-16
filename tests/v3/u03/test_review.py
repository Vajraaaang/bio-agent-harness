"""Composed failures reported during the U03 engineering review."""

from typing import Any

import numpy as np
import pytest
from evals import graders
from evals.bounds import EvalBounds

from devharness.bio.forking_paths import audit_run_forking_paths
from devharness.interfaces.workspace_ops import WorkspaceKernelService as Service

from .test_exposure import snapshot
from .test_workspace import fitted


def test_fabricated_nulls(monkeypatch: pytest.MonkeyPatch) -> None:
    def candidate(_x: Any, genes: list[str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "clinical_release_allowed": False,
            "rows": [
                dict(
                    feature_id=g,
                    status="estimated",
                    effect=1.0 if i < 15 else 0.0,
                    p_value=0.001 if i < 15 else 1.0,
                    q_value=0.008 if i < 15 else 1.0,
                )
                for i, g in enumerate(genes)
            ],
        }

    monkeypatch.setattr(graders, "run_bulk_de", candidate)
    assert not graders.grade_calibrated_bulk_cohort(EvalBounds()).passed


def test_small_spread_rank() -> None:
    assert Service._requires_similarity_review(
        fitted(np.linspace(0.25, 1.6, 50).tolist()), fitted([0.75 + 1e-14 * i for i in range(50)])
    )


def test_peer_conflicts() -> None:
    data = snapshot(1, 2)
    a, b = data.plans
    for plans in (
        (a, b, a.model_copy(update={"frozen_event_seq": 8})),
        (a.model_copy(update={"frozen_event_seq": 8}), b, a),
        (a, b.model_copy(update={"frozen_event_seq": 1})),
    ):
        with pytest.raises(ValueError):
            audit_run_forking_paths(data.model_copy(update={"plans": plans}), target_run_id="b")
    bad = data.model_copy(
        update={
            "branches": (data.branches[0].model_copy(update={"created_seq": 4}), data.branches[1])
        }
    )
    assert audit_run_forking_paths(bad, target_run_id="b").requires_l1_cap


def test_event_bindings() -> None:
    import json

    def event(seq: int, kind: str, **kw: Any) -> dict[str, Any]:
        payload = {"plan_id": "p", "plan_sha256": "a" * 64, "run_id": "r", **kw}
        return dict(seq=seq, kind=kind, payload_json=json.dumps(payload))

    freeze = event(1, "plan_frozen")
    start = event(2, "run_started")
    end = event(3, "run_completed")
    assert not Service._collect_event_maps([freeze, start])[3]
    assert Service._collect_event_maps([freeze, start, end])[3] == {"r": 3}
    for bad in (
        [freeze, end, event(4, "run_completed")],
        [freeze, event(3, "run_completed", plan_sha256="b" * 64)],
        [freeze, event(1, "plan_frozen", plan_id="other")],
        [freeze, event(3, "run_completed", run_id=None)],
        [event(1, "plan_frozen", plan_id=None)],
    ):
        with pytest.raises(ValueError):
            Service._collect_event_maps(bad)


def test_verified_prefilter_and_full_null() -> None:
    from scipy.stats import t

    from devharness.bio.critic import corroborate_external_cohort, null_family_supported

    critical = float(t.ppf(0.975, 6))
    rows = [
        dict(
            r,
            effect=0.0,
            se=0.1,
            lower=-critical * 0.1,
            upper=critical * 0.1,
            p_value=1.0,
            q_value=1.0,
        )
        for r in fitted([0.0] * 60)
    ]
    zero = dict(feature_id="zero", effect=None, status="filtered", p_value=None, q_value=None)
    assert null_family_supported(rows, fdr=0.05, df_resid=6)
    for bad in (
        dict(rows[0], se=0.23, lower=-critical * 0.23, upper=critical * 0.23),
        dict(rows[0], lower=None),
        dict(rows[0], upper=0.196),
    ):
        assert not null_family_supported([bad], fdr=0.05, df_resid=6)
    assert not null_family_supported(
        rows + [dict(rows[0], feature_id="x", q_value=0.01, p_value=0.001)], fdr=0.05, df_resid=6
    )
    assert not null_family_supported([dict(rows[0], se=0.4)], fdr=0.05, df_resid=6)
    for excluded in (frozenset(), frozenset({"zero"})):
        out = corroborate_external_cohort(
            primary_rows=rows + [zero],
            external_rows=rows,
            claim_type="null_finding",
            primary_prefiltered=excluded,
        )
        assert out["corroborated"] == bool(excluded)


def test_contrast_and_fdr() -> None:
    rows = [
        dict(r, q_value=0.006 if i < 10 else 0.8, p_value=0.001 if i < 10 else 0.8)
        for i, r in enumerate(fitted([1.0] * 60))
    ]
    for fdr, hits in ((0.005, 0), (0.05, 10)):
        spec = dict(fdr=fdr, adjustment_verified=True, comparison_sha256="q")

        def compare(other: dict[str, Any], spec: dict[str, Any] = spec) -> dict[str, Any]:
            return Service._corroborate_reviewed(
                rows, rows, "differential_expression", dict(primary=spec, external=other)
            )

        result = compare(spec)
        assert result["primary_hit_count"] == hits and result["corroborated"] == bool(hits)
        for bad in (
            dict(spec, fdr=0.01),
            dict(spec, comparison_sha256="other"),
            dict(spec, fdr=None),
        ):
            assert not compare(bad)["corroborated"]


def test_synthetic_wald_evidence() -> None:
    from scipy.stats import t

    critical = float(t.ppf(0.975, 7))
    row = dict(
        fitted([0.0])[0],
        se=0.1,
        lower=-0.1 * critical,
        upper=0.1 * critical,
        p_value=1.0,
        q_value=1.0,
    )
    graders._verify_fixture_fits([row], frozenset(), 7)
    graders._verify_fixture_fits([dict(row, se=None, lower=None, upper=None)], frozenset({"0"}), 7)
    for bad in (dict(row, p_value=0.001), dict(row, se=None), dict(row, lower=0)):
        with pytest.raises(ValueError):
            graders._verify_fixture_fits([bad], frozenset(), 7)
