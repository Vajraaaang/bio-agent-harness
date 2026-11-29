"""Synthetic engineering controls for upstream execution, evidence and count custody."""

import csv
import gzip

import pytest

from devbench.analysis import nfcore_upstream as api
from devbench.analysis.community_workflow import PROFILE
from devharness_core.provenance import canonical_json


def component(name, version="1.0.0"):
    return {
        "path": "/opt/tools/" + name,
        "version": version,
        "sha256_kind": "file",
        "sha256": "4" * 64,
    }


def arguments(route, base):
    workflow = api.ROUTES[route]
    version, commit = api.PINS[workflow]
    wf = {
        "name": workflow,
        "version": version,
        "commit": commit,
        "tree_root": "/opt/" + workflow,
        "tree_sha256": "a" * 64,
    }
    plugins = [
        {"id": k, **component(k, v)}
        for k, v in (
            [("nf-schema", "2.7.3"), ("nf-core-utils", "0.7.0")]
            if route == "salmon"
            else []
        )
    ]
    inv = {
        "format": "devbench.nfcore-upstream-inventory/1",
        "workflow": wf,
        "image": "example/upstream@sha256:" + "1" * 64,
        "image_id": "sha256:" + "2" * 64,
        "platform": "linux/amd64",
        "asset_manifest_sha256": "0" * 64,
        "nextflow": {
            "path": "/usr/local/bin/nextflow",
            "sha256_path": "/opt/nxf.jar",
            "version": "25.10.4" if route == "salmon" else "22.10.8",
            "sha256": "3" * 64,
        },
        "tools": {t: component(t) for t in api.TOOLS[route] | {"java"}},
        "plugins": plugins,
    }
    if route == "salmon":
        inv["tools"]["tximport"]["sha256_kind"] = "tree"
    else:
        inv["chemistry_reference"] = dict(api.TENX_V3)
    row = {"sample": "X", "fastq_1": "X_1.fq.gz", "fastq_2": "X_2.fq.gz"}
    values = {
        "fasta": b">example\nAAAA\n",
        "gtf": (
            b'example\tfixture\texon\t1\t4\t.\t+\t.\tgene_id "G"; transcript_id "T";\n'
        ),
        "X_1.fq.gz": gzip.compress(b"@test/1\nA\n+\nI\n"),
        "X_2.fq.gz": gzip.compress(b"@test/2\nT\n+\nI\n"),
    }
    if route == "salmon":
        row["strandedness"] = "reverse"
    else:
        values["barcode_whitelist"] = gzip.compress(
            b"AAAAAAAAAAAAAAAA\nAAAAAAAAAAAAAAAC\n"
        )
    if route == "alevin-fry":
        row["called_barcodes"] = "called"
        values["called"] = b"AAAAAAAAAAAAAAAC\n"
    base.mkdir(exist_ok=True)
    for key, data in values.items():
        (base / key).write_bytes(data)
    return dict(
        workflow=workflow,
        route=route,
        inventory=inv,
        samples=[row],
        resources=PROFILE,
        inputs={
            k: {"sha256": api._sha(v), "size_bytes": len(v)} for k, v in values.items()
        },
    )


def _output_files(root, route):
    if route == "salmon":
        published = root / "published/star_salmon"
        (published / "log").mkdir(parents=True)
        (published / "X").mkdir()
        table = "".join(
            n + "\t0\t0\t0\n"
            for n in ("N_unmapped", "N_multimapping", "N_noFeature", "N_ambiguous")
        )
        (published / "log/X.ReadsPerGene.out.tab").write_text(table + "G\t4\t1\t3\n")
        (published / "X/quant.sf").write_text(
            "Name\tLength\tEffectiveLength\tTPM\tNumReads\nT\t12\t9\t1000000\t2.25\n"
        )
        (published / "salmon.merged.tx2gene_augmented.tsv").write_text(
            "transcript_id\tgene_id\tgene_name\nT\tG\tGN\n"
        )
        for suffix, v in (("gene_counts", "2.25"), ("gene_lengths", "9")):
            (published / ("salmon.merged." + suffix + ".tsv")).write_text(
                "gene_id\tgene_name\tX\nG\tGN\t" + v + "\n"
            )
    elif route == "starsolo":
        for tier, bc, data in (
            ("raw", "AAAAAAAAAAAAAAAA\nAAAAAAAAAAAAAAAC\n", "1 2 2\n1 1 3\n1 2 4"),
            ("filtered", "AAAAAAAAAAAAAAAC\n", "1 1 1\n1 1 4"),
        ):
            p = root / "published/star/X/X.Solo.out/Gene" / tier
            p.mkdir(parents=True)
            for role, content in (
                (
                    "matrix.mtx",
                    "%%MatrixMarket matrix coordinate integer general\n" + data + "\n",
                ),
                ("barcodes.tsv", bc),
                ("features.tsv", "G\tGene\tGene Expression\n"),
            ):
                (p / (role + ".gz")).write_bytes(gzip.compress(content.encode()))
    else:
        base = root / "published/alevin/X_alevin_results/af_quant"
        (base / "alevin").mkdir(parents=True)
        api.worker.write_json(base / "quant.json", {"num_genes": 3, "usa_mode": True})
        (base / "alevin/quants_mat_rows.txt").write_text(
            "AAAAAAAAAAAAAAAA\nAAAAAAAAAAAAAAAC\n"
        )
        (base / "alevin/quants_mat_cols.txt").write_text("G\nG-U\nG-A\n")
        (base / "alevin/quants_mat.mtx").write_text(
            "%%MatrixMarket matrix coordinate real general\n"
            "2 3 3\n1 1 1.0\n2 2 6.0\n2 3 4.0\n"
        )


def _engine(route, argv, env, root, timeout):
    assert argv[0] == "/usr/local/bin/nextflow" and "-offline" in argv
    assert env["NXF_OFFLINE"] == "true" and timeout < PROFILE["timeout_seconds"]
    _output_files(root, route)
    patterns = {
        "salmon": [
            ("STAR_ALIGN", "STAR --quantMode TranscriptomeSAM GeneCounts"),
            ("SALMON_QUANT", "salmon quant"),
            ("TXIMETA_TXIMPORT", "Rscript tximport.r"),
        ],
        "starsolo": [
            (
                "STAR_ALIGN",
                "STAR --soloType CB_UMI_Simple --soloFeatures Gene --soloUMIlen 12 "
                "--soloCBwhitelist <(gzip -cdf 10x_V3_barcode_whitelist.txt.gz)",
            )
        ],
        "alevin-fry": [
            (
                "SIMPLEAF_QUANT",
                "gzip -dcf 10x_V3_barcode_whitelist.txt.gz "
                "> whitelist.uncompressed.txt\n"
                "simpleaf quant -c 10xv3 -u whitelist.uncompressed.txt",
            )
        ],
    }
    with (root / "trace.tsv").open("w") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(
            (
                "task_id",
                "hash",
                "workdir",
                "name",
                "status",
                "exit",
                "attempt",
                "cpus",
                "memory",
                "time",
            )
        )
        for n, (name, command) in enumerate(patterns[route], 1):
            hashed = "ab/" + f"{n:030x}"
            directory = root / "work" / hashed
            directory.mkdir(parents=True)
            (directory / ".command.sh").write_text(command + "\n")
            writer.writerow(
                (
                    n,
                    hashed[:9],
                    directory,
                    "NFCORE:" + name + " (X)",
                    "COMPLETED",
                    0,
                    1,
                    1,
                    1024**3,
                    22000,
                )
            )
    (root / "nextflow.log").write_text("Session UUID: " + env["NXF_UUID"])
    (root / "stdout.log").write_text("engineering fixture")
    (root / "stderr.log").write_text("")
    api.worker.write_json(
        root / "engine-state.json",
        {"engine_started": True, "engine_exit_code": 0, "outcome": "completed"},
    )
    return 0


def _installed_chemistry(tmp_path, monkeypatch):
    # A miniature test-only image asset stands in for the release-pinned table.
    raw = b"AAAAAAAAAAAAAAAA\nAAAAAAAAAAAAAAAC\n"
    path = tmp_path / "10x_V3_barcode_whitelist.txt.gz"
    path.write_bytes(gzip.compress(raw, mtime=0))
    monkeypatch.setattr(
        api,
        "TENX_V3",
        {
            **api.TENX_V3,
            "path": str(path),
            "sha256": api._sha(path.read_bytes()),
            "canonical_sha256": api._sha(raw),
            "barcode_count": 2,
        },
    )
    return path


def _run(tmp_path, monkeypatch, route):
    inputs = tmp_path / "inputs"
    if route != "salmon":
        _installed_chemistry(tmp_path, monkeypatch)
    args = arguments(route, inputs)
    plan = api.freeze_upstream_plan(**args)
    request = canonical_json({"plan": plan})
    request_sha = api._sha(request)
    (inputs / "request.json").write_bytes(request)
    output = tmp_path / "outputs"
    output.mkdir()
    monkeypatch.setattr(api, "ROOT", tmp_path / "runtime")
    monkeypatch.setattr(api, "_check_installation", lambda plan: None)
    monkeypatch.setattr(api.worker, "run_engine", lambda *a: _engine(route, *a))
    receipt = api.run_mounted_upstream(inputs, output, request_sha)
    return plan, output, receipt, request_sha


@pytest.mark.parametrize("route", ["salmon", "starsolo", "alevin-fry"])
def test_native_layout_to_verified_handoff(tmp_path, monkeypatch, route):
    plan, directory, receipt, request_sha = _run(tmp_path, monkeypatch, route)
    assert receipt == api.verify_upstream_outputs(
        plan, directory, request_sha256=request_sha
    )
    assert receipt["clinical_release_allowed"] is False and receipt["forensics"] == []
    if route == "salmon":
        custody = receipt["custody"]
        assert (
            custody["contains_fractional_counts"] and not custody["count1_admissible"]
        )
        assert (
            custody["R1"]["direct_counts"]["count1_admissible"]
            and custody["R1"]["direct_counts"]["length_offset"] is None
        )
        assert (directory / "raw-counts.tsv").read_text() == "gene_id\tX\nG\t3\n"
        assert (directory / "counts.tsv").read_text().endswith("2.25\n")
        assert (directory / "effective-lengths.tsv").read_text().endswith("9\n")
    else:
        cap = receipt["custody"]["captures"][0]
        assert (
            cap["raw_droplets"] == 2
            and cap["filtered_cells"] == 1
            and cap["count1_admissible"]
        )
        assert (directory / "X.R1.matrix.mtx").read_text().endswith("1 1 4\n")


@pytest.mark.parametrize(
    "route,filename,before,after",
    [
        ("salmon", "raw-counts.tsv", b"G\t3", b"G\t1"),
        ("salmon", "effective-lengths.tsv", b"G\tGN\t9", b"G\tGN\t0"),
        ("salmon", "effective-lengths.tsv", b"G\tGN\t9", b"F\tGN\t9"),
        ("salmon", "counts.tsv", b"2.25", b"2"),
        ("starsolo", "X.R1.matrix.mtx", b"1 1 4", b"1 1 3"),
        ("alevin-fry", "X.called.tsv", b"AAAAAAAAAAAAAAAC", b"AAAAAAAAAAAAAAAA"),
        ("alevin-fry", "command.1.sh", b"-u whitelist", b"-e whitelist"),
        (
            "starsolo",
            "local.config",
            b"executor = 'local'",
            b"executor = 'slurm'",
        ),
        ("salmon", "trace.tsv", b"COMPLETED", b"FAILED"),
        ("salmon", "command.1.sh", b"GeneCounts", b"Other"),
        ("starsolo", "nextflow.log", b"Session UUID:", b"session:"),
    ],
)
def test_tampered_handoff_refuses(
    tmp_path, monkeypatch, route, filename, before, after
):
    plan, output, _, sid = _run(tmp_path, monkeypatch, route)
    raw = (output / filename).read_bytes()
    new = raw.replace(before, after)
    assert new != raw
    (output / filename).write_bytes(new)
    with pytest.raises(ValueError):
        api.verify_upstream_outputs(plan, output, request_sha256=sid)


@pytest.mark.parametrize(
    "drift", ["commit", "release", "tool", "plugin", "image", "mate", "budget", "route"]
)
def test_plan_admission(tmp_path, drift):
    args = arguments("salmon", tmp_path)
    if drift == "commit":
        args["inventory"]["workflow"]["commit"] = "b" * 40
    if drift == "release":
        args["inventory"]["workflow"]["version"] = "3.27.0"
    if drift == "tool":
        del args["inventory"]["tools"]["tximport"]
    if drift == "plugin":
        args["inventory"]["plugins"].pop()
    if drift == "image":
        args["inventory"]["image"] = "example/image:latest"
    if drift == "mate":
        args["samples"][0]["fastq_2"] = "X_1.fq.gz"
    if drift == "budget":
        args["resources"] = {**PROFILE, "max_retries": 1}
    if drift == "route":
        args["route"] = "starsolo"
    with pytest.raises(ValueError):
        api.freeze_upstream_plan(**args)


def test_source_digest_refusal_before_installation_or_engine(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"
    args = arguments("salmon", inputs)
    plan = api.freeze_upstream_plan(**args)
    raw = canonical_json({"plan": plan})
    (inputs / "request.json").write_bytes(raw)
    (inputs / "gtf").write_text("mismatch")
    output = tmp_path / "outputs"
    output.mkdir()
    monkeypatch.setattr(
        api, "_check_installation", lambda *a: pytest.fail("installation reached")
    )
    with pytest.raises(ValueError, match="input bytes"):
        api.run_mounted_upstream(inputs, output, api._sha(raw))
    assert not list(output.iterdir())


@pytest.mark.parametrize(
    "method,tool,raw,status",
    [
        ("verifybamid2", "VerifyBamID", "FREEMIX\n0.12\n", "conflict_halted"),
        (
            "qtltools_mbv",
            "QTLtools",
            "A 0 0 0 30 20 30 20 0\nB 0 0 0 30 20 0 0 0\n",
            "passed",
        ),
    ],
)
def test_optional_native_forensic_report_is_bound_and_reparsed(
    tmp_path, monkeypatch, method, tool, raw, status
):
    from devbench.core.donor_forensics import GENETIC_PORTS

    args = arguments("salmon", tmp_path / "inputs")
    # A small executable fixture exercises actual argv, independent raw report
    # parsing, and executable identity. It does not measure the named programs.
    exe = tmp_path / tool
    outname = "out.selfSM" if method == "verifybamid2" else "out"
    exe.write_text("#!/bin/sh\ncat > " + outname + " <<'END'\n" + raw + "END\n")
    exe.chmod(0o755)
    args["inventory"]["tools"][tool] = {
        **component(tool),
        "path": str(exe),
        "sha256": api._sha(exe.read_bytes()),
    }
    roles = {}
    for port in GENETIC_PORTS[method]:
        name = "genetic_" + port
        data = (port + " engineering fixture\n").encode()
        (tmp_path / "inputs" / name).write_bytes(data)
        args["inputs"][name] = {"size_bytes": len(data), "sha256": api._sha(data)}
        roles[port] = name
    args["samples"][0]["forensics"] = {method: {"inputs": roles, "expected_donor": "A"}}
    plan = api.freeze_upstream_plan(**args)
    output = tmp_path / "outputs"
    output.mkdir()
    root = tmp_path / "scratch"
    root.mkdir()
    monkeypatch.setattr(api, "ROOT", root)
    paths = {name: tmp_path / "inputs" / name for name in plan["inputs"]}
    api._forensics(plan, output, paths, [1 << 20])
    (findings,) = api._genetic_evidence(plan, output, 1 << 20)
    assert findings["result"]["status"] == status
    assert findings["report_sha256"] == api._sha(raw.encode())
    (output / ("X." + method + ".tsv")).write_text(raw + "\n")
    with pytest.raises(ValueError, match="Forensic receipt"):
        api._genetic_evidence(plan, output, 1 << 20)


def test_installation_rechecks_actual_workflow_and_tool_bytes(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"
    installed = tmp_path / "assets"
    installed.mkdir()
    _installed_chemistry(installed, monkeypatch)
    args = arguments("starsolo", inputs)
    inv = args["inventory"]
    monkeypatch.setattr(api, "INSTALL", installed)
    wf = installed / "scrnaseq"
    wf.mkdir()
    (wf / "main.nf").write_text("// engineering fixture")
    inv["workflow"].update(
        tree_root=str(wf),
        tree_sha256=api.worker.digest(
            {"main.nf": api._sha((wf / "main.nf").read_bytes())}
        ),
    )
    launcher = installed / "nextflow"
    launcher.write_text("fixture launcher")
    inv["nextflow"].update(
        path=str(launcher),
        sha256_path=str(launcher),
        sha256=api._sha(launcher.read_bytes()),
    )
    for name, record in inv["tools"].items():
        file = installed / name
        file.write_text("fixture " + name)
        file.chmod(0o755)
        record.update(path=str(file), sha256=api._sha(file.read_bytes()))
    assets = {
        str(p): api._sha(p.read_bytes()) for p in installed.rglob("*") if p.is_file()
    }
    manifest = installed / "asset-manifest.json"
    manifest.write_bytes(canonical_json(assets))
    inv["asset_manifest_sha256"] = api._sha(manifest.read_bytes())
    (installed / "admission.json").write_bytes(
        canonical_json({k: v for k, v in inv.items() if k not in {"image", "image_id"}})
    )
    api._check_installation(args)
    (wf / "main.nf").write_text("changed after admission")
    with pytest.raises(ValueError, match="Installed asset drift"):
        api._check_installation(args)


@pytest.mark.parametrize("route", ["starsolo", "alevin-fry"])
def test_sc_inputs_require_actual_installed_chemistry_and_canonical_bytes(
    tmp_path, monkeypatch, route
):
    installed = _installed_chemistry(tmp_path, monkeypatch)
    inputs = tmp_path / "inputs"
    args = arguments(route, inputs)
    paths = {k: inputs / k for k in args["inputs"]}
    full = gzip.decompress(installed.read_bytes()).splitlines()
    paths["barcode_whitelist"].write_bytes(
        gzip.compress(b"\r\n".join(reversed(full)).lower() + b"\r\n", mtime=123)
    )
    seen = api._chemistry_binding(args, paths)
    assert seen["input_canonical_sha256"] == api.TENX_V3["canonical_sha256"]
    paths["barcode_whitelist"].write_bytes(gzip.compress(full[0] + b"\n", mtime=987))
    supplied = paths["barcode_whitelist"].read_bytes()
    args["inputs"]["barcode_whitelist"] = {
        "sha256": api._sha(supplied),
        "size_bytes": len(supplied),
    }
    plan = api.freeze_upstream_plan(**args)
    with pytest.raises(ValueError, match="complete installed"):
        api._chemistry_binding(plan, paths)
    # A matching peer-supplied reference hash cannot replace image-owned authority.
    args["inventory"]["chemistry_reference"] = {
        **api.TENX_V3,
        "sha256": api._sha(supplied),
    }
    with pytest.raises(ValueError, match="Pinned release"):
        api.freeze_upstream_plan(**args)
    installed.write_bytes(supplied)
    with pytest.raises(ValueError, match="reference drift"):
        api._chemistry_binding(plan, paths)


def test_called_roles_cannot_alias_chemistry_or_other_captures(tmp_path, monkeypatch):
    installed = _installed_chemistry(tmp_path, monkeypatch)
    path = tmp_path / "inputs"
    args = arguments("alevin-fry", path)
    args["samples"][0]["called_barcodes"] = "barcode_whitelist"
    with pytest.raises(ValueError, match="roles cannot alias"):
        api.freeze_upstream_plan(**args)
    args["samples"][0]["called_barcodes"] = "called"
    paths = {k: path / k for k in args["inputs"]}
    (path / "called").write_bytes(
        gzip.compress(gzip.decompress(installed.read_bytes()).lower(), mtime=89)
    )
    with pytest.raises(ValueError, match="content aliases"):
        api._chemistry_binding(args, paths)
    args["samples"].append(
        {
            **args["samples"][0],
            "sample": "Y",
            "fastq_1": "Y1.fq.gz",
            "fastq_2": "Y2.fq.gz",
        }
    )
    with pytest.raises(ValueError, match="roles cannot alias"):
        api.freeze_upstream_plan(**args)
    args["samples"][1]["called_barcodes"] = "second"
    paths["second"] = path / "second"
    calls = b"AAAAAAAAAAAAAAAC\n"
    (path / "called").write_bytes(calls)
    (path / "second").write_bytes(gzip.compress(calls.lower(), mtime=45))
    with pytest.raises(ValueError, match="content aliases"):
        api._chemistry_binding(args, paths)


@pytest.mark.parametrize("route", ["starsolo", "alevin-fry"])
def test_filtered_only_axis_cannot_be_published_as_raw(tmp_path, monkeypatch, route):
    _, out, receipt, _ = _run(tmp_path, monkeypatch, route)
    capture = receipt["custody"]["captures"][0]
    assert capture["uncalled_barcodes_with_umis"] == 1
    assert capture["empty_droplets_verified"] is False
    for name in ("matrix.mtx", "features.tsv", "barcodes.tsv"):
        (out / ("X.R0." + name)).write_bytes((out / ("X.R1." + name)).read_bytes())
    with pytest.raises(ValueError, match="unfiltered background unavailable"):
        api._capture_summary({"sample": "X"}, out, PROFILE["max_output_bytes"])


def test_repacked_fastq_cannot_supply_two_distinct_mates(tmp_path):
    args = arguments("starsolo", tmp_path)
    paths = {k: tmp_path / k for k in args["inputs"]}
    paths["X_2.fq.gz"].write_bytes(
        gzip.compress(gzip.decompress(paths["X_1.fq.gz"].read_bytes()), mtime=1)
    )
    with pytest.raises(ValueError, match="Reused uncompressed FASTQ"):
        api._check_distinct_read_streams(args, paths)


def test_unused_chemistry_barcode_is_not_a_verified_empty_droplet(
    tmp_path, monkeypatch
):
    plan, out, _, _ = _run(tmp_path, monkeypatch, "starsolo")
    raw = out / "X.R0.matrix.mtx"
    raw.write_text(raw.read_text().replace("1 1 3\n", "1 1 0\n"))
    cap = api._capture_summary(plan["samples"][0], out, PROFILE["max_output_bytes"])
    assert cap["raw_droplets"] == 2 and cap["filtered_cells"] == 1
    assert cap["uncalled_barcodes_with_umis"] == 0
    assert cap["empty_droplets_verified"] is False


def test_full_star_axis_gzip_preserves_order_counts_and_capture(tmp_path, monkeypatch):
    import anndata as ad

    from devbench.mcp.registry_m4_bulk import _publish_upstream

    plan, output, _, sha = _run(tmp_path, monkeypatch, "starsolo")
    raw = output / "X.R0.barcodes.tsv"
    packed = raw.with_suffix(".tsv.gz")
    packed.write_bytes(gzip.compress(raw.read_bytes()))
    raw.unlink()
    receipt = api._summary(plan, output, sha)
    summary = receipt["custody"]["captures"][0]
    assert summary["raw_axis_uncompressed_sha256"] == api.TENX_V3["canonical_sha256"]
    assert summary["raw_axis_uncompressed_bytes"] == 34
    api.worker.write_json(output / "summary.json", receipt)
    vault = tmp_path / "published_capture"
    vault.mkdir()
    files = _publish_upstream(plan, output, sha, vault)
    capture = ad.read_h5ad(files["capture_0_R0"]["path"])
    assert capture.shape == (2, 1)
    assert capture.obs_names.tolist() == ["AAAAAAAAAAAAAAAA", "AAAAAAAAAAAAAAAC"]
    assert capture.obs.capture_id.tolist() == ["X", "X"]
    assert capture.X.toarray().tolist() == [[3], [4]]


@pytest.mark.parametrize(
    "attack", ["order", "extra_bytes", "filtered_umi", "duplicate_encoding"]
)
def test_full_star_axis_rejects_corrupt_custody(tmp_path, monkeypatch, attack):
    _, output, _, _ = _run(tmp_path, monkeypatch, "starsolo")
    raw = output / "X.R0.barcodes.tsv"
    data = raw.read_bytes()
    if attack == "order":
        data = b"".join(reversed(data.splitlines(keepends=True)))
    if attack == "extra_bytes":
        data += b"A" * 1000000
    raw.with_suffix(".tsv.gz").write_bytes(gzip.compress(data))
    if attack != "duplicate_encoding":
        raw.unlink()
    if attack == "filtered_umi":
        matrix = output / "X.R1.matrix.mtx"
        matrix.write_bytes(matrix.read_bytes().replace(b"1 1 4", b"1 1 5"))
    with pytest.raises(ValueError, match="barcode|Filtered UMI"):
        api._capture_summary({"sample": "X"}, output, PROFILE["max_output_bytes"])
