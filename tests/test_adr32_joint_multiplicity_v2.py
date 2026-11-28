"""Prospective v2 multiplicity on independent synthetic fixtures."""

import itertools

import pytest

from devbench.core._hashing import canonical_json, canonical_sha256
from devbench.core.joint_bh import (
    JOINT_BH_INPUT,
    JointBHMember,
    JointBHPlan,
    JointBHSpecification,
    adjust_joint_bh,
)
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.thesis_aims import ThesisAimLifecycle
from devbench.platform.thesis_joint_bh import ThesisJointBHRegistry
from tests.test_thesis_aims import _aim, _approve
from tests.test_thesis_bulk_acceptance import _research_actions
from tests.test_thesis_joint_bh import _bind_fit, _freeze, _second_cohort
from tests.test_tier_a_executor import _fixture


def _spec(family, aim, features):
    return JointBHSpecification(
        analysis_family=family,
        operation_id="analysis-" + family,
        source_parameters_sha256=canonical_sha256(aim),
        feature_ids=tuple(features),
    )


def _plan(specs, procedure="BH", dependence="independence", **kwargs):
    return JointBHPlan.model_validate_json(
        canonical_json(
            {
                "format": "devbench.thesis-joint-bh/2",
                "family_id": "joint",
                "fdr": 0.05,
                "procedure": procedure,
                "dependence": dependence,
                "dependence_rationale": "Frozen synthetic regime",
                "members": [
                    JointBHMember.from_specification(
                        aim, spec, step_id="fit-" + aim
                    ).model_dump(mode="json")
                    for aim, spec in specs.items()
                ],
                **kwargs,
            }
        )
    )


@pytest.mark.parametrize(
    ("procedure", "expected"),
    [
        ("BH", (0.04, 0.16 / 3, None, 0.16 / 3)),
        ("BY", (0.04 * 25 / 12, 0.16 / 3 * 25 / 12, None, 0.16 / 3 * 25 / 12)),
        ("holm", (0.04, 0.09, None, 0.09)),
    ],
)
def test_joint_procedures_pool_all_attempted_hypotheses(procedure, expected):
    specs = {"a": _spec("B5", "a", ["x", "y"]), "b": _spec("B10", "b", ["u", "v"])}
    plan = _plan(specs, procedure)
    data = {"a": [("x", 0.01), ("y", 0.04)], "b": [("u", None), ("v", 0.03)]}
    result = adjust_joint_bh(plan, specifications=specs, measurements=data)
    observed = [r.q_value for r in itertools.chain.from_iterable(result.values())]
    assert observed == pytest.approx(expected)
    for rows in result.values():
        assert all(
            row.p_value is None or 0 <= row.p_value <= row.q_value <= 1 for row in rows
        )


def test_all_12_families_and_256_members_preserve_a_single_denominator():
    specs = {
        f"aim{i:03}": _spec(f"B{1 + i % 12}", f"aim{i:03}", ["x"]) for i in range(256)
    }
    plan = _plan(specs, "BY", "arbitrary_or_negative")
    assert len(plan.members) == 256
    data = {aim: [("x", 1e-6 if aim == "aim000" else None)] for aim in specs}
    projected = adjust_joint_bh(plan, specifications=specs, measurements=data)
    assert projected["aim000"][0].q_value == pytest.approx(
        1e-6 * 256 * sum(1 / j for j in range(1, 257))
    )
    with pytest.raises(ValueError):
        _plan({**specs, "extra": _spec("B2", "extra", ["x"])})
    with pytest.raises(ValueError, match="20 attempted"):
        _plan(dict(list(specs.items())[:21]), "holm")
    assert len(_plan(dict(list(specs.items())[:20]), "holm").members) == 20
    with pytest.raises(ValueError, match="requires BY"):
        _plan(specs, "BH", "arbitrary_or_negative")


def _parent(aim):
    def ref(feature):
        return {"aim_id": aim, "feature_id": feature}

    return {
        "parent_id": aim,
        "omnibus": ref("omnibus"),
        "children": [ref("x"), ref("y")],
    }


@pytest.mark.parametrize(
    ("dependence", "screen_q"),
    [
        ("positive_regression_dependence", 0.03),
        ("arbitrary_or_negative", 0.055),
    ],
)
def test_staged_omnibus_and_children_use_all_parents(dependence, screen_q):
    specs = {aim: _spec("B4", aim, ["omnibus", "x", "y"]) for aim in "abc"}
    plan = _plan(
        specs, "stageR_OFDR", dependence, parents=[_parent(aim) for aim in "abc"]
    )
    assert JointBHPlan.model_validate(plan.model_dump(mode="json")) == plan
    data = {
        "a": [("omnibus", 0.01), ("x", 0.001), ("y", 0.02)],
        "b": [("omnibus", 0.9), ("x", 0.0), ("y", 0.0)],
        "c": [("omnibus", None), ("x", 0.0), ("y", None)],
    }
    result = adjust_joint_bh(plan, specifications=specs, measurements=data)
    assert result["a"][0].q_value == pytest.approx(screen_q)
    children = [r.q_value for r in result["a"][1:]]
    assert children == pytest.approx(
        [0.03, 0.06] if screen_q <= plan.fdr else [1.0, 1.0]
    )
    assert [r.q_value for r in result["b"][1:]] == [1.0, 1.0]
    assert [r.q_value for r in result["c"]] == [None, 1.0, None]


def test_hierarchy_inventory_and_native_parameters_cannot_be_substituted():
    specs = {aim: _spec("B4", aim, ["omnibus", "x", "y"]) for aim in "ab"}
    parents = [_parent(aim) for aim in specs]
    plan = _plan(specs, "stageR_OFDR", parents=parents)
    data = {aim: [(f, None) for f in spec.feature_ids] for aim, spec in specs.items()}
    other = {"a": _spec("B4", "changed", ["omnibus", "x", "y"]), "b": specs["b"]}
    with pytest.raises(ValueError, match="frozen ordered"):
        adjust_joint_bh(plan, specifications=other, measurements=data)
    substitution = {"a": data["a"][::-1], "b": data["b"]}
    with pytest.raises(ValueError, match="frozen ordered"):
        adjust_joint_bh(plan, specifications=specs, measurements=substitution)
    parents[0]["omnibus"]["feature_id"] = "y"
    with pytest.raises(ValueError, match="exactly one"):
        _plan(specs, "stageR_OFDR", parents=parents)
    parents[0]["omnibus"]["feature_id"] = "unfrozen"
    invalid = _plan(specs, "stageR_OFDR", parents=parents)
    with pytest.raises(ValueError, match="Hierarchy differs"):
        adjust_joint_bh(invalid, specifications=specs, measurements=data)


@pytest.mark.wal
def test_v2_by_release_rechecks_both_accepted_fits_and_invalidates_as_one(
    workspace_tmp_path,
):
    _exercise_accepted_release(workspace_tmp_path)


def _exercise_accepted_release(workspace_tmp_path, *, on_release=None):
    import pyarrow.parquet as pq
    from scipy.stats import false_discovery_control

    flow, executor, envelope = _fixture(workspace_tmp_path, step_id="fit", insert=False)
    first_step, first, inputs = executor.validate(envelope)
    second_step, second, other_inputs = _second_cohort(
        flow, executor, first_step, first, inputs, peer_signal=False
    )
    aims = ThesisAimLifecycle(
        flow.ledger, flow.lineage_id, authorize_operator=lambda a: a == "researcher"
    )
    specs = {"first": first, "second": second}
    plan = JointBHPlan(
        format="devbench.thesis-joint-bh/2",
        family_id="mixed-dependence",
        procedure="BY",
        fdr=0.05,
        dependence="arbitrary_or_negative",
        dependence_rationale="Shared donor effects.",
        members=tuple(
            JointBHMember.from_pipeline(
                aim, spec, step_id=step.step_id, analysis_family="B1"
            )
            for (aim, spec), step in zip(
                specs.items(), (first_step, second_step), strict=True
            )
        ),
    )
    for aim_id, spec in specs.items():
        aims.propose(
            _aim(
                aim_id,
                kind="confirmatory",
                input_sha256s=[spec.expression_sha256, spec.metadata_sha256],
                evaluation_sha256s=[spec.expression_sha256],
                multiplicity={
                    "family_id": plan.family_id,
                    "aim_ids": plan.aim_ids,
                    "hypotheses_sha256": plan.sha256(),
                    "adjustment": "BY",
                    "fdr": plan.fdr,
                },
            )
        )
    _freeze(ThesisJointBHRegistry(aims), plan)
    for aim_id in plan.aim_ids:
        _approve(aims, aim_id)
    design = _bind_fit(flow, first_step, executor, first)
    _bind_fit(flow, second_step, executor, second, aim_id="second")
    actions = _research_actions(
        flow,
        executor,
        {**inputs, **{"other-" + n: v for n, v in other_inputs.items()}},
        {
            "sha256": design,
            "metrics": {"estimable": True},
            "scientific_validity_established": False,
        },
        step_ids=(first_step.step_id, second_step.step_id),
    )
    first_fit = actions.perform_adaptive(flow, first_step.step_id)
    assert first_fit["outputs"]["result"]["representation"] == JOINT_BH_INPUT
    with pytest.raises(OperationBlocked, match="unpublished"):
        flow.current_use(first_step.step_id, "result", purpose="query")
    second_fit = actions.perform_adaptive(flow, second_step.step_id)
    release = actions.publish_joint_bh(flow, plan.family_id)
    assert release.format == "devbench.thesis-joint-bh-release/2"
    assert release.attempted_hypotheses == 4
    assert release.sources[1].receipt_sha256 == second_fit["receipt_sha256"]
    rows = []
    for aim, step in zip(plan.aim_ids, (first_step, second_step), strict=True):
        output = flow.current_use(step.step_id, "result", purpose="export")
        assert output == release.outputs[aim]
        with executor.open_output(output) as stream:
            rows.extend(
                pq.read_table(stream, columns=["p_value", "q_value"]).to_pylist()
            )
    _check_release_replay(
        workspace_tmp_path, release, specs, (first_fit, second_fit), executor
    )
    expected = false_discovery_control([row["p_value"] for row in rows], method="by")
    assert [row["q_value"] for row in rows] == pytest.approx(expected)
    if on_release is not None:
        on_release(flow, executor, release)
    flow.retire_branch(
        second_step.branch_id,
        reason="scope_change",
        evidence_sha256=second_fit["receipt_sha256"],
    )
    with pytest.raises(OperationBlocked):
        executor.load_output(release.outputs["first"])


@pytest.mark.wal
def test_large_frozen_v2_plan_survives_ledger_and_outbox_round_trip(workspace_tmp_path):
    from devbench.platform.thesis_joint_bh import RetainedJointBHPlan, _read_plan
    from tests.test_thesis_aims import _lifecycle

    specs = {
        f"aim{i:03}": _spec(f"B{1 + i % 12}", str(i), ["feature"]) for i in range(256)
    }
    plan = _plan(specs)
    retained = RetainedJointBHPlan(
        plan=plan,
        actor="researcher",
        rationale="Check full family custody",
        registered_at=1,
        aim_versions=dict.fromkeys(plan.aim_ids, 1),
        aim_definitions_sha256=canonical_sha256(plan.aim_ids[0]),
    )
    state = retained.model_dump(mode="json")
    assert len(canonical_json(state)) > 65536
    flow, _ = _lifecycle(workspace_tmp_path)
    with flow.authority._execution_tx(flow.lineage_id) as db:
        event = {
            "kind": "execution_event",
            "event": "thesis_joint_bh_plan",
            "record_id": "thesis-joint-bh-" + canonical_sha256(plan.family_id),
            "state": state,
            "state_sha256": canonical_sha256(state),
        }
        revision = flow.authority._append_execution_record(db, flow.lineage_id, event)
    with flow._read_connection() as db:
        _, reopened, head = _read_plan(db, flow.lineage_id, plan.family_id)
    assert reopened == retained and head == revision


def test_legacy_canonical_wire_bytes_and_hash():
    old = {
        "format": "devbench.thesis-joint-bh/1",
        "family_id": "two",
        "fdr": 0.05,
        "dependence": "independence",
        "dependence_rationale": "Distinct synthetic inventories",
        "members": [
            {
                "aim_id": aim,
                "parameters_sha256": str(i) * 64,
                "family_sha256": "f" * 64,
                "feature_count": 2,
                "step_id": "fit-" + aim,
            }
            for i, aim in enumerate("ab")
        ],
    }
    expected = canonical_json(old)
    legacy = JointBHPlan.model_validate_json(expected)
    assert canonical_json(legacy.model_dump(mode="json")) == expected
    assert legacy.sha256() == canonical_sha256(old)
    with pytest.raises(ValueError, match="legacy"):
        JointBHPlan.model_validate_json(canonical_json({**old, "procedure": "BH"}))


def _check_release_replay(root, release, specs, fits, executor):
    from devbench.analysis.thesis_joint_replay import replay_mounted_release

    recipes = {}
    files = {}
    for source, fit in zip(release.sources, fits, strict=True):
        aim_id = source.aim_id
        plan_file = root / f"{aim_id}.json"
        plan_file.write_bytes(canonical_json(specs[aim_id].model_dump(mode="json")))
        input_file = root / f"{aim_id}.parquet"
        with executor._outputs.open(source.artifact_sha256) as stream:
            input_file.write_bytes(stream.read())
        files[source.step_id] = input_file
        recipes[source.step_id] = {
            "plan_path": plan_file.name,
            "parameters_sha256": canonical_sha256(
                specs[aim_id].model_dump(mode="json")
            ),
            "receipt_sha256": fit["receipt_sha256"],
            "genes_sha256": source.artifact_sha256,
        }
    dest = root / "reproduced"
    dest.mkdir()
    result = replay_mounted_release(release, root, dest, recipes, files)
    assert result == {aim: artifact.sha256 for aim, artifact in release.outputs.items()}
    recipes[release.sources[0].step_id]["receipt_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="differs from its source receipt"):
        replay_mounted_release(release, root, dest, recipes, files)
