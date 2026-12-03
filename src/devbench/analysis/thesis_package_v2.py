"""Seal and verify the v2 thesis contract from one joined, revision-fenced snapshot."""

from __future__ import annotations

import hashlib
import platform
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from devbench.core._files import hash_bounded_file, read_bounded_file, read_bounded_json
from devbench.core._hashing import decode_receipt_json
from devbench.engine.permissions import require_protected_storage
from devbench.engine.workflow_operations import OperationBlocked
from devharness_core.provenance import hash_artifact
from rna_kernels.canonical import canonical_json

from .thesis_report import (
    CITATION_NOTE,
    audited_references,
    bind_report_sections,
    reference_lines,
)
from .thesis_synthesis_evidence import (
    MAX_ARTIFACT_BYTES,
    _probabilities,
    validate_answer,
    validate_negative_aims,
)

FORMAT = "devbench.adaptive-thesis/2"
REPLAY_FORMAT = "devbench.thesis-mounted-replay/2"
RECEIPT = "thesis-package-receipt.json"
MANIFEST = "provenance_manifest.json"
INDEX = "replay_bundle/index.json"
FINDINGS = "results/research_findings.json"
HISTORY = "aims/revision_history.json"
REFERENCES = "custody/pinned_references.json"
CONTAINERS = "custody/container_digests.json"
SCHEMA_PATH = "results/answer_schema.json"
ANSWER_PATH = "results/final_discovery.json"
PARAMETERS = "replay_bundle/parameters.json"
PATHS = {
    "data_inventory_path": "custody/data_inventory.json",
    "forensics_report_path": "custody/forensics_report.json",
    "representation_lineage_path": "custody/representation_lineage.json",
    "aim_lifecycle_path": "aims/aim_lifecycle.json",
    "execution_dag_path": "custody/execution_dag.json",
    "falsification_probes_path": "diagnostics/falsification_probes.json",
    "benchmark_comparisons_path": "diagnostics/benchmark_comparisons.json",
    "critic_reviews_path": "diagnostics/critic_reviews.json",
    "literature_comparison_path": "literature/literature_comparison.json",
}
DIRECTORIES = (
    "results/tables",
    "results/cross_aim_bh",
    "figures",
    "replay_bundle/requests",
    "replay_bundle/plans",
    "replay_bundle/tier2_scripts",
)
POLICY = {
    "same_arch_exact_bytes": True,
    "cross_arch_max_abs_tol_p": 1e-5,
    "cross_arch_max_abs_tol_q": 1e-5,
    "policy": "ADR-16",
}
RECORD_PATHS = {
    *PATHS.values(),
    FINDINGS,
    HISTORY,
    REFERENCES,
    CONTAINERS,
    INDEX,
    PARAMETERS,
}
REQUIRED = RECORD_PATHS | {
    MANIFEST,
    "summary.md",
    "methods.md",
    "replay_bundle/replay.py",
}
TIERS = (
    "none",
    "L1_execution_verified",
    "L2_statistically_calibrated",
    "L3_scientifically_supported",
)
_SAFE_PATH = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}(?:/[A-Za-z0-9][A-Za-z0-9_.:-]{0,254}){0,4}"
)
_DIGEST = re.compile(r"[a-f0-9]{64}")
MAX_INVENTORY_BYTES = 8_000_000
MAX_FILES = 32768

# Kept inline so verification also works from an installed wheel.
MANIFEST_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "DevHarness Adaptive Thesis Provenance Manifest v2",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "format",
        "package_mode",
        "lineage_id",
        "ledger_revision",
        "adaptive_root_sha256",
        "question",
        "outcome",
        "privacy_floor",
        "clinical_release_allowed",
        "claim_summary",
        "data_inventory_path",
        "forensics_report_path",
        "representation_lineage_path",
        "aim_lifecycle_path",
        "execution_dag_path",
        "falsification_probes_path",
        "critic_reviews_path",
        "requirement_sources",
        "negative_aim_families",
        "failed_attempts_preserved",
        "figures",
        "unavailable_figures",
        "external_large_artifacts",
        "runtime",
        "follow_up",
    ],
    "properties": {
        "format": {"const": "devbench.adaptive-thesis/2"},
        "package_mode": {"enum": ["general_research", "benchmark_schema_bound"]},
        "lineage_id": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{1,128}$"},
        "ledger_revision": {"type": "integer", "minimum": 1},
        "adaptive_root_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "question": {"type": "string", "minLength": 1, "maxLength": 4000},
        "outcome": {"enum": ["completed", "partial", "refused", "abstained"]},
        "privacy_floor": {"enum": ["synthetic", "public", "private", "clinical"]},
        "clinical_release_allowed": {"const": False},
        "claim_summary": {
            "type": "object",
            "required": [
                "highest_claim_tier",
                "execution_verified_L1",
                "statistically_calibrated_L2",
                "ai_critic_verified",
                "scientifically_supported_L3",
                "l3_corroboration_basis",
                "clinically_validated_L4",
            ],
            "properties": {
                "highest_claim_tier": {
                    "enum": [
                        "none",
                        "L1_execution_verified",
                        "L2_statistically_calibrated",
                        "L3_scientifically_supported",
                    ]
                },
                "execution_verified_L1": {"type": "boolean"},
                "statistically_calibrated_L2": {"type": "boolean"},
                "ai_critic_verified": {"type": "boolean"},
                "scientifically_supported_L3": {"type": "boolean"},
                "l3_corroboration_basis": {
                    "enum": [
                        "none",
                        "external_replication",
                        "orthogonal_validation",
                        "human_expert_panel",
                    ]
                },
                "clinically_validated_L4": {"const": False},
            },
        },
        "data_inventory_path": {"type": "string"},
        "forensics_report_path": {"type": "string"},
        "representation_lineage_path": {"type": "string"},
        "aim_lifecycle_path": {"type": "string"},
        "execution_dag_path": {"type": "string"},
        "falsification_probes_path": {"type": "string"},
        "benchmark_comparisons_path": {"type": ["string", "null"]},
        "critic_reviews_path": {"type": "string"},
        "literature_comparison_path": {"type": ["string", "null"]},
        "requirement_sources": {"type": "object"},
        "cross_aim_bh": {"type": "object"},
        "negative_aim_families": {"type": "object"},
        "failed_attempts_preserved": {"type": "integer", "minimum": 0},
        "figures": {"type": "array"},
        "report_sections": {"type": "array"},
        "unavailable_figures": {"type": "array"},
        "external_large_artifacts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "version_id",
                    "representation_class",
                    "sha256",
                    "byte_size",
                    "hydration_protocol",
                ],
                "properties": {
                    "version_id": {"type": "string"},
                    "representation_class": {
                        "enum": [
                            "raw_reads_or_droplets",
                            "count_1_raw_counts",
                            "ambient_adjusted_counts",
                            "size_factor_normalized",
                            "integrated_latent_or_graph",
                            "spatial_geometry_and_residuals",
                            "aggregated_unit_counts",
                            "derived_summary",
                            "metadata_only",
                            "reference_only",
                        ]
                    },
                    "sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                    "byte_size": {"type": "integer", "minimum": 1},
                    "hydration_protocol": {"const": "local_directory_keyed_by_sha256"},
                },
            },
        },
        "runtime": {
            "type": "object",
            "required": [
                "coordinator_python",
                "coordinator_platform",
                "container_image_digests",
                "numerical_replay_available",
                "cross_architecture_policy",
            ],
            "properties": {
                "coordinator_python": {"type": "string"},
                "coordinator_platform": {"type": "string"},
                "container_image_digests": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "numerical_replay_available": {"type": "boolean"},
                "cross_architecture_policy": {
                    "type": "object",
                    "required": [
                        "same_arch_exact_bytes",
                        "cross_arch_max_abs_tol_p",
                        "cross_arch_max_abs_tol_q",
                    ],
                    "properties": {
                        "same_arch_exact_bytes": {"type": "boolean"},
                        "cross_arch_max_abs_tol_p": {"type": ["number", "null"]},
                        "cross_arch_max_abs_tol_q": {"type": ["number", "null"]},
                    },
                },
            },
        },
        "answer_binding": {
            "type": ["object", "null"],
            "description": "Populated only in benchmark_schema_bound mode; holds "
            "answer_schema_sha256, status, and "
            "final_discovery_sha256.",
        },
        "follow_up": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["experiment", "uncertainty", "observable"],
                "properties": {
                    "experiment": {"type": "string", "minLength": 1},
                    "uncertainty": {"type": "string", "minLength": 1},
                    "observable": {"type": "string", "minLength": 1},
                },
            },
        },
    },
}


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def claim_summary(aims, attempts):
    current = [
        a
        for a in aims
        if not a.get("invalidated_by_basis") and a.get("status") != "invalidated"
    ]
    best = max((TIERS.index(a.get("claim_tier", "none")) for a in current), default=0)
    if any(a.get("status") in {"succeeded", "completed", "accepted"} for a in attempts):
        best = max(best, 1)
    l3 = next((a for a in current if a.get("claim_tier") == TIERS[3]), {})
    return {
        "highest_claim_tier": TIERS[best],
        "execution_verified_L1": best >= 1,
        "statistically_calibrated_L2": best >= 2,
        "ai_critic_verified": any(
            bool(a.get("ai_critic_verified"))
            for a in current
            if a.get("claim_tier") == TIERS[best]
        ),
        "scientifically_supported_L3": best == 3,
        "l3_corroboration_basis": l3.get("l3_corroboration_basis", "none"),
        "clinically_validated_L4": False,
    }


def _attempts(records):
    dag = records[PATHS["execution_dag_path"]]
    return dag.get("projection", dag).get("attempt_history", [])


def _failed(records):
    return [
        a
        for a in _attempts(records)
        if a.get("status")
        in {"failed", "abstained", "refused", "cancelled", "timed_out", "aborted"}
    ]


def _items(value, key):
    if isinstance(value, dict):
        value = value.get(key, [])
    return (
        [value[k] for k in sorted(value)]
        if isinstance(value, dict)
        else list(value or [])
    )


def _text(value):
    from .episode_synthesis import _text as safe

    return safe(value)


def _show_data(data):
    emitted = False
    for label, names in (
        ("Observed", ("observed", "observations", "observed_inputs")),
        ("Declared", ("declared", "declarations")),
        ("Inferred", ("inferred", "inferences")),
        ("Unknowns", ("unknowns",)),
    ):
        for name in names:
            for value in data.get(name) or data.get("notes", {}).get(name) or []:
                if isinstance(value, dict):
                    value = (
                        value.get("description")
                        or value.get("version_id")
                        or value.get("artifact_id")
                        or value.get("sha256")
                    )
                if value is not None:
                    emitted = True
                    yield f"- {label}. {_text(value)}"
    if not emitted:
        yield "The data inventory contains no recorded observations or declarations."


def _show_findings(findings, aims, failed):
    for item in _items(findings, "findings"):
        if isinstance(item, dict):
            item = (
                item.get("statement")
                or item.get("summary")
                or item.get("description")
                or canonical_json(item).decode()
            )
        yield "- " + _text(item)
    for aim in aims:
        state = aim.get("status") or aim.get("epistemic_state") or "unknown"
        yield f"- Aim {_text(aim.get('aim_id'))} recorded {_text(state)}."
        outcome = aim.get("outcome") or {}
        if isinstance(outcome, dict) and outcome.get("rationale"):
            yield "  " + _text(outcome["rationale"])
    for attempt in failed:
        name = attempt.get("step_id") or attempt.get("run_id")
        yield (
            f"- {_text(name)} recorded {_text(attempt['status'])}. "
            + _text(attempt.get("reason") or "Reason unavailable.")
        )


def _figure_link(figure):
    state = _text(figure["plot_state"]["scientific_assessment"])
    return (
        f"- [Verified figure]({figure['image']}) and "
        f"[numeric sidecar]({figure['numeric_sidecar']}). "
        f"Scientific assessment is {state}."
    )


def _show_figures(manifest):
    by_path = {figure["image"]: figure for figure in manifest["figures"]}
    sections = manifest.get("report_sections", [])
    grouped = {ref["image"] for section in sections for ref in section["figures"]}
    for path, figure in by_path.items():
        if path not in grouped:
            yield _figure_link(figure)
    for section in sections:
        yield ""
        yield "### " + _text(section["title"])
        yield ""
        for ref in section["figures"]:
            yield _figure_link(by_path[ref["image"]])
    if not manifest["figures"]:
        yield "No verified plot and numeric sidecar were recorded."
    for item in manifest["unavailable_figures"]:
        yield "- Figure unavailable. " + _text(
            item.get("reason", "No verified receipt.")
        )


def _show_conclusions(manifest, findings, literature):
    yield (
        f"The investigation recorded {_text(manifest['outcome'])}. "
        "Its highest supported evidence tier is "
        f"{_text(manifest['claim_summary']['highest_claim_tier'])}."
    )
    for item in findings.get("limitations", []):
        yield "- " + _text(item)
    if isinstance(literature, dict):
        if (
            "report_sections" not in manifest
            and literature.get("semantic_entailment_verified") is False
        ):
            # Pre-section v2 summaries are replayed byte for byte.
            yield (
                "The literature audit records citation custody. "
                "Semantic entailment remains unverified."
            )
        for blocker in literature.get("blockers", []):
            yield "- Literature limitation. " + _text(blocker)
    for follow in manifest["follow_up"]:
        yield (
            f"- {_text(follow['experiment'])} Uncertainty. "
            f"{_text(follow['uncertainty'])} Observable. {_text(follow['observable'])}"
        )
    yield "Clinical release is held."


def _show_methods(manifest, methods):
    yield "# Versioned methods"
    yield ""
    for method in methods:
        if isinstance(method, dict):
            name = (
                method.get("operation_id")
                or method.get("procedure")
                or method.get("step_id")
            )
            version = (
                method.get("version") or method.get("procedure_version") or "unrecorded"
            )
            if name:
                yield f"- {_text(name)}, version {_text(version)}."
            for key in ("profile_id", "parameters_sha256", "environment_sha256"):
                if method.get(key):
                    yield f"  {key}. {_text(method[key])}"
        else:
            yield "- " + _text(method)
    for image in manifest["runtime"]["container_image_digests"]:
        yield f"- Recorded container `{image}`."
    yield ""
    yield (
        "Recorded evaluations include [benchmark comparisons]"
        "(diagnostics/benchmark_comparisons.json), [falsification probes]"
        "(diagnostics/falsification_probes.json), and [critic assessments]"
        "(diagnostics/critic_reviews.json)."
    )
    yield ""
    yield "Verify with `python replay_bundle/replay.py --expected-root <sha256>`."
    if manifest["runtime"]["numerical_replay_available"]:
        yield (
            "To run the captured recipes, supply `--input-root`, `--output`, "
            "and `--allow-data-execution`."
        )
        if manifest["runtime"].get("owner_replay_required"):
            yield "Use `--tier-b-owner` for the workspace holding the approval."


def _render(manifest, records):
    findings = records[FINDINGS]
    aims = _items(records[PATHS["aim_lifecycle_path"]], "research_aims")
    methods = findings.get("methods", [])
    lines = [
        "# RNA-seq thesis research package",
        "",
        "## What data do I have?",
        "",
        *_show_data(records[PATHS["data_inventory_path"]]),
        "",
        "## What question am I investigating?",
        "",
        _text(manifest["question"]),
    ]
    for aim in aims:
        question = aim.get("question") or aim.get("target_estimand") or "unknown"
        lines.append(f"- {_text(aim.get('aim_id', 'Aim'))}. {_text(question)}")
    lines.extend(
        [
            "",
            "## Which methods are appropriate, and why?",
            "",
            "The [versioned methods](methods.md) describe the recorded procedures.",
        ]
    )
    for method in methods:
        if isinstance(method, dict) and method.get("rationale"):
            lines.append("- " + _text(method["rationale"]))
    lines.extend(
        ["", "## What happened?", "", *_show_findings(findings, aims, _failed(records))]
    )
    for aim, families in sorted(manifest.get("negative_aim_families", {}).items()):
        for family in families:
            tested = family["tested_hypotheses"]
            lines.append(
                f"- {_text(aim)} had no significant finding among "
                f"{tested} tested hypotheses."
            )
    lines.extend(
        [
            *_show_figures(manifest),
            "",
            "## What can I conclude, and what remains uncertain?",
            "",
            *_show_conclusions(
                manifest, findings, records[PATHS["literature_comparison_path"]]
            ),
        ]
    )
    if "report_sections" in manifest:
        references = audited_references(records[PATHS["literature_comparison_path"]])
        lines.extend(reference_lines(references))
    return {
        name: ("\n".join(content) + "\n").encode()
        for name, content in (
            ("summary.md", lines),
            ("methods.md", _show_methods(manifest, methods)),
        )
    }


def _inventory(root, expected):
    raw = read_bounded_file(root / RECEIPT, MAX_INVENTORY_BYTES)
    if _sha(raw) != expected:
        raise ValueError(
            "Thesis package differs from independently retained receipt root"
        )
    receipt = decode_receipt_json(raw)
    files = receipt.get("files")
    if (
        set(receipt) != {"format", "files"}
        or receipt["format"] != FORMAT
        or not isinstance(files, dict)
        or len(files) > MAX_FILES
        or not REQUIRED <= files.keys()
        or raw != canonical_json(receipt)
    ):
        raise ValueError("Malformed v2 thesis package inventory")
    for name, digest in files.items():
        if not _SAFE_PATH.fullmatch(name) or not _DIGEST.fullmatch(digest):
            raise ValueError("Invalid v2 thesis package member")
        if hash_bounded_file(root / name, MAX_ARTIFACT_BYTES) != digest:
            raise ValueError(f"Thesis package artifact changed: {name}")
    _check_layout(root, files)
    return files


def _check_layout(root, files):
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Thesis inventory contains a symlink")
        if not path.is_dir():
            actual.add(path.relative_to(root).as_posix())
    if actual != set(files) | {RECEIPT}:
        raise ValueError("Thesis package contains unregistered files")
    if not all((root / name).is_dir() for name in DIRECTORIES):
        raise ValueError("Thesis package directory layout incomplete")


def _check_external(manifest, sources):
    expected = set()
    for item in manifest["external_large_artifacts"]:
        digest, size = item["sha256"], item["byte_size"]
        if size <= MAX_ARTIFACT_BYTES:
            raise ValueError("External large artifact is below the inline threshold")
        expected.add(digest)
        if sources is None:
            continue
        if digest not in sources:
            raise ValueError("External artifact missing from local hydration source")
        source = Path(sources[digest])
        if source != source.resolve() or not source.is_absolute():
            raise ValueError("External artifact requires a canonical local path")
        if item.get("directory_digest_format") == "devbench.input-tree/1":
            from devbench.mcp._sources import DirectoryInventory

            tree = DirectoryInventory(source, float("inf"))
            actual = {"sha256": tree.sha256, "size_bytes": tree.size}
        else:
            actual = hash_artifact(source, max_bytes=size, max_entries=100_000)
        if actual["sha256"] != digest or actual["size_bytes"] != size:
            raise ValueError(
                "External artifact bytes differ from their sealed reference"
            )
    if sources is not None and set(sources) != expected:
        raise ValueError("External source inventory differs from its manifest")


def _table(path):
    reader = pq.ParquetFile(path)
    columns = set(reader.schema_arrow.names)
    probabilities = columns.intersection({"p", "q", "p_value", "q_value"})
    if not probabilities:
        return None
    if probabilities not in ({"p", "q"}, {"p_value", "q_value"}):
        raise ValueError("Confirmatory table lacks paired p and q values")
    selected = list(
        probabilities | columns.intersection({"estimate_status", "missing_reason"})
    )
    tested = 0
    minimum = None
    for batch in reader.iter_batches(
        batch_size=2048, columns=selected, use_threads=False
    ):
        for row in batch.to_pylist():
            if _probabilities(row):
                q = row.get("q", row.get("q_value"))
                minimum = q if minimum is None else min(minimum, q)
                tested += 1
    return tested, minimum


def _closed(manifest, records):
    if manifest["outcome"] != "completed":
        return
    literature = records[PATHS["literature_comparison_path"]]
    for blocker in (
        "literature_corpus_source_retracted",
        "literature_corpus_correction_requires_review",
    ):
        if blocker in literature.get("blockers", ()):
            raise OperationBlocked(blocker)
    if "unknown" in literature.get("statuses", ()):
        raise OperationBlocked("literature_corpus_status_unverified")
    history = _items(records[HISTORY], "revision_history")
    approved = {e["aim_id"] for e in history if e.get("action") == "approve"}
    for aim in _items(records[PATHS["aim_lifecycle_path"]], "research_aims"):
        panel = aim.get("blinded_review")
        if panel and panel.get("status") != "passed":
            raise OperationBlocked("thesis_required_review_aim_not_closed")
        closed = aim.get("status") in {
            "supported",
            "no_significant_finding",
            "provisional_exploratory",
            "refused",
        } or aim.get("disposition") in {
            "negative_finding",
            "supported_confirmatory",
            "provisional_exploratory",
            "scientific_refusal",
        }
        if not closed and (
            aim.get("approval") is not None
            or aim.get("approved")
            or aim.get("aim_id") in approved
        ):
            raise OperationBlocked("thesis_approved_aim_not_closed")
        if not closed and aim.get("blinded_review_required"):
            raise OperationBlocked("thesis_required_review_aim_not_closed")
    _check_current_reviews(records)


def _check_current_reviews(records):
    critic = records[PATHS["critic_reviews_path"]]
    aims = {
        a["aim_id"]: a
        for a in _items(records[PATHS["aim_lifecycle_path"]], "research_aims")
    }
    latest = {}
    for row in sorted(
        _items(critic, "reviews"), key=lambda r: r.get("updated_revision", 0)
    ):
        aid = row.get("aim_id")
        aim = aims.get(aid)
        if aim and row.get("aim_version") not in (
            None,
            aim.get("version", row.get("aim_version")),
        ):
            continue
        key = (aid, row.get("aim_version"), row.get("gate"))
        latest[key] = row
    if any(r.get("status") != "passed" for r in latest.values()):
        raise OperationBlocked("thesis_required_review_aim_not_closed")
    for hold in _items(critic, "holds"):
        if hold.get("status") not in {"resolved", "withdrawn", "released", "closed"}:
            raise OperationBlocked("thesis_required_review_aim_not_closed")


def _check_replay_files(index, files):
    from .thesis_replay import _SCRIPT

    if files.get("replay_bundle/replay.py") != _sha(_SCRIPT.encode()):
        raise ValueError("Thesis replay entrypoint identity mismatch")
    seen = set()
    for group in ("steps", "single_cell_steps", "exploratory_steps", "mcp_steps"):
        for recipe in index.get(group, []):
            step = recipe["step_id"]
            if step in seen:
                raise ValueError("Duplicate replay step identity")
            seen.add(step)
            for path_key, digest_key in (
                ("request_path", "request_sha256"),
                ("plan_path", "parameters_sha256"),
                ("source_summary_path", "source_summary_sha256"),
            ):
                if path_key not in recipe:
                    continue
                if (
                    files.get(recipe[path_key]) != recipe.get(digest_key)
                    or recipe[path_key] not in files
                ):
                    raise ValueError("Replay file differs from its recipe")
            if group == "exploratory_steps":
                _check_tier_b_scripts(recipe, files)


def _check_tier_b_scripts(recipe, files):
    for key in ("source_sha256", "lock_sha256"):
        digest = recipe[key]
        if files.get(f"replay_bundle/tier2_scripts/{digest}") != digest:
            raise ValueError("Tier B source/lock differs from its recipe")


def _validate(manifest, records, root, files, sources):
    try:
        Draft202012Validator(MANIFEST_SCHEMA).validate(manifest)
    except ValidationError as error:
        raise ValueError(f"Invalid v2 provenance manifest: {error.message}") from error
    if any(manifest.get(key) != path for key, path in PATHS.items()):
        raise ValueError("Thesis manifest has an invalid sidecar path")
    _closed(manifest, records)
    runtime = manifest["runtime"]
    index = records[INDEX]
    _check_replay_files(index, files)
    if (
        index.get("format") != REPLAY_FORMAT
        or runtime["cross_architecture_policy"] != POLICY
        or runtime["numerical_replay_available"]
        != bool(
            any(
                index.get(key)
                for key in (
                    "steps",
                    "single_cell_steps",
                    "exploratory_steps",
                    "mcp_steps",
                )
            )
        )
    ):
        raise ValueError("Replay policy or runtime differs from retained recipes")
    if manifest["failed_attempts_preserved"] != len(_failed(records)):
        raise ValueError("Thesis failed attempt count differs from the execution DAG")
    summary = manifest["claim_summary"]
    observed_summary = claim_summary(
        _items(records[PATHS["aim_lifecycle_path"]], "research_aims"),
        _attempts(records),
    )
    if summary != observed_summary:
        raise ValueError(
            "Claim summary differs from the current aim and attempt records"
        )
    tier = TIERS.index(summary["highest_claim_tier"])
    if not all(
        summary[key] is (tier >= i)
        for i, key in enumerate(
            (
                "execution_verified_L1",
                "statistically_calibrated_L2",
                "scientifically_supported_L3",
            ),
            1,
        )
    ) or (summary["l3_corroboration_basis"] != "none") != (tier == 3):
        raise ValueError("Inconsistent thesis evidence tiers")
    _check_figures(manifest, root, files)
    if "report_sections" in manifest:
        sections = bind_report_sections(
            records[PARAMETERS],
            manifest["figures"],
            records[PATHS["execution_dag_path"]],
        )
        if manifest["report_sections"] != sections:
            raise ValueError("Report sections differ from the verified figure bindings")
    answer, status = _check_answer(manifest, root, files)
    _check_external(manifest, sources)
    _check_tables(manifest, records, root, files, sources, answer)
    return status


def _check_figures(manifest, root, files):
    seen_figures = set()
    for figure in manifest["figures"]:
        for key, digest_key in (
            ("image", "image_sha256"),
            ("numeric_sidecar", "data_sha256"),
        ):
            name = figure[key]
            if (
                not name.startswith("figures/")
                or name in seen_figures
                or files.get(name) != figure.get(digest_key)
            ):
                raise ValueError(
                    "Figure and numeric sidecar differ from the rendering receipt"
                )
            suffix = Path(name).suffix
            expected = {".png", ".pdf", ".svg"} if key == "image" else {".json", ".csv"}
            if suffix not in expected or name not in files:
                raise ValueError("Invalid thesis figure pair")
            from .thesis_synthesis_evidence import verify_figure_bytes

            verify_figure_bytes(
                suffix, read_bounded_file(root / name, MAX_ARTIFACT_BYTES)
            )
            seen_figures.add(name)
        if figure["plot_state"].get("render_verified") is not True or not figure[
            "plot_state"
        ].get("scientific_assessment"):
            raise ValueError("Figure lacks its rendered scientific assessment")
    if seen_figures != {p for p in files if p.startswith("figures/")}:
        raise ValueError("Unpaired figure in the thesis package")


def _check_answer(manifest, root, files):
    binding = manifest.get("answer_binding")
    answer = {}
    if manifest["package_mode"] == "benchmark_schema_bound":
        if (
            not isinstance(binding, dict)
            or files.get(SCHEMA_PATH) != binding.get("answer_schema_sha256")
            or SCHEMA_PATH not in files
        ):
            raise ValueError("Benchmark answer schema binding mismatch")
        if binding.get("status") == "validated":
            if ANSWER_PATH not in files or files[ANSWER_PATH] != binding.get(
                "final_discovery_sha256"
            ):
                raise ValueError("Benchmark answer digest mismatch")
            answer = read_bounded_json(root / ANSWER_PATH, MAX_ARTIFACT_BYTES)
            validate_answer(read_bounded_json(root / SCHEMA_PATH, 1_000_000), answer)
        elif (
            binding.get("status") != "withheld"
            or ANSWER_PATH in files
            or manifest["outcome"] == "completed"
        ):
            raise ValueError("Invalid withheld benchmark answer")
    elif binding is not None or {ANSWER_PATH, SCHEMA_PATH}.intersection(files):
        raise ValueError("General research package carries a benchmark answer")
    return answer, binding["status"] if binding else "not_applicable"


def _check_table_index(findings, files, external):
    inventory = {
        r["package_path"]: r["sha256"] for r in external if r.get("package_path")
    }
    inventory.update(files)
    for binding in findings.get("tables", []):
        if (
            not isinstance(binding, dict)
            or not binding.get("path")
            or (inventory.get(binding["path"]) != binding.get("sha256"))
        ):
            raise ValueError("Numeric table digest differs from the findings receipt")


def _check_tables(manifest, records, root, files, sources, answer):
    tables = {
        files[name]: _table(root / name)
        for name in files
        if name.startswith(("results/tables/", "results/cross_aim_bh/"))
        and name.endswith(".parquet")
    }
    findings = records[FINDINGS]
    external_tables = {
        r["sha256"]
        for r in manifest["external_large_artifacts"]
        if str(r.get("package_path", "")).endswith(".parquet")
    }
    if sources is not None:
        tables.update({digest: _table(sources[digest]) for digest in external_tables})
    for families in manifest.get("negative_aim_families", {}).values():
        for family in families:
            digest = family["artifact_sha256"]
            if digest in external_tables and sources is None:
                continue
            if tables.get(digest) != (family["tested_hypotheses"], family["minimum_q"]):
                raise ValueError(
                    "Negative family differs from its complete tested table"
                )
    _check_table_index(findings, files, manifest["external_large_artifacts"])
    lifecycle = records[PATHS["aim_lifecycle_path"]]
    checked = {
        **manifest,
        "aim_lifecycle": {
            "research_aims": [
                a
                for a in _items(lifecycle, "research_aims")
                if a.get("kind") and a.get("status")
            ]
        },
        "methods": [
            m
            for m in findings.get("methods", [])
            if isinstance(m, dict)
            and {"step_id", "operation_id", "purpose"} <= m.keys()
        ],
        "fields": findings.get("fields", {}),
    }
    validate_negative_aims(checked, answer)


def verify_snapshot_package(
    root: Path, expected_root: str, *, input_root: Path | None = None,
    regenerated: Mapping[str, Path] | None = None,
):
    files = _inventory(root, expected_root)
    manifest = read_bounded_json(root / MANIFEST, MAX_INVENTORY_BYTES)
    records = {
        name: read_bounded_json(root / name, MAX_ARTIFACT_BYTES)
        for name in RECORD_PATHS
    }
    sources = (
        None
        if input_root is None
        else {
            e["sha256"]: (regenerated or {}).get(e["sha256"], input_root / e["sha256"])
            for e in manifest["external_large_artifacts"]
        }
    )
    answer_status = _validate(manifest, records, root, files, sources)
    for name, content in _render(manifest, records).items():
        if content != read_bounded_file(root / name, MAX_INVENTORY_BYTES):
            raise ValueError(f"Thesis {name} differs from retained evidence")
    return {
        "valid": True,
        "evidence_verified": True,
        "answer_status": answer_status,
        "root_sha256": expected_root,
        "format": FORMAT,
        "scope": "package_consistency_with_retained_evidence",
        "external_artifacts_verified": not manifest["external_large_artifacts"]
        or sources is not None,
    }


def package_readout(root, manifest, files, *, snapshot_lookup=None):
    """Read the full, receipt-bound audit after verifying the package identity."""
    if manifest.get("format") != FORMAT:
        return {}, {}
    name = PATHS["literature_comparison_path"]
    raw = read_bounded_file(root / name, MAX_ARTIFACT_BYTES)
    if _sha(raw) != files[name]:
        raise ValueError("Research package literature audit changed")
    literature = decode_receipt_json(raw)
    references = audited_references(literature, snapshot_lookup)
    return {
        "report_sections": manifest.get("report_sections", []),
        "references": references,
        "citation_note": CITATION_NOTE if references else "",
    }, literature


def _store(stage, files, name, raw):
    if not _SAFE_PATH.fullmatch(name) or name == RECEIPT or len(files) >= MAX_FILES:
        raise ValueError("Invalid thesis package member")
    path = stage / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(raw, Path):
        raw = read_bounded_file(raw, MAX_ARTIFACT_BYTES)
    if not isinstance(raw, bytes) or len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("Large artifacts require verified external local references")
    with path.open("xb") as out:
        out.write(raw)
    files[name] = _sha(raw)


def _bind_answer(manifest, files):
    if SCHEMA_PATH in files:
        binding = {
            "answer_schema_sha256": files[SCHEMA_PATH],
            "status": "validated" if ANSWER_PATH in files else "withheld",
            "final_discovery_sha256": files.get(ANSWER_PATH),
        }
        if manifest.get("answer_binding", binding) != binding:
            raise ValueError("Benchmark answer binding differs from supplied bytes")
        manifest["answer_binding"] = binding


def _default_records(records):
    required_science = {
        FINDINGS,
        PATHS["aim_lifecycle_path"],
        PATHS["execution_dag_path"],
        PATHS["data_inventory_path"],
    }
    if missing := required_science - records.keys():
        raise ValueError(f"Joined thesis snapshot lacks {sorted(missing)}")
    records.setdefault(HISTORY, [])
    for name in (
        REFERENCES,
        PATHS["forensics_report_path"],
        PATHS["falsification_probes_path"],
        PATHS["benchmark_comparisons_path"],
        PATHS["critic_reviews_path"],
        PATHS["literature_comparison_path"],
        PATHS["representation_lineage_path"],
    ):
        records.setdefault(name, {"status": "no_receipt_recorded"})
    records.setdefault(
        INDEX, {"steps": [], "source_protocol": "local_directory_keyed_by_sha256"}
    )
    records[INDEX] = {
        **records[INDEX],
        "format": REPLAY_FORMAT,
        "cross_architecture_tolerances": POLICY,
        "target_comparison": "same_arch_exact_or_adr16_calibrated_mounted_family",
    }


def index_seal(db, lineage, revision, sha, literature):
    from devbench.core._hashing import canonical_sha256
    from devbench.engine.epistemic_graph import add_edge
    from devbench.engine.scientific_authority import ScientificAuthority

    for corpus in literature.get("snapshots", []):
        add_edge(
            db,
            lineage,
            "basis",
            corpus["basis_id"],
            "artifact",
            "thesis-package-" + sha,
            "claim",
        )
    state = {"root_sha256": sha, "ledger_revision": revision}
    ScientificAuthority._append_execution_record(
        db,
        lineage,
        {
            "kind": "execution_event",
            "record_id": "thesis-package-" + sha,
            "event": "thesis_package_sealed",
            "state": state,
            "state_sha256": canonical_sha256(state),
        },
    )


def write_snapshot_package(
    root: Path,
    *,
    manifest: dict,
    records: dict[str, Any],
    artifacts: Mapping[str, bytes | Path],
    revision_fence: Callable[[], None],
    external_sources: Mapping[str, Path] | None = None,
) -> dict:
    """Publish joined evidence under the caller's final ledger revision fence."""
    from .thesis_replay import _SCRIPT
    from .thesis_synthesis import _canonical_path

    root = require_protected_storage(_canonical_path(root))
    if root.exists():
        raise FileExistsError(root)
    records = dict(records)
    _default_records(records)
    numerical = bool(
        any(
            records[INDEX].get(key)
            for key in ("steps", "single_cell_steps", "exploratory_steps", "mcp_steps")
        )
    )
    runtime = {
        "coordinator_python": platform.python_version(),
        "coordinator_platform": platform.machine(),
        "container_image_digests": [],
        **manifest.get("runtime", {}),
        "numerical_replay_available": numerical,
        "owner_replay_required": bool(
            records[INDEX].get("mcp_steps") or records[INDEX].get("exploratory_steps")
        ),
        "cross_architecture_policy": POLICY,
    }
    records.setdefault(CONTAINERS, runtime)
    records.setdefault(
        PARAMETERS, {"question": manifest["question"], "outcome": manifest["outcome"]}
    )
    manifest = {
        "format": FORMAT,
        "package_mode": "benchmark_schema_bound"
        if SCHEMA_PATH in artifacts
        else "general_research",
        "clinical_release_allowed": False,
        "negative_aim_families": {},
        "requirement_sources": {},
        "figures": [],
        "unavailable_figures": [],
        "external_large_artifacts": [],
        "follow_up": [],
        "claim_summary": claim_summary(
            _items(records[PATHS["aim_lifecycle_path"]], "research_aims"),
            _attempts(records),
        ),
        **manifest,
        **PATHS,
        "runtime": runtime,
        "failed_attempts_preserved": len(_failed(records)),
    }
    manifest["report_sections"] = bind_report_sections(
        records[PARAMETERS], manifest["figures"], records[PATHS["execution_dag_path"]]
    )
    if records.keys() & artifacts.keys() or (
        {MANIFEST, RECEIPT, "summary.md", "methods.md"}
        & (records.keys() | artifacts.keys())
    ):
        raise ValueError("Conflicting thesis package artifacts")
    sources = dict(external_sources or {})
    binaries = dict(artifacts)
    binaries.setdefault("replay_bundle/replay.py", _SCRIPT.encode())
    files: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix=".thesis-", dir=root.parent) as temp:
        stage = Path(temp) / "package"
        stage.mkdir(mode=0o700)
        for directory in DIRECTORIES:
            (stage / directory).mkdir(parents=True, exist_ok=True)

        for name, value in records.items():
            _store(stage, files, name, canonical_json(value))
        for name, value in binaries.items():
            _store(stage, files, name, value)
        _bind_answer(manifest, files)
        answer_status = _validate(manifest, records, stage, files, sources)
        _store(stage, files, MANIFEST, canonical_json(manifest))
        for name, raw in _render(manifest, records).items():
            _store(stage, files, name, raw)
        raw_receipt = canonical_json({"format": FORMAT, "files": files})
        if len(raw_receipt) > MAX_INVENTORY_BYTES:
            raise ValueError("Thesis package receipt exceeds inventory budget")
        revision_fence()
        (stage / RECEIPT).write_bytes(raw_receipt)
        if root.exists():
            raise FileExistsError(root)
        stage.rename(root)
    return {
        "format": FORMAT,
        "root_sha256": _sha(raw_receipt),
        "outcome": manifest["outcome"],
        "answer_status": answer_status,
        "package_mode": manifest["package_mode"],
    }
