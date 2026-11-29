"""Run installed RNA Plugin fixtures against the committed M0–M4 catalogue."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path

import pytest

from devbench.core.rna_answerability import EXPLORATORY_A3_MODALITIES
from devbench.mcp.registry import catalog
from devbench.platform.rna_execution_coverage import (
    COMMITTED_M4_VARIANTS,
    COMMITTED_TIER1_CATALOGUE,
    ExecutorBinding,
    VerifiedRun,
    evaluate_committed_execution_coverage,
)


class ReleaseObservations:
    """Publish a fixture's observations only after its entire pytest item passes."""

    def __init__(self):
        self.runs: dict[ExecutorBinding, list[VerifiedRun]] = defaultdict(list)
        self._pending: list[tuple[ExecutorBinding, VerifiedRun]] = []
        self._active: str | None = None
        self._passed: set[str] = set()
        self.incomplete_items: dict[str, str] = {}

    def pytest_collectreport(self, report):
        if report.skipped or report.failed:
            self.incomplete_items[report.nodeid] = report.outcome

    def pytest_deselected(self, items):
        for item in items:
            self.incomplete_items[item.nodeid] = "deselected"

    def pytest_runtest_logstart(self, nodeid, location):
        self._active = nodeid
        self._pending.clear()
        self._passed.clear()

    def pytest_runtest_logreport(self, report):
        if report.nodeid == self._active:
            if report.passed and not hasattr(report, "wasxfail"):
                self._passed.add(report.when)
            else:
                disposition = report.outcome
                if hasattr(report, "wasxfail"):
                    disposition = "xpass" if report.passed else "xfail"
                self.incomplete_items[report.nodeid] = disposition

    def pytest_runtest_logfinish(self, nodeid, location):
        if (
            self._active == nodeid
            and nodeid not in self.incomplete_items
            and self._passed == {"setup", "call", "teardown"}
        ):
            for binding, observation in self._pending:
                self.runs[binding].append(observation)
        self._active = None
        self._pending.clear()

    def expect(self, binding: ExecutorBinding) -> None:
        self.runs.setdefault(binding, [])

    def record(self, binding: ExecutorBinding, observation: VerifiedRun) -> None:
        if (
            self._active is None
            or type(observation) is not VerifiedRun
            or observation.binding != binding
        ):
            raise ValueError("Only a running fixture can record its typed observation")
        self._pending.append((binding, observation))

    def observe(self, binding: ExecutorBinding) -> tuple[VerifiedRun, ...]:
        return tuple(self.runs[binding])


class ReleaseFixtures:
    def __init__(self, observations):
        self.observations = observations

    def pytest_configure(self, config):
        config.pluginmanager.register(self.observations, "devharness-rna-release")


def release_image_defaults(root):
    """Previously staged OCI identities used by installed verification fixtures."""
    defaults = {}
    spatial_path = root / "validation/m4-2/worker-images.json"
    if spatial_path.is_file():
        spatial = json.loads(spatial_path.read_bytes())["images"]
        defaults["spatial_giotto"] = (
            "DEVBENCH_M4_SPATIAL_GIOTTO_IMAGE",
            spatial["devharness-m4-wave2-final-giotto:arm64"]["image_id"],
        )
    installed_path = root / "validation/m4-3/worker-images.json"
    if installed_path.is_file():
        installed = json.loads(installed_path.read_bytes())["images"]
        for key in ("nfcore_rnaseq", "nfcore_scrnaseq"):
            defaults[key] = (
                "DEVBENCH_M4_" + key.removeprefix("nfcore_").upper() + "_IMAGE",
                installed[key]["config_digest"],
            )
    return defaults


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    fixtures = sorted((root / "tests").glob("test_installed_plugin_*_graph.py"))
    # This target explicitly executes the local installed-plugin release fixtures.
    os.environ.setdefault("DEVBENCH_T15_DOCKER", "1")
    for variable, image in release_image_defaults(root).values():
        os.environ.setdefault(variable, image)
    observations = ReleaseObservations()
    # Never invoke pytest without paths, which would collect the entire suite.
    tests = (
        pytest.main(
            ["-q", *(str(path) for path in fixtures)],
            plugins=[ReleaseFixtures(observations)],
        )
        if fixtures
        else pytest.ExitCode.NO_TESTS_COLLECTED
    )
    coverage = evaluate_committed_execution_coverage(
        observations.runs, observe=observations.observe, registered_kernels=catalog()
    )
    ready = (
        tests == pytest.ExitCode.OK
        and not observations.incomplete_items
        and coverage.release_ready
    )
    print(
        json.dumps(
            {
                "catalogue": "M0-M4_repository_tier1",
                "required_bindings": len(COMMITTED_TIER1_CATALOGUE),
                "completed_routes": len(coverage.verified),
                "required_m4_variants": sum(map(len, COMMITTED_M4_VARIANTS.values())),
                "missing_m4_variants": coverage.missing_variants,
                "verified_m4_variants": {
                    name: {
                        variant: {
                            "assay": run.binding.route.assay,
                            "entry_point": run.binding.route.entry_point,
                            "plan_sha256": run.approved_plan_sha256,
                            "receipt_sha256": run.graph.receipt_sha256,
                            "result_sha256": dict(run.graph.artifacts)[
                                run.variant_evidence.result_artifact_id
                            ],
                        }
                        for variant, run in sorted(proofs.items())
                        if run.variant_evidence is not None
                    }
                    for name, proofs in sorted(coverage.verified_variants.items())
                },
                "uncovered_promised_routes": len(coverage.blockers),
                "missing_bindings": coverage.blockers,
                "uncatalogued_kernels": coverage.uncatalogued_kernels,
                "unregistered_kernels": coverage.unregistered_kernels,
                "incomplete_fixture_items": observations.incomplete_items,
                "a3_routes": {
                    question: {
                        "modality": modality,
                        "disposition": "tier2_exploratory_route",
                        "tier1_binding": "deferred_post_m4",
                        "when_primitives_absent": "scientific_refusal",
                    }
                    for question, modality in EXPLORATORY_A3_MODALITIES.items()
                },
                "verified_routes": [
                    {
                        "family": run.binding.route.family_id,
                        "question": run.binding.route.question,
                        "assay": run.binding.route.assay,
                        "entry_point": run.binding.route.entry_point,
                        "operation": name,
                        "formats": run.binding.input_formats,
                        "version": run.binding.version,
                        "fixture_sha256": run.fixture_sha256,
                        "runtime_sha256": run.binding.runtime_sha256,
                        "graph_receipt_sha256": run.graph.receipt_sha256,
                        "studio_receipt_sha256": run.studio.receipt_sha256,
                    }
                    for name, run in sorted(coverage.verified.items())
                ],
                "offline_private_verified": coverage.offline_private_verified,
                "multifamily_resume_verified": coverage.multifamily_resume_verified,
                "release_ready": ready,
            },
            sort_keys=True,
        )
    )
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
