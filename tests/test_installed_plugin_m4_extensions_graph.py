"""Installed research protocol with Studio approval and terminal readback."""

import asyncio
import hashlib
import json
import os
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from devbench.platform.plugin_jobs import digest
from devbench.platform.rna_execution_coverage import (
    ExecutorBinding,
    ReceiptReadback,
    VerifiedRun,
    committed_tier1_route,
)
from tests.test_installed_plugin_private_graph import (
    _install_configured_plugin,
    _offline_studio,
)
from tests.test_m4_3_extensions_and_release_e2e import meta_input
from tests.test_m4_multimodal_repertoire import fixture as multimodal_fixture
from tests.test_research_daemon import _admission
from tests.test_scientific_workspace_http import call

pytestmark = pytest.mark.wal


def _sources(inputs, operation):
    if operation in {"tensorqtl", "ase_wasp2", "longread_isoforms"}:
        return _genomics(inputs, operation)
    if operation == "cohort_meta":
        return {"studies": meta_input(inputs / "studies.json")}, {
            "gene_universe": "shared",
            "numerator": "case",
            "denominator": "ctrl",
        }
    if operation == "somatic_rna":
        path = inputs / "junctions.tsv"
        path.write_text(
            "donor\tevent_id\tkind\tsupporting_reads\nunit1\tfusion1\tfusions\t10\n"
        )
        paths = {"candidates": path}
        params = {"kind": "fusions", "matched_normal_present": False}
    elif operation == "soma_slice":
        from tests.test_m4_soma_and_meta_analysis import experiment

        paths = {"experiment": experiment.__wrapped__(inputs)}
        params = {"obs_value_filter": "tissue == 'lung'", "max_obs": 2, "max_vars": 3}
    else:
        integration = operation == "multimodal_integration"
        paths = multimodal_fixture(
            inputs, ("rna", "prot") if integration else ("airr",)
        )
        if not integration:
            del paths["ancestry"]
        params = (
            {"model": "totalVI", "allow_cpu": True, "max_epochs": 1}
            if integration
            else {"contrast": ["A", "B"]}
        )
    declarations = {}
    for port, path in paths.items():
        body = _admission(path)
        body["representation_class"] = (
            "count_1_raw_counts" if port.startswith("raw_") else "metadata_only"
        )
        body["input"]["file_kind"] = (
            "expression" if port.startswith("raw_") else "metadata"
        )
        if port == "mudata" and "ancestry" in paths:
            body["provenance_declaration"]["modality_ancestry_sha256"] = hashlib.sha256(
                paths["ancestry"].read_bytes()
            ).hexdigest()
        declarations[port] = body
    return declarations, params


async def _rpc(c, name, args):
    response = await c.call_tool(name, args)
    assert not response.isError, (name, response.structuredContent)
    return response.structuredContent


def _readback(receipt, kernel, image):
    rid = receipt["run_id"]
    assert (
        receipt["status"] == "completed"
        and receipt["clinical_release_allowed"] is False
    )
    assert kernel["version"] == "1"
    identity = receipt["worker_execution"]
    assert identity["oci_image_digest"] == image and identity["producer_step_id"] == rid
    return ReceiptReadback(
        receipt["session_id"],
        receipt["plan_id"],
        receipt["plan_sha256"],
        identity["producer_step_id"],
        identity["attempt_id"],
        identity["accepted_record_id"],
        kernel["kernel_id"],
        image.removeprefix("sha256:"),
        identity["executor_contract_sha256"],
        digest(receipt),
        tuple(
            sorted((v["artifact_id"], v["sha256"]) for v in receipt["outputs"].values())
        ),
        worker_request_sha256=identity["request_sha256"],
    )


@pytest.mark.parametrize(
    "operation",
    [
        "cohort_meta",
        "tensorqtl",
        "ase_wasp2",
        "longread_isoforms",
        "somatic_rna",
        "soma_slice",
        "repertoire_expansion",
        "multimodal_integration",
    ],
)
def test_installed_m4_worker_receipt(request, workspace_tmp_path, operation):
    exercise_installed(request, workspace_tmp_path, operation, _sources)


def exercise_installed(request, workspace_tmp_path, operation, source_factory):
    from devbench.mcp.registry import catalog
    from scripts.verify_rna_execution_release import release_image_defaults

    default = release_image_defaults(Path(__file__).resolve().parents[1]).get(operation)
    if default is None or default[0] in os.environ:
        return _exercise_installed(
            request, workspace_tmp_path, operation, source_factory
        )
    variable, image = default
    os.environ[variable] = image
    catalog.cache_clear()
    try:
        return _exercise_installed(
            request, workspace_tmp_path, operation, source_factory
        )
    finally:
        del os.environ[variable]
        catalog.cache_clear()


def _exercise_installed(request, workspace_tmp_path, operation, source_factory):
    import subprocess
    from platform import machine

    from devbench.mcp.registry import _platform, catalog

    inputs = workspace_tmp_path / "inputs"
    inputs.mkdir()
    workspace = workspace_tmp_path / "workspace"
    workspace.mkdir()
    declarations, frozen_params = source_factory(inputs, operation)
    arch = "arm64" if machine() in {"aarch64", "arm64"} else "amd64"
    eligible = catalog()[operation].images
    if frozen_params.get("kind") == "inferred_cnvs":
        eligible = {img for img in eligible if _platform(img) == "linux/amd64"}
    images = sorted(
        eligible,
        key=lambda img: (_platform(img) != "linux/" + arch, img),
    )
    image = next(
        (
            img
            for img in images
            if subprocess.run(
                ["docker", "image", "inspect", img],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        ),
        None,
    )
    assert image is not None, f"installed image missing for {operation}"
    multi = operation in {
        "rna_decoupler_consensus",
        "network_regulon_enrichment",
        "network_motif_enrichment",
    }
    settings, manifest = _install_configured_plugin(
        workspace_tmp_path,
        inputs,
        workspace,
        protocol="research",
        image_id=None if multi else image,
    )

    async def exercise(port):
        async with (
            stdio_client(StdioServerParameters(**settings)) as (r, w),
            ClientSession(r, w) as c,
        ):
            await c.initialize()
            assert len((await c.list_tools()).tools) == 13
            sid = None
            bound = {}
            formats = []
            for name, body in declarations.items():
                if sid:
                    body["session_id"] = sid
                registration = await _rpc(c, "register_investigation_input", body)
                sid = registration["session_id"]
                ref = registration["artifact"]
                bound[name] = {k: ref[k] for k in ("artifact_id", "sha256")}
                formats.append(ref["format"])
            params = dict(frozen_params)
            if multi:
                params, bound = await network_inputs(
                    c, port, sid, operation, params, bound
                )
            resource = params.get("resources", {})
            override = (
                {
                    "cpus": resource["cpu"],
                    "memory_mb": resource["memory_mb"],
                    "timeout_sec": resource["timeout_seconds"],
                }
                if operation.startswith("nfcore_")
                else {"memory_mb": 4096}
            )
            kernel = {"kernel_id": operation, "version": "1", "parameters": params}
            plan = await _rpc(
                c,
                "freeze_analysis_plan",
                {
                    "session_id": sid,
                    "branch_id": "primary",
                    "plan_kind": "tier1_kernel",
                    "objective": "Verify a synthetic research analysis",
                    "epistemic_purpose": "exploratory",
                    "kernel": kernel,
                    "input_bindings": bound,
                    "resource_override": override,
                },
            )
            assert plan["runtime_pin"]["oci_image_digest"] == image
            keys = {k: plan[k] for k in ("session_id", "plan_id", "plan_sha256")}
            status, raw, _ = call(
                port, "/api/approve", origin=f"http://127.0.0.1:{port}", body=keys
            )
            assert status == 201, raw
            launched = await _rpc(c, "submit_reviewed_run", keys)
            run = {"session_id": sid, "run_id": launched["run_id"]}
            async with asyncio.timeout(override.get("timeout_sec", 240) + 60):
                while (await _rpc(c, "get_run_status", run))["status"] in {
                    "queued",
                    "running",
                }:
                    await asyncio.sleep(0.2)
            receipt = await _rpc(c, "get_run_receipt", run)
            graph = _readback(receipt, kernel, image)
            status, reply, _ = call(
                port, f"/api/scientific/research/{sid}/runs/{run['run_id']}"
            )
            assert status == 200, reply[:200]
            projection = json.loads(reply)
            studio = _readback(
                projection["receipt"],
                projection["kernel"],
                projection["runtime_pin"]["oci_image_digest"],
            )
            assert studio == graph
            if operation == "longread_isoforms":
                await _check_archive_alias(c, workspace, inputs, sid, receipt)
            gate = request.config.pluginmanager.getplugin("devharness-rna-release")
            if gate:
                binding = ExecutorBinding(
                    committed_tier1_route(operation, parameters=params),
                    operation,
                    "1",
                    graph.runtime_sha256,
                    graph.executor_sha256,
                    tuple(formats),
                )
                from devbench.mcp.registry_m4_extensions import NAMES
                from devbench.platform.plugin_jobs import JobStore, canonical
                from devbench.platform.rna_execution_coverage import VariantEvidence

                extra = None
                if operation in NAMES:
                    jobs = JobStore(workspace)
                    ref = receipt["outputs"]["result"]
                    frozen = jobs.plan(sid, plan["plan_id"])
                    actual = jobs.authority.daemon_read(
                        lambda db: db.execute(
                            "SELECT path FROM mcp_artifacts "
                            "WHERE session_id=? AND artifact_id=?",
                            (sid, ref["artifact_id"]),
                        ).fetchone()
                    )
                    extra = VariantEvidence(
                        canonical(frozen),
                        ref["artifact_id"],
                        Path(actual[0]).read_bytes(),
                    )
                gate.record(
                    binding,
                    VerifiedRun(
                        binding,
                        hashlib.sha256(Path(manifest).read_bytes()).hexdigest(),
                        digest(bound),
                        plan["plan_sha256"],
                        hashlib.sha256(raw).hexdigest(),
                        graph,
                        studio,
                        "synthetic",
                        variant_evidence=extra,
                    ),
                )

    import subprocess

    from devbench.daemon import ipc

    subprocess.run(
        [
            settings["command"],
            "-I",
            "-B",
            "-m",
            "devbench.platform.cli",
            "daemon",
            "start",
            "--input-root",
            str(inputs),
            "--workspace",
            str(workspace),
            *(["--mounted-image-id", image] if not multi else []),
            "--offline-only",
        ],
        check=True,
        capture_output=True,
        timeout=90,
    )
    try:
        with _offline_studio(settings, inputs, workspace) as port:
            asyncio.run(exercise(port))
    finally:
        ipc.stop_daemon(workspace)


def _genomics(inputs, operation, *, single_cell=False):
    import subprocess

    from devbench.engine.m4_images import EXTENSION_ARM
    from tests.test_adr36_eqtl_ase_somatic import _cohort_data, ase_fixture
    from tests.test_m4_longread_isoforms import synthetic_long_reads

    if operation == "tensorqtl":
        paths, _, _, _ = _cohort_data(inputs)
        params = {"mode": "cis", "nperm": 100}
    elif operation == "ase_wasp2":

        def generate(args):
            mounted = [str(x).replace(str(inputs), "/inputs") for x in args]
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--user",
                    f"{os.getuid()}:{os.getgid()}",
                    "--mount",
                    f"type=bind,src={inputs},dst=/inputs",
                    "--entrypoint",
                    "STAR",
                    EXTENSION_ARM,
                    *mounted,
                ],
                check=True,
            )

        paths, _ = ase_fixture(inputs, generate, single_cell=single_cell)
        params = {"donor": "D0", "assay": "single_cell" if single_cell else "bulk"}
    else:
        paths = synthetic_long_reads(inputs)
        params = {"engine": "bambu", "data_type": "pacbio_ccs"}
    bodies = {}
    for port, path in paths.items():
        body = _admission(path)
        raw = port in {"reads_bam", "rna_bams", "read1", "read2"}
        body["representation_class"] = (
            "raw_reads_or_droplets" if raw else "reference_only"
        )
        body["input"]["file_kind"] = "expression" if raw else "reference"
        bodies[port] = body
    return bodies, params


@pytest.mark.parametrize(
    ("operation", "method"),
    [("longread_isoforms", "isoquant"), ("multimodal_integration", "MultiVI")],
)
def test_installed_alternative_method(request, workspace_tmp_path, operation, method):
    def select(root, name):
        if method == "isoquant":
            inputs, params = _genomics(root, name)
            return inputs, {**params, "engine": "isoquant"}
        files = multimodal_fixture(root, ("rna", "atac"))
        inputs = {}
        for port, path in files.items():
            body = _admission(path)
            body["input"]["file_kind"] = (
                "expression" if port.startswith("raw_") else "metadata"
            )
            body["representation_class"] = (
                "count_1_raw_counts" if port.startswith("raw_") else "metadata_only"
            )
            inputs[port] = body
        inputs["mudata"]["provenance_declaration"]["modality_ancestry_sha256"] = (
            hashlib.sha256(files["ancestry"].read_bytes()).hexdigest()
        )
        return inputs, {"model": "MultiVI", "allow_cpu": True, "max_epochs": 1}

    exercise_installed(request, workspace_tmp_path, operation, select)


async def network_inputs(c, port, sid, name, params, bound):
    before = await _rpc(
        c,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "plan_kind": "tier1_kernel",
            "objective": "Fit the synthetic source contrast",
            "epistemic_purpose": "exploratory",
            "kernel": {
                "kernel_id": "bulk_continuous_contrast",
                "version": "1",
                "parameters": params,
            },
            "input_bindings": {key: bound[key] for key in ("expression", "metadata")},
        },
    )
    keys = {k: before[k] for k in ("session_id", "plan_id", "plan_sha256")}
    status, _, _ = call(
        port, "/api/approve", origin=f"http://127.0.0.1:{port}", body=keys
    )
    assert status == 201
    run = await _rpc(c, "submit_reviewed_run", keys)
    key = {"session_id": sid, "run_id": run["run_id"]}
    async with asyncio.timeout(300):
        while (await _rpc(c, "get_run_status", key))["status"] in {"queued", "running"}:
            await asyncio.sleep(0.25)
    receipt = await _rpc(c, "get_run_receipt", key)
    assert receipt["status"] == "completed", receipt
    stats = {k: receipt["outputs"]["statistics"][k] for k in ("artifact_id", "sha256")}
    params = (
        {"min_targets": 3}
        if name == "rna_decoupler_consensus"
        else {"tested_step_id": key["run_id"], "foreground_q_max": 0.05}
    )
    return params, {"statistics": stats, "reference": bound["reference"]}


@pytest.mark.parametrize(
    ("operation", "variant"),
    [
        ("tensorqtl", "bulk.trans"),
        ("tensorqtl", "donor_pseudobulk.trans"),
        ("tensorqtl", "donor_pseudobulk.cis"),
        ("ase_wasp2", "bulk.wasp2"),
        ("ase_wasp2", "single_cell.star_wasp"),
        ("somatic_rna", "rna_editing"),
        ("somatic_rna", "expressed_variants"),
        ("somatic_rna", "inferred_cnvs"),
    ],
)
def test_installed_genetic_variants(request, workspace_tmp_path, operation, variant):
    def select(root, name):
        if name == "tensorqtl":
            bodies, params = _genomics(root, name)
            assay, mode = variant.split(".")
            # Both loci have cis and trans pairs in this 96-marker toy genome.
            return bodies, {**params, "assay": assay, "mode": mode, "window_bp": 3000}
        if name == "ase_wasp2":
            assay, method = variant.split(".")
            bodies, params = _genomics(root, name, single_cell=assay == "single_cell")
            return bodies, {**params, "mapping_bias_control": method}
        return _somatic_variant(root, variant)

    exercise_installed(request, workspace_tmp_path, operation, select)


def _somatic_variant(root, variant):
    import subprocess

    from devbench.engine.m4_images import EXTENSION_AMD
    from tests.test_adr36_eqtl_ase_somatic import NUMBAT_GENE_PROJECTION, numbat_fixture

    if variant == "inferred_cnvs":

        def export(dest):
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--platform",
                    "linux/amd64",
                    "--mount",
                    f"type=bind,src={root},dst=/project",
                    "--entrypoint",
                    "Rscript",
                    EXTENSION_AMD,
                    "--vanilla",
                    "-e",
                    NUMBAT_GENE_PROJECTION,
                    "/project/" + dest.name,
                ],
                check=True,
            )

        files = numbat_fixture(root, export)
    else:
        table = root / "events.tsv"
        table.write_text(
            f"donor\tevent_id\tkind\tsupporting_reads\nunit1\tevent1\t{variant}\t11\n"
        )
        files = {"candidates": table}
        if variant == "expressed_variants":
            normal = root / "normal.tsv"
            normal.write_text("donor\tsample\nunit1\tmatched1\n")
            files["matched_normal"] = normal
    bodies = {}
    for port, path in files.items():
        body = _admission(path)
        body["representation_class"] = (
            "raw_reads_or_droplets" if port == "tumor_bam" else "metadata_only"
        )
        body["input"]["file_kind"] = "expression" if port == "tumor_bam" else "metadata"
        bodies[port] = body
    return bodies, {
        "kind": variant,
        "matched_normal_present": "matched_normal" in files,
    }


async def _check_archive_alias(client, workspace, inputs, sid, receipt):
    import shutil
    from zipfile import ZipFile

    from devbench.mcp.context import m4_exploratory_ancestry
    from devbench.platform.plugin_jobs import JobStore

    jobs = JobStore(workspace)
    ref = receipt["outputs"]["products"]
    path = jobs.authority.daemon_read(
        lambda db: db.execute(
            "SELECT path FROM mcp_artifacts WHERE session_id=? AND artifact_id=?",
            (sid, ref["artifact_id"]),
        ).fetchone()[0]
    )
    alias = inputs / "models-alias.gtf"
    with (
        ZipFile(path) as archive,
        archive.open("models.gtf") as src,
        alias.open("xb") as dst,
    ):
        shutil.copyfileobj(src, dst)
    body = _admission(alias)
    body["session_id"] = sid
    body["input"]["file_kind"] = "reference"
    body["representation_class"] = "reference_only"
    registered = await _rpc(client, "register_investigation_input", body)
    roots = [
        registered["artifact"]["sha256"],
        hashlib.sha256(alias.read_bytes()).hexdigest(),
    ]
    assert jobs.authority.daemon_read(lambda db: m4_exploratory_ancestry(db, roots))
