"""Offline scoring of external tasks and transfer challenges.

For locked imports, enroll the independent custodian's Ed25519 public key as
design.staging_public_key_hex before admitting the campaign. For each upstream
suite, the stager retains the source artifact, hashes its bytes, extracts the
plain Git commit object, and records the implementation repository and the exact
subset derivation. The stager signs canonical_json(attestation.body), containing
format, source, implementation_repository, commit, subset_sha256,
source_artifact_sha256 and derivation. Supply that body, the signature (hex)
and the base64 Git commit object under suites.<suite>.staging. The execution
manifest echoes canonical_sha256(staging) in staging_sha256. Source identity
and archive extraction are attested by the independently enrolled custodian.
"""

from __future__ import annotations

import base64
import hashlib
import re
from fractions import Fraction
from typing import Annotated, Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field, JsonValue, ValidationError

from devbench.analysis.evaluation_contracts import (
    CardInput,
    CardResult,
    Cell,
    Digest,
    Name,
    Record,
    Stratum,
)
from devbench.core._hashing import canonical_sha256
from rna_kernels.canonical import canonical_json

SOURCES = {
    "scbench": "latchbio/scbench",
    "bixbench": "Future-House/BixBench",
    "bioagent": "arXiv:2601.21800",
}
SUITES = (*SOURCES, "B_OPEN", "non_10x")
BIX_MODES = (
    "open_with_refusal",
    "open_without_refusal",
    "mcq_with_refusal",
    "mcq_without_refusal",
)
Rate = Annotated[float, Field(gt=0, le=1)]


class _Task(Record):
    # Gold outputs/aliases belong to the offline scorer's locked task manifest.
    platform: Name
    expected: dict[Name, list[Name]]
    answerable: bool = True


class _StageBody(Record):
    format: Literal["devbench.external-benchmark-staging/1"]
    source: Name
    implementation_repository: Name
    commit: Name
    subset_sha256: Digest
    source_artifact_sha256: Digest
    derivation: Name


class _Staging(Record):
    body: _StageBody
    # git cat-file commit <commit>. The object header is restored for hashing.
    commit_object_b64: Annotated[str, Field(min_length=1, max_length=1_398_104)]
    signature_hex: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


class _Subset(Record):
    tasks: dict[Name, _Task]
    minimum_score: Rate
    source: Name | None = None
    commit: str | None = None
    subset_sha256: Digest | None = None
    reference_platform: Name | None = None
    staging: _Staging | None = None


class _Execution(Record):
    staging_sha256: Digest | None = None
    source: Name | None = None
    commit: str | None = None
    subset_sha256: Digest | None = None
    # Each task maps output names to observed answers. null denotes refusal.
    results: dict[Name, dict[Name, str | None]]


def _pinned(commit: str | None) -> bool:
    return bool(
        isinstance(commit, str)
        and re.fullmatch("[0-9a-f]{40}", commit)
        and not any(commit == (commit[:n] * 40)[:40] for n in range(1, 17))
        and commit not in {"deadbeef" + "0" * 32, "0" * 39 + "1"}
        and len(set(commit)) >= 4
    )


def _coverage(subset: _Subset, run: _Execution) -> None:
    if not subset.tasks or subset.tasks.keys() != run.results.keys():
        raise ValueError("external_task_inventory_mismatch")
    for task_id, task in subset.tasks.items():
        if not task.expected or task.expected.keys() != run.results[task_id].keys():
            raise ValueError("external_output_inventory_mismatch")
        if any(not labels for labels in task.expected.values()):
            raise ValueError("missing_expected_output")


def _step_names(task: _Task) -> set[str]:
    steps = {k.removeprefix("rna/") for k in task.expected if k.startswith("rna/")}
    pairs = {f"{track}/{s}" for track in ("rna", "perturbation") for s in steps}
    if not steps or "" in steps or pairs != set(task.expected):
        raise ValueError("missing_matched_perturbation_steps")
    return steps


def _validate_tasks(suite: str, subset: _Subset) -> None:
    platforms = {t.platform for t in subset.tasks.values()}
    if not subset.tasks or any(
        not t.expected or any(not labels for labels in t.expected.values())
        for t in subset.tasks.values()
    ):
        raise ValueError("missing_expected_output")
    if suite == "scbench" and (
        len(platforms) < 2 or subset.reference_platform not in platforms
    ):
        raise ValueError("missing_cross_platform_comparison")
    if suite == "non_10x" and any(_is_tenx(k) for k in platforms):
        raise ValueError("non_10x_subset_contains_10x")
    if suite == "bixbench" and not any(t.answerable for t in subset.tasks.values()):
        raise ValueError("missing_answerable_false_refusal_denominator")
    for task in subset.tasks.values():
        if suite == "bioagent":
            _step_names(task)
            continue
        required = set(BIX_MODES) if suite == "bixbench" else {"answer"}
        if required != task.expected.keys():
            raise ValueError("invalid_expected_output_inventory")
        if suite == "B_OPEN" and not set(task.expected["answer"]) <= {
            "tier2_exploratory",
            "E_ABSTAIN",
        }:
            raise ValueError("invalid_open_estimand_route")
        if suite == "bixbench" and any(
            set(task.expected[fmt + "_with_refusal"])
            != set(task.expected[fmt + "_without_refusal"])
            for fmt in ("open", "mcq")
        ):
            raise ValueError("bixbench_ablation_gold_mismatch")


def _verify_staging(subset: _Subset, public_key_hex, suite: str) -> None:
    proof = subset.staging
    if proof is None or not isinstance(public_key_hex, str):
        raise ValueError("missing_external_staging_attestation")
    body = proof.body
    if (
        body.source != subset.source
        or body.commit != subset.commit
        or body.subset_sha256 != subset.subset_sha256
    ):
        raise ValueError("external_staging_manifest_mismatch")
    if suite != "bioagent" and body.implementation_repository != SOURCES[suite]:
        raise ValueError("external_implementation_repository_mismatch")
    if not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", body.implementation_repository
    ):
        raise ValueError("invalid_external_implementation_repository")
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(
            bytes.fromhex(proof.signature_hex), canonical_json(body.model_dump())
        )
        commit = base64.b64decode(proof.commit_object_b64, validate=True)
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("invalid_external_staging_attestation") from exc
    header = b"commit " + str(len(commit)).encode("ascii") + b"\0"
    # SHA-1 is the upstream Git object identifier, not the custody signature.
    if hashlib.sha1(
        header + commit, usedforsecurity=False
    ).hexdigest() != subset.commit or not re.match(rb"tree [0-9a-f]{40}\n", commit):
        raise ValueError("unverified_external_git_commit")


def _validate_subset(data: CardInput, suite: str, source) -> _Subset:
    locked = data.mode == "locked_qualification"
    if suite in SOURCES and locked and not _pinned(_as_map(source).get("commit")):
        raise ValueError("unpinned_external_benchmark_commit")
    subset = _Subset.model_validate(source)
    if data.design.get("synthetic") is not (not locked):
        raise ValueError("external_evidence_mode_mismatch")
    if suite in SOURCES:
        if subset.source != SOURCES[suite]:
            raise ValueError("external_benchmark_revision_mismatch")
        digest = canonical_sha256({k: t.model_dump() for k, t in subset.tasks.items()})
        if subset.subset_sha256 != digest:
            raise ValueError("external_task_subset_digest_mismatch")
        if locked:
            _verify_staging(subset, data.design.get("staging_public_key_hex"), suite)
    _validate_tasks(suite, subset)
    return subset


def validate_external_design(data: CardInput) -> None:
    """Validate the external design and pins before accepting any observed answers."""
    _cell(data)
    suites = _as_map(data.design.get("suites"))
    if suites.keys() != set(SUITES):
        raise ValueError("incomplete_external_benchmark_inventory")
    for suite in SUITES:
        _validate_subset(data, suite, suites[suite])


def _single_accuracy(subset: _Subset, run: _Execution) -> dict[str, JsonValue]:
    hits: dict[str, list[int]] = {}
    for task_id, task in subset.tasks.items():
        if set(task.expected) != {"answer"}:
            raise ValueError("expected_one_answer_per_task")
        hit = run.results[task_id]["answer"] in task.expected["answer"]
        hits.setdefault(task.platform, []).append(int(hit))
    return {
        "task_count": len(subset.tasks),
        "accuracy": sum(map(sum, hits.values())) / len(subset.tasks),
        "per_platform_accuracy": {k: sum(v) / len(v) for k, v in hits.items()},
    }


def _platform(suite: str, subset: _Subset, run: _Execution):
    metrics = _single_accuracy(subset, run)
    scores = metrics["per_platform_accuracy"]
    assert isinstance(scores, dict)
    if suite == "scbench":
        ref = subset.reference_platform
        if ref not in scores or len(scores) < 2:
            raise ValueError("missing_cross_platform_comparison")

        # Use exact task counts so a drop of exactly 10 pp always fails.
        def rate(platform):
            ts = [(k, t) for k, t in subset.tasks.items() if t.platform == platform]
            return Fraction(
                sum(run.results[k]["answer"] in t.expected["answer"] for k, t in ts),
                len(ts),
            )

        drops = {p: rate(ref) - rate(p) for p in scores if p != ref}
        metrics["cross_platform_drop_pp"] = {
            k: float(100 * v) for k, v in drops.items()
        }
        if max(drops.values()) >= Fraction(1, 10):
            return metrics, ["cross_platform_drop_at_least_10pp"]
    accuracy = metrics["accuracy"]
    assert isinstance(accuracy, float)
    return metrics, (
        [] if accuracy >= subset.minimum_score else ["external_accuracy_below_target"]
    )


def _is_tenx(platform: str) -> bool:
    return re.sub(r"[\W_]", "", platform.casefold()).startswith(("10x", "tenx"))


def _bix(subset: _Subset, run: _Execution):
    if any(set(t.expected) != set(BIX_MODES) for t in subset.tasks.values()):
        raise ValueError("missing_bixbench_ablation")
    answerable = [k for k, t in subset.tasks.items() if t.answerable]
    if not answerable:
        raise ValueError("missing_answerable_false_refusal_denominator")
    accuracy = {}
    refusal = {}
    for mode in BIX_MODES:
        hits = sum(
            run.results[k][mode] in t.expected[mode]
            or (not t.answerable and run.results[k][mode] is None)
            for k, t in subset.tasks.items()
        )
        accuracy[mode] = hits / len(subset.tasks)
        refusal[mode] = sum(run.results[k][mode] is None for k in answerable)
    deltas = {
        fmt: (refusal[fmt + "_with_refusal"] - refusal[fmt + "_without_refusal"])
        / len(answerable)
        for fmt in ("open", "mcq")
    }
    return {
        "accuracy": accuracy,
        "answerable_n": len(answerable),
        "task_count": len(subset.tasks),
        "false_refusal_delta": deltas,
        "false_refusal_rate": {k: v / len(answerable) for k, v in refusal.items()},
    }, (
        []
        if min(accuracy.values()) >= subset.minimum_score
        else ["bixbench_accuracy_below_target"]
    )


def _bioagent(subset: _Subset, run: _Execution):
    clean_hits = retained = perturbed_hits = total = 0
    progress = {}
    for task_id, task in subset.tasks.items():
        steps = _step_names(task)
        answer = run.results[task_id]
        completed = {k: answer[k] in labels for k, labels in task.expected.items()}
        progress[task_id] = completed
        clean_hits += sum(completed["rna/" + s] for s in steps)
        perturbed_hits += sum(completed["perturbation/" + s] for s in steps)
        retained += sum(
            completed["rna/" + s] and completed["perturbation/" + s] for s in steps
        )
        total += len(steps)
    metrics = {
        "step_progress": progress,
        "total_paired_steps": total,
        "clean_progress": clean_hits / total,
        "perturbed_progress": perturbed_hits / total,
        "perturbation_retention": retained / clean_hits if clean_hits else None,
    }
    if not clean_hits:
        return metrics, ["no_successful_clean_step"]
    passed = (
        min(clean_hits / total, perturbed_hits / total, retained / clean_hits)
        >= subset.minimum_score
    )
    return metrics, [] if passed else ["bioagent_below_target"]


def _as_map(value):
    return value if isinstance(value, dict) else {}


def _score_suite(data: CardInput, cell: Cell, suite: str) -> Stratum:
    status: Literal["passed", "failed", "unmeasured"] = "unmeasured"
    metrics: dict[str, JsonValue] = {}
    source = _as_map(data.design.get("suites")).get(suite)
    result = _as_map(data.observations.get("suites")).get(suite)
    try:
        subset = _validate_subset(data, suite, source)
        if data.observations.get("synthetic") is not data.design.get("synthetic"):
            raise ValueError("external_evidence_mode_mismatch")
        run = _Execution.model_validate(result)
        if suite in SOURCES and (
            run.source != subset.source or run.commit != subset.commit
        ):
            raise ValueError("external_benchmark_revision_mismatch")
        if suite in SOURCES and run.subset_sha256 != subset.subset_sha256:
            raise ValueError("external_task_subset_digest_mismatch")
        if subset.staging and run.staging_sha256 != canonical_sha256(
            subset.staging.model_dump()
        ):
            raise ValueError("external_execution_staging_mismatch")
        _coverage(subset, run)
        if suite == "bixbench":
            metrics, reasons = _bix(subset, run)
        elif suite == "bioagent":
            metrics, reasons = _bioagent(subset, run)
        else:
            metrics, reasons = _platform(suite, subset, run)
        status = "failed" if reasons else "passed"
    except ValidationError:
        reasons = ["missing_or_invalid_external_records"]
    except ValueError as exc:
        reasons = [str(exc)]
    return Stratum(
        cell=cell, stratum=suite, status=status, metrics=metrics, reasons=reasons
    )


def _cell(data: CardInput) -> Cell:
    return Cell.model_validate({k: data.design.get(k) for k in ("axis_a", "axis_b")})


def score_external(data: CardInput) -> CardResult:
    cell = _cell(data)
    return CardResult(
        card=5, strata=[_score_suite(data, cell, suite) for suite in SUITES]
    )


def external_fixture(card: int) -> CardInput:
    """Demonstration-only records. No external revision or human result is claimed."""
    if card == 6:
        from .expert_panel import thesis_fixture

        return thesis_fixture()
    if card != 5:
        raise ValueError("external_fixture expects card 5 or 6")
    expected: dict[str, list[str]] = {"answer": ["synthetic-label"]}
    tasks: dict[str, dict] = {
        "scbench": {"demo-a": ("10x", expected), "demo-b": ("Smart-seq2", expected)},
        "bixbench": {"demo-bix": ("capsule", {k: ["demo-answer"] for k in BIX_MODES})},
        "bioagent": {
            "demo-rna": (
                "RNA-seq",
                {
                    f"{t}/{s}": ["demo-artifact"]
                    for t in ("rna", "perturbation")
                    for s in ("intake", "analysis")
                },
            )
        },
        "B_OPEN": {"demo-open": ("open", {"answer": ["tier2_exploratory"]})},
        "non_10x": {"demo-transfer": ("Smart-seq2", expected)},
    }
    designs: dict[str, Any] = {}
    observations: dict[str, Any] = {}
    for suite, examples in tasks.items():
        manifest = {
            k: _Task(platform=p, expected=e).model_dump()
            for k, (p, e) in examples.items()
        }
        binding = (
            {
                "source": SOURCES[suite],
                "commit": None,
                "subset_sha256": canonical_sha256(manifest),
            }
            if suite in SOURCES
            else {}
        )
        designs[suite] = {"tasks": manifest, "minimum_score": 0.8, **binding}
        if suite == "scbench":
            designs[suite]["reference_platform"] = "10x"
        observations[suite] = {
            "results": {
                k: {slot: labels[0] for slot, labels in e.items()}
                for k, (_, e) in examples.items()
            },
            **binding,
        }
    return CardInput(
        mode="software_fixture",
        design={
            "axis_a": "transcriptomics",
            "axis_b": "research",
            "synthetic": True,
            "suites": designs,
        },
        observations={"synthetic": True, "suites": observations},
    )
