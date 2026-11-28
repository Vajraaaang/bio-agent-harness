"""The v2 export/replay contract verifies bytes, decisions and admission separately."""

import hashlib
import json

import pytest

from devbench.analysis import thesis_package_v2 as pkg
from devbench.analysis.thesis_replay import replay_thesis_package
from devbench.analysis.thesis_synthesis import (
    verify_thesis_package,
    write_thesis_package,
)
from devbench.engine.workflow_operations import OperationBlocked, OperationConflict
from rna_kernels.canonical import canonical_json
from tests.test_thesis_synthesis import _DiagnosticExecutor, _spec, make, step


def _sha(content):
    return hashlib.sha256(content).hexdigest()


def _snapshot():
    return (
        {
            "question": "Is expression associated with condition?",
            "lineage_id": "study",
            "adaptive_root_sha256": "a" * 64,
            "privacy_floor": "synthetic",
            "outcome": "partial",
            "ledger_revision": 2,
        },
        {
            pkg.FINDINGS: {"findings": ["The assay recorded a failed fit."]},
            pkg.PATHS["execution_dag_path"]: {
                "attempt_history": [
                    {
                        "step_id": "fit",
                        "status": "failed",
                        "reason": "insufficient_rank",
                    }
                ]
            },
            pkg.PATHS["data_inventory_path"]: {"observed": ["Four declared samples"]},
            pkg.PATHS["aim_lifecycle_path"]: {"research_aims": []},
        },
    )


@pytest.mark.parametrize("benchmark", [False, True])
def test_adaptive_package_modes(workspace_tmp_path, benchmark):
    root = workspace_tmp_path
    flow = make(root)
    worker = _DiagnosticExecutor()
    flow.insert(step("qc", purpose="checked_observation"))
    flow.dispatch("qc", worker, actor="researcher")
    schema, spec = _spec(root, flow)
    mode = "benchmark_schema_bound" if benchmark else "general_research"
    if not benchmark:
        spec = spec.model_copy(update={"answer_schema_sha256": None})
    package = root / "thesis"
    result = write_thesis_package(
        package,
        flow,
        spec,
        answer_schema=schema if benchmark else None,
        package_mode=mode,
        open_artifact=worker.open,
    )
    receipt = json.loads((package / pkg.RECEIPT).read_bytes())
    assert receipt["format"] == pkg.FORMAT
    assert pkg.REQUIRED <= set(receipt["files"])
    manifest = json.loads((package / pkg.MANIFEST).read_bytes())
    assert set(manifest) <= set(pkg.MANIFEST_SCHEMA["properties"])
    assert manifest["package_mode"] == mode
    assert manifest["clinical_release_allowed"] is False
    assert bool((package / pkg.ANSWER_PATH).is_file()) == benchmark
    assert verify_thesis_package(package, result["root_sha256"])["valid"]
    assert (
        sum(
            s.startswith("## ")
            for s in (package / "summary.md").read_text().splitlines()
        )
        == 5
    )


def _write(root, manifest, records, **options):
    return pkg.write_snapshot_package(
        root,
        manifest=manifest,
        records=records,
        artifacts=options.pop("artifacts", {}),
        revision_fence=options.pop("revision_fence", lambda: None),
        **options,
    )


def test_external_bytes_verified_and_verified_again_on_local_hydration(
    workspace_tmp_path,
):
    root = workspace_tmp_path
    corpus = root / "corpus"
    corpus.mkdir()
    original = corpus / "input"
    with original.open("wb") as stream:
        stream.seek(16_000_000)
        stream.write(b"1")
    with original.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    path = original.rename(corpus / digest)
    manifest, records = _snapshot()
    manifest["external_large_artifacts"] = [
        {
            "version_id": "input",
            "sha256": digest,
            "byte_size": path.stat().st_size,
            "representation_class": "count_1_raw_counts",
            "hydration_protocol": "local_directory_keyed_by_sha256",
        }
    ]
    package = root / "package"
    seal = _write(package, manifest, records, external_sources={digest: path})
    assert sum(p.stat().st_size for p in package.rglob("*") if p.is_file()) < 100000
    assert (
        verify_thesis_package(package, seal["root_sha256"])[
            "external_artifacts_verified"
        ]
        is False
    )
    assert verify_thesis_package(package, seal["root_sha256"], input_root=corpus)[
        "external_artifacts_verified"
    ]
    with path.open("r+b") as stream:
        stream.write(b"x")
    with pytest.raises(ValueError, match="External artifact bytes"):
        verify_thesis_package(package, seal["root_sha256"], input_root=corpus)
    with pytest.raises(ValueError, match="External artifact bytes"):
        _write(root / "other", manifest, records, external_sources={digest: path})


def test_stale_fence_and_open_hold_leave_no_receipt(workspace_tmp_path):
    manifest, records = _snapshot()
    manifest["outcome"] = "completed"
    root = workspace_tmp_path / "package"
    records[pkg.PATHS["critic_reviews_path"]] = {
        "holds": [{"hold_id": "h", "status": "open"}]
    }
    with pytest.raises(OperationBlocked, match="review"):
        _write(root, manifest, records)
    assert not root.exists()
    records[pkg.PATHS["critic_reviews_path"]]["holds"][0]["status"] = "resolved"

    def changed():
        raise OperationConflict("revision changed")

    with pytest.raises(OperationConflict, match="revision"):
        _write(root, manifest, records, revision_fence=changed)
    assert not root.exists()


def test_invalid_family_and_unregistered_file_rejected(workspace_tmp_path):
    from tests.test_cross_arch_equivalence import _parquet, _row

    m, r = _snapshot()
    with pytest.raises(ValueError, match="0 <= p <= q"):
        _write(
            workspace_tmp_path / "invalid",
            m,
            r,
            artifacts={"results/tables/genes.parquet": _parquet([_row(p=0.5, q=0.3)])},
        )
    root = workspace_tmp_path / "pkg"
    seal = _write(root, m, r)
    (root / "unbound.txt").write_text("not in the receipt")
    with pytest.raises(ValueError, match="unregistered"):
        verify_thesis_package(root, seal["root_sha256"])
    (root / "unbound.txt").unlink()
    receipt = json.loads((root / pkg.RECEIPT).read_bytes())
    (root / "summary.md").write_text("Unsubstantiated.")
    receipt["files"]["summary.md"] = _sha(b"Unsubstantiated.")
    wire = canonical_json(receipt)
    (root / pkg.RECEIPT).write_bytes(wire)
    with pytest.raises(ValueError, match="summary.md"):
        verify_thesis_package(root, _sha(wire))


@pytest.mark.parametrize(
    ("arch", "drift", "passed"),
    [
        ("arm64", 0.0, True),
        ("arm64", 0.000001, False),
        ("amd64", 0.000001, True),
        ("amd64", 0.0001, False),
    ],
)
def test_mounted_replay_dispatch_and_adr16_on_actual_outputs(
    workspace_tmp_path, monkeypatch, arch, drift, passed
):
    from devbench.engine import mounted_kernel_oci
    from devharness_controlled.native_contracts import (
        KERNEL_VERSIONS,
        MOUNTED_KERNEL_IMAGES,
    )
    from tests.test_cross_arch_equivalence import _parquet, _row

    root = workspace_tmp_path
    corpus = root / "inputs"
    corpus.mkdir()
    (corpus / _sha(b"{}")).write_bytes(b"{}")
    genes = _parquet([_row(p=0.1)])
    request = canonical_json({"family": "synthetic"})
    base = {
        "request_sha256": _sha(request),
        "family_sha256": _sha(b"{}"),
        "design_rank": 2,
    }
    summary = canonical_json({**base, "genes_sha256": _sha(genes)})
    m, r = _snapshot()
    steps = [
        {
            "step_id": "fit",
            "platform": "linux/arm64",
            "image_id": MOUNTED_KERNEL_IMAGES["linux/arm64"],
            "inputs": {"family.json": _sha(b"{}")},
            "genes_sha256": _sha(genes),
            "request_path": "replay_bundle/requests/fit.json",
            "source_summary_path": "replay_bundle/requests/summary.json",
            "request_sha256": _sha(request),
            "source_summary_sha256": _sha(summary),
            "alpha": 0.05,
            "package_versions": KERNEL_VERSIONS,
        }
    ]
    r[pkg.INDEX] = {
        "steps": steps,
        "source_protocol": "local_directory_keyed_by_sha256",
    }
    artifacts = {
        steps[0]["request_path"]: request,
        steps[0]["source_summary_path"]: summary,
        f"results/tables/{_sha(genes)}.parquet": genes,
    }
    package = root / "pkg"
    seal = _write(package, m, r, artifacts=artifacts)
    called = []

    def mounted(stage, **kwargs):
        called.append(kwargs["image_id"])
        assert (stage / "inputs/family.json").read_bytes() == b"{}"
        output = _parquet([_row(p=0.1 + drift)])
        (stage / "outputs/genes.parquet").write_bytes(output)
        (stage / "outputs/summary.json").write_bytes(
            canonical_json({**base, "genes_sha256": _sha(output)})
        )
        return {
            "error_type": None,
            "cleanup_confirmed": True,
            "platform": f"linux/{arch}",
        }

    monkeypatch.setattr(mounted_kernel_oci, "run_mounted_container", mounted)

    def replay():
        return replay_thesis_package(
            package,
            seal["root_sha256"],
            input_root=corpus,
            output=root / "out",
            target_arch=arch,
            allow_data_execution=True,
        )

    if passed:
        result = replay()
        assert result["exact_genes_parquet_match"] == (arch == "arm64")
        assert result["numerical_equivalence"]["fit"]["passed"]
    else:
        with pytest.raises(ValueError, match="ADR-16"):
            replay()
    assert called == [MOUNTED_KERNEL_IMAGES[f"linux/{arch}"]]


def test_compact_fit_runs_from_original_inputs(workspace_tmp_path, monkeypatch):
    from devbench.analysis.thesis_synthesis import ThesisSynthesisSpec
    from tests.test_tier_a_executor import _fixture, _submit

    root = workspace_tmp_path
    flow, executor, envelope = _fixture(root)
    monkeypatch.setattr(flow, "_review_basis", lambda *_: envelope["design_review"])
    token, receipt = _submit(flow, executor, envelope)
    result = flow.complete(token, receipt, verify=executor.verify)
    assert result["status"] == "succeeded", result
    spec = ThesisSynthesisSpec(
        question="Do the synthetic conditions differ?",
        expected_revision=flow.status()["revision"],
        outcome="completed",
    )
    package = root / "thesis"
    seal = write_thesis_package(
        package,
        flow,
        spec,
        open_artifact=executor.open_output,
        tier_a_executor=executor,
    )
    replay = replay_thesis_package(
        package,
        seal["root_sha256"],
        output=root / "new-fit",
        input_root=executor.training.root,
        allow_data_execution=True,
    )
    assert replay["steps"] == {"bulk-fit": receipt.outputs["result"].sha256}
    assert (root / "new-fit/fit-001/genes.parquet").is_file()
    assert replay["exact_genes_parquet_match"]
