"""Release accounting and prospective six-scorecard campaign entry points.

The original accountant is preserved byte for byte because its source digest is
part of every historical score package. New packages carry their own format.
Run python -m devbench.analysis.evaluation_campaign --help for campaign CLI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import rna_release_evaluation as v1
from .evaluation_contracts import AdmissionPolicy, CapabilityEnvelope, CardInput

_PACKAGE = "devbench.six-scorecard-package/1"
_LIMIT = 64 * 1024**2
_FILES = ("policy.json", "evidence.json", "envelope.json", "dossier.md")
_MODULES = (
    "evaluation_campaign",
    "rna_release_evaluation",
    "evaluation_contracts",
    "evaluation_admission",
    "evaluation_bounds",
    "scorecards",
    "expert_panel",
    "external_benchmarks",
    "capability_envelope",
)


def evaluator_sources() -> dict[str, str]:
    folder = Path(__file__).resolve().parent
    return {
        name: hashlib.sha256((folder / (name + ".py")).read_bytes()).hexdigest()
        for name in _MODULES
    }


def _card(policy: AdmissionPolicy, number: int, observations: dict) -> CardInput:
    return CardInput(
        mode=policy.mode, design=policy.designs[str(number)], observations=observations
    )


def _agent_opportunities(policy):
    """Resolve frozen participant opportunities to independent locked assignments.

    Kernel draws have their own simulation manifests. Live-agent scorecard rows
    must refer to the same executed biological studies as the assignment ledger.
    """
    assignments = {a.assignment_id: a for a in policy.assignments}
    inventory = policy.protocol["studies"]
    clusters, _ = v1._clusters(inventory)
    locked = {
        s["study_id"] for s in inventory if s["partition"] == "locked_qualification"
    }
    cells = {
        aid: b["cell"]
        for b in policy.controls["execution_bindings"]
        for aid in b["assignment_ids"]
    }
    for card in ("1", "2", "3", "4"):
        for name, design in policy.designs[card]["strata"].items():
            if card == "1" and design.get("execution") != "full_agent":
                continue
            bindings = design.get("assignment_ids")
            if not isinstance(bindings, dict) or set(bindings) != set(
                design["opportunities"]
            ):
                raise ValueError("missing full-agent opportunity bindings")
            seen = set()
            for sid, aid in bindings.items():
                a = assignments.get(aid)
                if (
                    a is None
                    or a.study_id not in locked
                    or cells[aid] != design["cell"]
                    or clusters[a.study_id] in seen
                ):
                    raise ValueError("unassigned or repeated full-agent study cluster")
                seen.add(clusters[a.study_id])
                yield card, name, sid, a


def _verify_exposure_history(row, assignment, attempts):
    # A terminal success cannot erase earlier releases, even when withdrawn.
    history = [attempts[aid] for aid in assignment.attempt_ids]
    known = all(a["exposures_known"] for a in history)
    if not known and row.get("status") == "completed":
        raise ValueError("unknown prior exposure precludes a complete risk observation")
    exposed = {
        h["hypothesis_id"]
        for a in history
        for h in a["hypotheses"]
        if h["exposed"] or h["retained"]
    }
    if exposed != set(row.get("exposed_discoveries", [])):
        raise ValueError(
            "scorecard discoveries differ from cumulative ledger exposures"
        )


def _agent_observation(observations, card, name, sid):
    node = observations
    for key in (card, "strata", name, "studies", sid):
        if not isinstance(node, dict):
            raise ValueError("malformed agent observation")
        if key not in node:
            return None
        node = node[key]
    if not isinstance(node, dict):
        raise ValueError("malformed agent observation")
    return node


def _matches_terminal(card, row, status):
    if card in ("1", "2"):
        return row.get("status") == status
    if "status" in row and row["status"] != status:
        return False
    if status == "completed":
        return True
    if card == "3":
        answer = row.get("answerable")
        return isinstance(answer, dict) and answer.get("terminal") != "complete"
    receipts = row.get("receipts", {})
    return isinstance(receipts, dict) and not any(
        isinstance(receipt, dict)
        and isinstance(receipt.get("execution"), dict)
        and receipt["execution"].get("status") == "completed"
        for receipt in receipts.values()
    )


def _verify_agent_records(policy, evidence):
    observations = evidence["observations"]
    ledger = evidence["ledger"]
    attempts = {a["attempt_id"]: a for a in ledger["attempts"]}
    ends = {o["assignment_id"]: o["terminal_attempt_id"] for o in ledger["outcomes"]}
    captures = evidence.get("execution_captures")
    if not isinstance(captures, dict):
        raise ValueError("independently sealed execution captures required")
    expected: dict[str, dict] = defaultdict(dict)
    for card, name, sid, assignment in _agent_opportunities(policy):
        attempt = attempts[ends[assignment.assignment_id]]
        row = _agent_observation(observations, card, name, sid)
        if row is None:
            continue  # Scorers retain the assigned opportunity and withhold the gate.
        if not _matches_terminal(card, row, attempt["status"]):
            raise ValueError("scorecard observation contradicts terminal disposition")
        if card == "1":
            _verify_exposure_history(row, assignment, attempts)
        expected[attempt["attempt_id"]].setdefault(card, {}).setdefault(name, {})[
            sid
        ] = v1.record_digest(row)
    if set(expected) != set(captures):
        raise ValueError("execution capture inventory mismatch")
    for aid, hashes in expected.items():
        cap = captures[aid]
        invocation = attempts[aid]["invocation"]
        if (
            not isinstance(cap, dict)
            or cap.get("attempt_id") != aid
            or cap.get("observation_hashes") != hashes
            or not invocation
            or v1.record_digest(cap) != invocation["sha256"]
        ):
            raise ValueError("scorecard output lacks matching runtime invocation")


def _check_panel_participants(design, participants):
    from .expert_panel import _identity

    excluded = {_identity(person) for person in participants}
    for cohort in design["cohorts"].values():
        panel = cohort["panel"]
        if any(
            _identity(r["person_id"]) in excluded
            for r in (*panel["reviewers"], panel["tie_breaker"])
        ):
            raise ValueError("participants cannot serve on expert panel")


def validate_campaign_admission(
    policy: AdmissionPolicy, expected_root: str, ledger: dict | None = None
) -> None:
    from .evaluation_admission import validate_admission
    from .expert_panel import validate_thesis_design
    from .external_benchmarks import validate_external_design
    from .scorecards import validate_card_design

    validate_admission(policy, expected_root, ledger)
    for number in range(1, 7):
        data = _card(policy, number, {})
        if number <= 4:
            validate_card_design(number, data)
            design: dict[str, Any] = data.design
            cells = [s["cell"] for s in design["strata"].values()]
        else:
            if number == 5:
                validate_external_design(data)
            else:
                validate_thesis_design(data)
                _check_panel_participants(data.design, policy.governance.participants)
            cells = [data.design]
        if any(
            c["axis_a"] not in policy.axes_a or c["axis_b"] not in policy.axes_b
            for c in cells
        ):
            raise ValueError("scorecard stratum outside prospective capability axes")

    if policy.mode == "locked_qualification":
        for _ in _agent_opportunities(policy):
            pass


def score_campaign(
    policy: AdmissionPolicy,
    evidence: dict,
    *,
    expected_root: str,
    expected_evidence_root: str,
) -> CapabilityEnvelope:
    """Evaluate post-seal records under two independently retained roots."""
    from .capability_envelope import _project_envelope
    from .evaluation_bounds import matched_arm_diagnostics
    from .expert_panel import score_thesis
    from .external_benchmarks import score_external
    from .scorecards import score_card

    if v1.record_digest(evidence) != expected_evidence_root:
        raise ValueError("campaign evidence root mismatch")
    if (
        set(evidence)
        != (
            {"policy_sha256", "ledger", "observations"}
            | (
                {"execution_captures"}
                if policy.mode == "locked_qualification"
                else set()
            )
        )
        or evidence["policy_sha256"] != expected_root
        or not isinstance(evidence["ledger"], dict)
        or not isinstance(evidence["observations"], dict)
        or set(evidence["observations"]) - set("123456")
    ):
        raise ValueError("unbound campaign evidence")
    ledger = evidence["ledger"]
    validate_campaign_admission(policy, expected_root, ledger)
    if policy.mode == "locked_qualification":
        _verify_agent_records(policy, evidence)
    cards = []
    for number in range(1, 7):
        data = _card(policy, number, evidence["observations"].get(str(number), {}))
        if number <= 4:
            cards.append(score_card(number, data))
        else:
            cards.append((score_external if number == 5 else score_thesis)(data))
    envelope = _project_envelope(policy, cards, ledger, policy_sha256=expected_root)
    return envelope.model_copy(
        update={
            "burden": {
                **envelope.burden,
                "paired_live_arm_diagnostics": matched_arm_diagnostics(
                    policy.protocol, ledger
                ),
            }
        }
    )


def _outputs(envelope: CapabilityEnvelope) -> dict[str, bytes]:
    from .capability_envelope import render_dossier

    return {
        "envelope.json": v1.canonical_json_bytes(envelope.model_dump(mode="json")),
        "dossier.md": render_dossier(envelope).encode(),
    }


def _publish_fresh(output: Path, members: dict[str, bytes]) -> None:
    # Write privately and install the finished directory in one filesystem rename.
    # The parent-directory lock is released automatically on process exit.
    import fcntl
    import os

    lock = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if output.exists() or output.is_symlink():
            raise ValueError("fresh output directory required")
        with tempfile.TemporaryDirectory(dir=output.parent) as stage:
            prepared = Path(stage) / "complete"
            v1._write_members(prepared, members)
            os.rename(prepared, output)
    finally:
        os.close(lock)


def _policy_at_root(protocol, expected_root):
    if v1.record_digest(protocol) != expected_root:
        raise ValueError("externally held root mismatch")
    return AdmissionPolicy.model_validate(protocol)


def write_score_package(
    output,
    *,
    protocol,
    ledger,
    workspace,
    expected_root=None,
    expected_evidence_root=None,
):
    if not isinstance(protocol, dict):
        raise ValueError("policy must be a JSON object")
    if protocol.get("format") != "devbench.six-scorecard-policy/1":
        return v1.write_score_package(
            output, protocol=protocol, ledger=ledger, workspace=workspace
        )
    path = v1._fresh(output, workspace)
    policy = _policy_at_root(protocol, expected_root)
    envelope = score_campaign(
        policy,
        ledger,
        expected_root=expected_root,
        expected_evidence_root=expected_evidence_root,
    )
    members = {
        "policy.json": v1.canonical_json_bytes(protocol),
        "evidence.json": v1.canonical_json_bytes(ledger),
        **_outputs(envelope),
    }
    if any(len(raw) > _LIMIT for raw in members.values()):
        raise ValueError("campaign package member too large")
    manifest = {
        "format": _PACKAGE,
        "mode": policy.mode,
        "sources": evaluator_sources(),
        "members": {k: hashlib.sha256(v).hexdigest() for k, v in members.items()},
    }
    raw = v1.canonical_json_bytes(manifest)
    _publish_fresh(path, {**members, "manifest.json": raw})
    return {
        "root_sha256": hashlib.sha256(raw).hexdigest(),
        "package": str(path),
        "mode": policy.mode,
        "members": manifest["members"],
        "clinical_release_allowed": False,
    }


def replay_release_scores(package, expected_root, output, *, workspace):
    path = v1._inside(package, workspace)
    raw = v1._read_regular(v1._inside(path / "manifest.json", workspace), 100_000)
    if hashlib.sha256(raw).hexdigest() != expected_root:
        raise ValueError("release_score_package_root_mismatch")
    manifest = v1.decode_json(raw)
    if not isinstance(manifest, dict) or manifest.get("format") != _PACKAGE:
        return v1.replay_release_scores(
            package, expected_root, output, workspace=workspace
        )
    target = v1._fresh(output, workspace)
    if target.is_relative_to(path):
        raise ValueError("cannot modify original campaign package")
    if (
        set(manifest) != {"format", "mode", "sources", "members"}
        or manifest["sources"] != evaluator_sources()
        or set(manifest["members"]) != set(_FILES)
        or {p.name for p in path.iterdir()} != {"manifest.json", *_FILES}
    ):
        raise ValueError("campaign package inventory or source mismatch")
    members = {}
    for name in _FILES:
        content = v1._read_regular(v1._inside(path / name, workspace), _LIMIT)
        if hashlib.sha256(content).hexdigest() != manifest["members"][name]:
            raise ValueError("campaign package member changed: " + name)
        members[name] = content
    policy = AdmissionPolicy.model_validate(v1.decode_json(members["policy.json"]))
    if policy.mode != manifest["mode"]:
        raise ValueError("campaign evidence mode mismatch")
    envelope = score_campaign(
        policy,
        v1.decode_json(members["evidence.json"]),
        expected_root=manifest["members"]["policy.json"],
        expected_evidence_root=manifest["members"]["evidence.json"],
    )
    rebuilt = _outputs(envelope)
    if any(members[k] != v for k, v in rebuilt.items()):
        raise ValueError("campaign score replay mismatch")
    receipt = {
        "format": "devbench.six-scorecard-replay/1",
        "original_root_sha256": expected_root,
        "verified_members": manifest["members"],
        "mode": policy.mode,
        "clinical_release_allowed": False,
    }
    _publish_fresh(
        target, {**rebuilt, "replay-receipt.json": v1.canonical_json_bytes(receipt)}
    )
    return receipt


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in (
        "validate-admission",
        "score-campaign",
        "build-envelope",
        "adjudicate-panel",
        "replay-campaign",
    ):
        cmd = sub.add_parser(command)
        cmd.add_argument("--workspace", type=Path, required=True)
        if command == "adjudicate-panel":
            cmd.add_argument("--panel", required=True)
            cmd.add_argument("--expected-panel-root", required=True)
        elif command == "replay-campaign":
            cmd.add_argument("--package", required=True)
            cmd.add_argument("--expected-root", required=True)
            cmd.add_argument("--output", required=True)
        else:
            cmd.add_argument("--policy", required=True)
            cmd.add_argument("--expected-policy-root", required=True)
            if command != "validate-admission":
                cmd.add_argument("--evidence", required=True)
                cmd.add_argument("--expected-evidence-root", required=True)
                cmd.add_argument("--output", required=True)
    return parser


def main(argv=None) -> int:
    from .expert_panel import adjudicate_panel

    parser = _parser()
    args = parser.parse_args(argv)

    def read(name):
        return v1.decode_json(
            v1._read_regular(v1._inside(name, args.workspace), _LIMIT)
        )

    try:
        result: dict
        if args.command == "adjudicate-panel":
            panel = read(args.panel)
            if v1.record_digest(panel) != args.expected_panel_root:
                raise ValueError("blinded panel root mismatch")
            decision = adjudicate_panel(CardInput.model_validate(panel))
            print(decision.model_dump_json())
            return 0 if decision.adjudicated else 2
        if args.command == "replay-campaign":
            result = replay_release_scores(
                args.package, args.expected_root, args.output, workspace=args.workspace
            )
        else:
            protocol = read(args.policy)
            if not isinstance(protocol, dict):
                raise ValueError("policy must be a JSON object")
            if args.command == "validate-admission":
                policy = _policy_at_root(protocol, args.expected_policy_root)
                validate_campaign_admission(policy, args.expected_policy_root)
                result = {
                    "admission": "admitted",
                    "mode": policy.mode,
                    "policy_sha256": args.expected_policy_root,
                    "clinical_release_allowed": False,
                }
            else:
                if protocol.get("format") != "devbench.six-scorecard-policy/1":
                    raise ValueError("six-scorecard policy required")
                result = write_score_package(
                    args.output,
                    protocol=protocol,
                    ledger=read(args.evidence),
                    expected_root=args.expected_policy_root,
                    workspace=args.workspace,
                    expected_evidence_root=args.expected_evidence_root,
                )
        print(json.dumps(result, allow_nan=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise SystemExit(f"Campaign rejected: {exc}") from exc


if __name__ == "__main__":
    raise SystemExit(main())
