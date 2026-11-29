"""Offline, single-image upstream nf-core execution and R0/R1 evidence admission.

Only the daemon dispatches a worker. The worker receives a hash-bound request.json
and independent, read-only files whose logical names are fixed by the plan.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import math
import os
import re
import shutil
import subprocess
from contextlib import nullcontext, suppress
from copy import deepcopy
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from devbench.core._files import (
    _open_bounded,
    hash_bounded_file,
    read_bounded_file,
    read_bounded_json,
)
from devharness_core.provenance import canonical_json

from . import community_worker as worker

PINS = {
    "nf-core/rnaseq": ("3.28.0", "f24c6c0e9469d04975d87c3a8bf9020800978782"),
    "nf-core/scrnaseq": ("2.2.0", "c6ec2175a8f5d593c00136835c45c6291821fe11"),
}
# Exact file distributed at the scrnaseq release commit in PINS.
TENX_V3 = {
    "protocol": "10XV3",
    "path": "/opt/nf-core/scrnaseq/assets/whitelist/10x_V3_barcode_whitelist.txt.gz",
    "sha256": "6f5c08bd6c0c63e7cd4f62bc5ec47024baaf6b230524f313799b9f5431df7b37",
    "canonical_sha256": (
        "843a6f7038db8cb3c06f3dc21cc69d04139ffa10689780518d7a9e42dc2e819b"
    ),
    "barcode_count": 6_794_880,
}
BARCODE = re.compile(rb"[ACGT]{16}")

ROUTES = {
    "salmon": "nf-core/rnaseq",
    **dict.fromkeys(("starsolo", "alevin-fry"), "nf-core/scrnaseq"),
}
TOOLS = {
    "salmon": {"salmon", "STAR", "R", "Rscript", "tximport"},
    "starsolo": {"STAR"},
    "alevin-fry": {"salmon", "simpleaf", "alevin-fry"},
}
FORENSIC_TOOLS = {"verifybamid2": "VerifyBamID", "qtltools_mbv": "QTLtools"}
SHA = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
ROOT = Path("/tmp/community")
INSTALL = Path("/opt/devbench")
MAX_READ = 16 << 30
MAX_ROWS = 1_000_000
GENERIC_FILES = {
    "invocation.json",
    "trace.tsv",
    "nextflow.log",
    "engine-state.json",
    "params.json",
    "local.config",
    "samples.csv",
    "stdout.log",
    "stderr.log",
}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _component(item):
    if not (
        isinstance(item, dict)
        and re.fullmatch(
            r"[0-9]+(?:\.[0-9]+){1,3}[a-z]?(?:[-+][\w.]+)?", item["version"]
        )
        and SHA.fullmatch(item["sha256"])
        and item["sha256_kind"] in {"tree", "file"}
        and re.fullmatch(r"/(?:[\w.+-]+/)*[\w.+-]+", item["path"])
        and not {".", ".."} & set(Path(item["path"]).parts)
    ):
        raise ValueError("A pinned installed component is required")


def _inventory(inv, workflow, route):
    keys = {
        "format",
        "workflow",
        "nextflow",
        "image",
        "image_id",
        "tools",
        "plugins",
        "platform",
        "asset_manifest_sha256",
    }
    if route != "salmon":
        keys.add("chemistry_reference")
        if inv.get("chemistry_reference") != TENX_V3:
            raise ValueError("Pinned release 10XV3 chemistry reference required")
    if set(inv) != keys or inv["format"] != "devbench.nfcore-upstream-inventory/1":
        raise ValueError("Unknown upstream inventory format")
    upstream = inv["workflow"]
    name = workflow.split("/")[1]
    if (
        set(upstream) != {"name", "version", "commit", "tree_root", "tree_sha256"}
        or (upstream["version"], upstream["commit"]) != PINS[workflow]
        or upstream["name"] != workflow
        or upstream["tree_root"] != "/opt/nf-core/" + name
        or not SHA.fullmatch(upstream["tree_sha256"])
    ):
        raise ValueError("Pinned upstream workflow source required")
    engine = inv["nextflow"]
    if (
        inv["platform"] not in {"linux/amd64", "linux/arm64"}
        or not re.fullmatch(r"[A-Za-z0-9._/:-]+@sha256:[a-f0-9]{64}", inv["image"])
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", inv["image_id"])
        or not SHA.fullmatch(inv["asset_manifest_sha256"])
        or engine["path"] != "/usr/local/bin/nextflow"
        or not Path(engine["sha256_path"]).is_absolute()
        or not SHA.fullmatch(engine["sha256"])
        or engine["version"] != ("25.10.4" if route == "salmon" else "22.10.8")
    ):
        raise ValueError("Pinned image, Nextflow and installed assets required")
    required_plugins = (
        [("nf-schema", "2.7.3"), ("nf-core-utils", "0.7.0")]
        if route == "salmon"
        else []
    )
    if [(p["id"], p["version"]) for p in inv["plugins"]] != required_plugins:
        raise ValueError("Plugin inventory differs from the pinned upstream workflow")
    _check_tool_components(inv, route)


def _check_tool_components(inv, route):
    if not TOOLS[route] | {"java"} <= inv["tools"].keys() or len(inv["tools"]) > 96:
        raise ValueError("Incomplete upstream tool inventory")
    for item in [*inv["plugins"], *inv["tools"].values()]:
        _component(item)
    for name in TOOLS[route] | {"java"}:
        kind = "tree" if name == "tximport" else "file"
        if inv["tools"][name]["sha256_kind"] != kind:
            raise ValueError("Wrong installed component hash basis: " + name)


def _forensic_ports(sample, inventory):
    from devbench.core.donor_forensics import GENETIC_PORTS

    ports = set()
    for method, record in sample.get("forensics", {}).items():
        if (
            method not in FORENSIC_TOOLS
            or FORENSIC_TOOLS[method] not in inventory["tools"]
        ):
            raise ValueError("Requested forensic tool must be pinned")
        if (
            set(record) != {"expected_donor", "inputs"}
            or not NAME.fullmatch(record["expected_donor"])
            or set(record["inputs"]) != GENETIC_PORTS[method]
            or len(set(record["inputs"].values())) != len(record["inputs"])
        ):
            raise ValueError("Exact forensic input and donor bindings required")
        ports.update(record["inputs"].values())
    return ports


def _required_columns(row, route, inventory, required):
    columns = {"sample", "fastq_1", "fastq_2"}
    if route == "salmon":
        columns.add("strandedness")
        if row.get("strandedness") not in {"forward", "reverse", "unstranded"}:
            raise ValueError("Explicit reviewed strandedness required")
        if "forensics" in row:
            columns.add("forensics")
            required.update(_forensic_ports(row, inventory))
    if route == "alevin-fry":
        columns.add("called_barcodes")
        if row.get("called_barcodes") in required:
            raise ValueError(
                "Called barcode input roles cannot alias chemistry or other captures"
            )
        required.add(row.get("called_barcodes"))
    return columns


def _sample_ports(samples, route, inventory):
    required = (
        {"fasta", "gtf"} if route == "salmon" else {"fasta", "gtf", "barcode_whitelist"}
    )
    axes, reads = set(), set()
    if not isinstance(samples, list) or not 1 <= len(samples) <= 64:
        raise ValueError("A bounded sample axis is required")
    for row in samples:
        columns = _required_columns(row, route, inventory, required)
        if (
            set(row) != columns
            or not NAME.fullmatch(row["sample"])
            or row["sample"] in axes
        ):
            raise ValueError("Unique sample axis and explicit sample roles required")
        axes.add(row["sample"])
        for mate in ("fastq_1", "fastq_2"):
            role = row[mate]
            if role in reads or not role.endswith((".fq.gz", ".fastq.gz")):
                raise ValueError("Unique gzip FASTQ mounts required for each mate")
            reads.add(role)
    if reads & required:
        raise ValueError("Read and reference roles overlap")
    return reads | required


def freeze_upstream_plan(*, workflow, route, inventory, inputs, samples, resources):
    """Freeze exact releases, image, inputs, paired libraries, route and limits."""
    from .community_workflow import _resources

    if workflow not in PINS or ROUTES.get(route) != workflow:
        raise ValueError("Unsupported upstream workflow or route")
    _inventory(inventory, workflow, route)
    if set(inputs) != _sample_ports(samples, route, inventory):
        raise ValueError("Mounted read, reference or forensic inputs differ from plan")
    for name, record in inputs.items():
        if (
            not NAME.fullmatch(name)
            or name == "request.json"
            or set(record) != {"sha256", "size_bytes"}
            or not SHA.fullmatch(record["sha256"])
            or type(record["size_bytes"]) is not int
            or not 0 < record["size_bytes"] <= MAX_READ
        ):
            raise ValueError(
                "Bounded immutable input bytes and safe input names required"
            )
    read_hashes = [
        inputs[row[mate]]["sha256"]
        for row in samples
        for mate in ("fastq_1", "fastq_2")
    ]
    if len(set(read_hashes)) != len(read_hashes):
        raise ValueError("Duplicated FASTQ bytes across read mates or libraries")
    if route != "salmon" and len({r["sha256"] for r in inputs.values()}) != len(inputs):
        raise ValueError("Single-cell input roles must bind distinct source bytes")
    record = deepcopy(
        dict(
            workflow=workflow,
            route=route,
            inventory=inventory,
            inputs=inputs,
            samples=samples,
            resources=_resources(resources),
        )
    )
    record["format"] = "devbench.nfcore-upstream-plan/1"
    return {**record, "plan_sha256": worker.digest(record)}


def _check_plan(plan):
    keys = ("workflow", "route", "inventory", "inputs", "samples", "resources")
    expected = freeze_upstream_plan(**{key: plan[key] for key in keys})
    if canonical_json(plan) != canonical_json(expected):
        raise ValueError("Frozen upstream plan digest mismatch")


def _check_sources(plan, paths):
    if paths.keys() != plan["inputs"].keys():
        raise ValueError("Upstream input set differs from frozen plan")
    for role, path in paths.items():
        record = plan["inputs"][role]
        if (
            hash_bounded_file(path, record["size_bytes"]) != record["sha256"]
            or path.stat().st_size != record["size_bytes"]
        ):
            raise ValueError("Upstream input bytes differ from frozen plan: " + role)


def _tool_environment(inv):
    dirs = list(
        dict.fromkeys(
            str(Path(item["path"]).parent)
            for name, item in sorted(inv["tools"].items())
            if item["sha256_kind"] == "file"
        )
    )
    env = {"PATH": ":".join([*dirs, "/usr/local/bin", "/usr/bin", "/bin"])}
    if "tximport" in inv["tools"]:
        env["R_LIBS_USER"] = str(Path(inv["tools"]["tximport"]["path"]).parent)
    return env


def _verify_tool_resolution(plan):
    inv = plan["inventory"]
    env = _tool_environment(inv)
    programs = (TOOLS[plan["route"]] | {"java"}) - {"tximport"}
    for name in programs:
        item = inv["tools"][name]
        binary = shutil.which(name, path=env["PATH"])
        if (
            not binary
            or item["sha256_kind"] != "file"
            or Path(binary).resolve() != Path(item["path"])
        ):
            raise ValueError(
                "Upstream executable resolution differs from inventory: " + name
            )
    if plan["route"] == "salmon":
        pkg = inv["tools"]["tximport"]
        result = subprocess.run(
            [
                inv["tools"]["Rscript"]["path"],
                "--vanilla",
                "-e",
                'cat(as.character(packageVersion("tximport")), '
                'normalizePath(find.package("tximport")), sep="\\n")',
            ],
            env={**env, "HOME": "/tmp"},
            capture_output=True,
            timeout=15,
            check=True,
        )
        if pkg["sha256_kind"] != "tree" or result.stdout.decode().splitlines() != [
            pkg["version"],
            pkg["path"],
        ]:
            raise ValueError("Actual tximport namespace differs from pinned package")


def _check_installation(plan):
    inv = plan["inventory"]
    admission = read_bounded_json(INSTALL / "admission.json", 1 << 20)
    if admission != {k: v for k, v in inv.items() if k not in {"image", "image_id"}}:
        raise ValueError("Installed admission inventory mismatch")
    manifest = INSTALL / "asset-manifest.json"
    if hash_bounded_file(manifest, 16 << 20) != inv["asset_manifest_sha256"]:
        raise ValueError("Installed asset manifest digest mismatch")
    assets = read_bounded_json(manifest, 16 << 20)
    if not isinstance(assets, dict) or not 1 <= len(assets) <= 50_000:
        raise ValueError("Bounded asset manifest required")
    for path, expected in assets.items():
        if hash_bounded_file(Path(path), 2 << 30) != expected:
            raise ValueError("Installed asset drift: " + path)
    if inv["nextflow"]["path"] not in assets:
        raise ValueError("Installed launcher missing from asset manifest")
    _check_installed_components(inv, assets, plan["route"])
    _verify_tool_resolution(plan)


def _check_installed_components(inv, assets, route):
    if route != "salmon" and assets.get(TENX_V3["path"]) != TENX_V3["sha256"]:
        raise ValueError(
            "Image asset manifest does not bind the release chemistry reference"
        )
    workflow, engine = inv["workflow"], inv["nextflow"]
    components = [
        *inv["tools"].values(),
        *inv["plugins"],
        {
            "path": workflow["tree_root"],
            "sha256_kind": "tree",
            "sha256": workflow["tree_sha256"],
        },
        {
            "path": engine["sha256_path"],
            "sha256_kind": "file",
            "sha256": engine["sha256"],
        },
    ]
    for record in components:
        prefix = record["path"].rstrip("/") + "/"
        if record["sha256_kind"] == "tree":
            entries = {
                k[len(prefix) :]: v for k, v in assets.items() if k.startswith(prefix)
            }
            actual = worker.digest(entries) if entries else None
        else:
            actual = assets.get(record["path"])
        if actual != record["sha256"]:
            raise ValueError(
                "Installed component differs from admitted inventory: " + record["path"]
            )


def _samplesheet(plan):
    cols = ["sample", "fastq_1", "fastq_2"]
    if plan["route"] == "salmon":
        cols.append("strandedness")
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=cols, lineterminator="\n")
    writer.writeheader()
    for sample in plan["samples"]:
        row = {key: sample[key] for key in cols}
        for key in ("fastq_1", "fastq_2"):
            row[key] = str(Path("/inputs") / row[key])
        writer.writerow(row)
    return stream.getvalue()


def _setup(plan, session):
    inv = plan["inventory"]
    wf = plan["workflow"].split("/")[1]
    resources = plan["resources"]
    params = {
        "input": str(ROOT / "samples.csv"),
        "outdir": str(ROOT / "published"),
        "fasta": str(ROOT / "genome.fa"),
        "gtf": str(ROOT / "genes.gtf"),
        "igenomes_ignore": True,
        "publish_dir_mode": "copy",
        "custom_config_base": str(ROOT / "offline-configs"),
    }
    if plan["route"] == "salmon":
        params.update(
            aligner="star_salmon",
            extra_star_align_args="--quantMode TranscriptomeSAM GeneCounts",
            skip_trimming=True,
            skip_qc=True,
            skip_multiqc=True,
        )
    else:
        aligner = "star" if plan["route"] == "starsolo" else "alevin"
        params.update(
            aligner=aligner,
            protocol="10XV3",
            skip_fastqc=True,
            skip_multiqc=True,
            barcode_whitelist=TENX_V3["path"],
        )
    config = worker.build_config(resources).replace(
        "/opt/nf-core/differentialabundance/", "/opt/nf-core/" + wf + "/"
    )
    plugins = " ".join(
        "id '" + p["id"] + "@" + p["version"] + "';" for p in inv["plugins"]
    )
    config = config.replace(
        "plugins { id 'nf-schema@2.5.1' }",
        "plugins { " + plugins + " }" if plugins else "",
    )
    # Nextflow 22 predates resourceLimits. The exact all-process overrides and
    # verified per-task raw trace enforce the same bounds for scrnaseq.
    if wf == "scrnaseq":
        config = "\n".join(
            line for line in config.split("\n") if "resourceLimits =" not in line
        )
    # -with-trace cannot carry raw resource fields without the controlled config.
    config = config.replace("task_id,hash,name", "task_id,hash,workdir,name")
    env = {
        **_tool_environment(inv),
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "NXF_HOME": str(ROOT / "nxf-home"),
        "NXF_PLUGINS_DIR": "/opt/nextflow/plugins",
        "NXF_OFFLINE": "true",
        "NXF_DISABLE_CHECK_LATEST": "true",
        "NXF_ANSI_LOG": "false",
        "NXF_UUID": session,
        "NXF_OPTS": "-Xmx512m",
        "NXF_TEMP": str(ROOT),
    }
    argv = [
        inv["nextflow"]["path"],
        "-C",
        str(ROOT / "local.config"),
        "-log",
        str(ROOT / "nextflow.log"),
        "run",
        inv["workflow"]["tree_root"] + "/main.nf",
        "-offline",
        "-params-file",
        str(ROOT / "params.json"),
        "-work-dir",
        str(ROOT / "work"),
    ]
    return params, config, {"argv": argv, "environment": env}


def _artifact_names(plan, output=None):
    if plan["route"] == "salmon":
        return {
            "raw-counts.tsv",
            "counts.tsv",
            "effective-lengths.tsv",
            "tx2gene.tsv",
            *(row["sample"] + ".ReadsPerGene.out.tab" for row in plan["samples"]),
            *(row["sample"] + ".quant.sf" for row in plan["samples"]),
        }
    names = set()
    for row in plan["samples"]:
        for tier in ("R0", "R1"):
            for asset in ("matrix.mtx", "features.tsv", "barcodes.tsv"):
                name = f"{row['sample']}.{tier}.{asset}"
                if (
                    output is not None
                    and plan["route"] == "starsolo"
                    and tier == "R0"
                    and asset == "barcodes.tsv"
                    and (output / (name + ".gz")).exists()
                ):
                    name += ".gz"
                names.add(name)
    return names


def _copy(source, dest, budget, *, unzip=False):
    if source.is_symlink() or not source.is_file():
        raise ValueError("Missing required upstream output: " + str(source))
    if dest.exists():
        raise ValueError("Duplicate upstream output")
    opener = gzip.open if unzip else open
    if any(parent.is_symlink() for parent in source.parents):
        raise ValueError("Upstream source traverses a symbolic link")
    with opener(source, "rb") as src, dest.open("xb") as target:
        while chunk := src.read(min(budget[0] + 1, 1 << 20)):
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise ValueError("Upstream artifacts exceed byte budget")
            target.write(chunk)


def _table(path, limit):
    with _open_bounded(path, limit) as (stream, _):
        with io.TextIOWrapper(stream, encoding="utf-8", newline="") as text:
            yield from csv.reader(text, delimiter="\t", strict=True)


def _raw_count_summary(plan, output, limit):
    from .fastq_execution import merge_star_gene_counts

    # Reconstruct the direct table from retained native bytes in a private stage.
    with TemporaryDirectory() as directory:
        stage = Path(directory).resolve()
        logs = stage / "star_salmon" / "log"
        logs.mkdir(parents=True)
        for row in plan["samples"]:
            tab = row["sample"] + ".ReadsPerGene.out.tab"
            shutil.copyfile(output / tab, logs / tab)
        merged = merge_star_gene_counts(stage, plan["samples"], stage / "direct.tsv")
    if hash_bounded_file(output / "raw-counts.tsv", limit) != merged["sha256"]:
        raise ValueError(
            "Raw counts differ from native STAR GeneCounts strand selection"
        )
    return {
        "measurement": "count_1_raw_counts",
        "path": "raw-counts.tsv",
        "sha256": merged["sha256"],
        "count1_admissible": True,
        "length_offset": None,
        "sample_axis": [row["sample"] for row in plan["samples"]],
        "features": merged["gene_count"],
        "source_method": "STAR GeneCounts",
    }


def _bulk_summary(plan, output, limit):
    reads = [
        _table(output / name, limit) for name in ("counts.tsv", "effective-lengths.tsv")
    ]
    headers: list[list[str]] = [next(reader, []) for reader in reads]
    samples = [row["sample"] for row in plan["samples"]]
    header = headers[0]
    if (
        headers[0] != headers[1]
        or header[:2] != ["gene_id", "gene_name"]
        or len(header) != 2 + len(samples)
        or set(header[2:]) != set(samples)
    ):
        raise ValueError("tximport count and effective-length sample axes mismatch")
    genes = set()
    fractional = False
    for counts, lengths in zip_longest(*reads):
        if (
            not counts
            or not lengths
            or len(counts) != len(header)
            or len(lengths) != len(header)
            or counts[:2] != lengths[:2]
            or not counts[0]
            or counts[0] in genes
        ):
            raise ValueError("tximport count and effective-length gene axes mismatch")
        genes.add(counts[0])
        values, offsets = map(float, counts[2:]), map(float, lengths[2:])
        for value, offset in zip(values, offsets, strict=True):
            if (
                not math.isfinite(value)
                or value < 0
                or not math.isfinite(offset)
                or offset <= 0
            ):
                raise ValueError(
                    "tximport requires finite counts and positive effective lengths"
                )
            fractional |= not value.is_integer()
        if len(genes) > MAX_ROWS:
            raise ValueError("tximport gene row limit exceeded")
    if not genes:
        raise ValueError("Empty tximport output")
    return {
        "R0": {
            row["sample"]: {
                mate: plan["inputs"][row[mate]]["sha256"]
                for mate in ("fastq_1", "fastq_2")
            }
            for row in plan["samples"]
        },
        "R1": {
            "direct_counts": _raw_count_summary(plan, output, limit),
            "estimated_counts_sha256": hash_bounded_file(output / "counts.tsv", limit),
            "effective_lengths_sha256": hash_bounded_file(
                output / "effective-lengths.tsv", limit
            ),
        },
        "measurement": "tximport_estimated_counts",
        "sample_axis": header[2:],
        "features": len(genes),
        "contains_fractional_counts": fractional,
        "count1_admissible": False,
        "counts_from_abundance": "no",
        "offsets": "sample_specific_effective_lengths",
        "counts_path": "counts.tsv",
        "effective_lengths_path": "effective-lengths.tsv",
    }


def _axis(path, limit):
    ids: list[str] = []
    for row in _table(path, limit):
        if not row or not row[0] or len(ids) >= MAX_ROWS:
            raise ValueError("Invalid single-cell matrix axis")
        ids.append(row[0])
    if not ids:
        raise ValueError("Empty single-cell matrix axis")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate single-cell feature or barcode")
    return ids


def _matrix(path, shape, limit):
    stream = io.StringIO(read_bounded_file(path, limit).decode())
    header = stream.readline().lower().strip().split()
    if (
        len(header) != 5
        or header[:3] != ["%%matrixmarket", "matrix", "coordinate"]
        or header[3] not in {"integer", "real"}
        or header[4] != "general"
    ):
        raise ValueError("Expected a sparse Matrix Market count matrix")
    dimensions = next((line for line in stream if not line.startswith("%")), "")
    rows, cols, nnz = map(int, dimensions.split())
    if (rows, cols) != shape or not 0 <= nnz <= MAX_ROWS:
        raise ValueError("Sparse dimensions differ from retained axes or exceed limits")
    entries: dict[tuple[int, int], int] = {}
    for line in stream:
        raw_i, raw_j, v = line.split()
        i, j = int(raw_i) - 1, int(raw_j) - 1
        # Include real-valued Matrix Market storage only for exact integral text.
        if (
            not re.fullmatch(r"\d{1,19}(?:\.0+)?", v)
            or not 0 <= i < rows
            or not 0 <= j < cols
            or (i, j) in entries
            or len(entries) >= nnz
        ):
            raise ValueError("Invalid UMI value or sparse coordinate")
        count = int(v.split(".")[0])
        if count > 2**63 - 1:
            raise ValueError("UMI count exceeds supported integer range")
        entries[i, j] = count
    if len(entries) != nnz:
        raise ValueError("Sparse entry count differs from declared dimensions")
    return entries


def _packed_barcode_chunks(path):
    """Verify exact release-ordered barcode bytes as they are consumed in blocks."""
    expected = TENX_V3["barcode_count"] * 17
    digest = hashlib.sha256()
    size = 0
    with (
        _open_bounded(path, 100_000_000) as (raw, _),
        gzip.GzipFile(fileobj=raw) as src,
    ):
        while block := src.read(min(17 * 65536, expected - size + 1)):
            size += len(block)
            if size > expected or len(block) % 17:
                raise ValueError("Invalid full chemistry barcode axis length")
            digest.update(block)
            yield block
    if size != expected or digest.hexdigest() != TENX_V3["canonical_sha256"]:
        raise ValueError("Raw barcode axis differs from the pinned uncompressed bytes")


def _raw_axis_projection(path, called, limit):
    """Map only called barcodes to sparse raw column indices."""
    packed = path.with_suffix(".tsv.gz")
    if packed.exists():
        if path.exists():
            raise ValueError("Ambiguous raw barcode encoding")
        indices = {barcode.encode(): i for i, barcode in enumerate(called)}
        raw_to_called = {}
        offset = 0
        for chunk in _packed_barcode_chunks(packed):
            for i, barcode in enumerate(chunk.splitlines(), start=offset):
                if barcode in indices:
                    raw_to_called[i] = indices[barcode]
            offset += len(chunk) // 17
        evidence = {
            "raw_axis_encoding": "gzip",
            "raw_axis_uncompressed_sha256": TENX_V3["canonical_sha256"],
            "raw_axis_uncompressed_bytes": offset * 17,
        }
        return offset, raw_to_called, evidence
    cells = _axis(path, limit)
    indices = {barcode: i for i, barcode in enumerate(called)}
    return len(cells), {i: indices[c] for i, c in enumerate(cells) if c in indices}, {}


def _capture_summary(sample, output, limit):
    raw, filtered = (sample["sample"] + "." + tier + "." for tier in ("R0", "R1"))
    genes = _axis(output / (raw + "features.tsv"), limit)
    called = _axis(output / (filtered + "barcodes.tsv"), limit)
    n_raw, positions, evidence = _raw_axis_projection(
        output / (raw + "barcodes.tsv"), called, limit
    )
    if genes != _axis(output / (filtered + "features.tsv"), limit) or len(
        positions
    ) != len(called):
        raise ValueError("Filtered capture has no exact raw feature/barcode ancestry")
    if n_raw == len(called):
        raise ValueError(
            "Raw and called barcode axes coincide; unfiltered background unavailable"
        )
    matrices = [
        _matrix(output / (prefix + "matrix.mtx"), (len(genes), n_cells), limit)
        for prefix, n_cells in ((raw, n_raw), (filtered, len(called)))
    ]
    retained = {
        (g, positions[c]): n
        for (g, c), n in matrices[0].items()
        if c in positions and n
    }
    if retained != {k: n for k, n in matrices[1].items() if n}:
        raise ValueError("Filtered UMI values differ from corresponding raw droplets")
    return {
        "sample": sample["sample"],
        **evidence,
        "features": len(genes),
        "raw_droplets": n_raw,
        "filtered_cells": len(called),
        "uncalled_barcodes_with_umis": len(
            {c for (_, c), n in matrices[0].items() if n and c not in positions}
        ),
        "empty_droplets_verified": False,
        "count1_admissible": True,
        "cell_selection": "pinned_called_barcodes"
        if "called_barcodes" in sample
        else "STARsolo",
        "raw_path_prefix": sample["sample"] + ".R0.",
        "filtered_path_prefix": sample["sample"] + ".R1.",
    }


def _write_matrix(path, shape, entries):
    with path.open("x") as stream:
        stream.write("%%MatrixMarket matrix coordinate integer general\n")
        stream.write(f"{shape[0]} {shape[1]} {len(entries)}\n")
        for (feature, cell), value in entries.items():
            stream.write(f"{feature + 1} {cell + 1} {value}\n")


def _barcode_rows(path, max_rows):
    """Decode a bounded plain or gzip list to 16-base chemistry barcode IDs."""
    with _open_bounded(path, 256 << 20) as (raw, _):
        compressed = raw.read(2) == b"\x1f\x8b"
        raw.seek(0)
        source = gzip.GzipFile(fileobj=raw) if compressed else nullcontext(raw)
        with source as stream:
            count = 0
            while line := stream.readline(64):
                barcode = line.rstrip(b"\r\n").upper()
                if count >= max_rows or not BARCODE.fullmatch(barcode):
                    raise ValueError("Invalid or over-budget chemistry barcode list")
                count += 1
                yield barcode
        if not count:
            raise ValueError("Empty chemistry barcode list")


def _barcode_identity(path, maximum):
    """Hash sorted unique IDs with LF separators, irrespective of gzip/header order."""
    digest, previous, sorted_input, count = hashlib.sha256(), b"", True, 0
    for barcode in _barcode_rows(path, maximum):
        sorted_input &= previous < barcode
        digest.update(barcode + b"\n")
        previous = barcode
        count += 1
    if not sorted_input:
        # The release reference is sorted. Only unsorted submissions need a sort.
        digest = hashlib.sha256()
        previous = b""
        for barcode in sorted(_barcode_rows(path, maximum)):
            if barcode == previous:
                raise ValueError("Duplicate chemistry or called barcode")
            digest.update(barcode + b"\n")
            previous = barcode
    return digest.hexdigest(), count


def _chemistry_binding(plan, paths):
    ref = plan["inventory"]["chemistry_reference"]
    installed = Path(ref["path"])
    if hash_bounded_file(installed, 256 << 20) != ref["sha256"]:
        raise ValueError("Installed 10XV3 chemistry reference drift")
    pinned = (ref["canonical_sha256"], ref["barcode_count"])
    if _barcode_identity(installed, pinned[1]) != pinned:
        raise ValueError("Installed chemistry reference content mismatch")
    if _barcode_identity(paths["barcode_whitelist"], pinned[1]) != pinned:
        raise ValueError(
            "Submitted whitelist differs from the complete installed 10XV3 chemistry"
        )
    seen = {pinned[0]}
    called = {}
    for sample in plan["samples"]:
        if "called_barcodes" in sample:
            role = sample["called_barcodes"]
            value, count = _barcode_identity(paths[role], pinned[1])
            if value in seen:
                raise ValueError(
                    "Called barcode content aliases chemistry or another capture"
                )
            if count > MAX_ROWS:
                raise ValueError("Called barcode input exceeds capture budget")
            seen.add(value)
            called[role] = value
    return {
        "installed_reference": ref,
        "input_whitelist_sha256": plan["inputs"]["barcode_whitelist"]["sha256"],
        "input_canonical_sha256": pinned[0],
        "called_canonical_sha256": called,
    }


def _verify_raw_barcode_membership(plan, output, limit):
    if plan["route"] == "salmon":
        return
    unknown = {
        barcode.removesuffix("-1").encode()
        for row in plan["samples"]
        if not (output / (row["sample"] + ".R0.barcodes.tsv.gz")).exists()
        for barcode in _axis(output / (row["sample"] + ".R0.barcodes.tsv"), limit)
    }
    # Compressed full axes are independently authenticated in _capture_summary.
    if not unknown:
        return
    ref = plan["inventory"]["chemistry_reference"]
    for barcode in _barcode_rows(Path(ref["path"]), ref["barcode_count"]):
        unknown.discard(barcode)
        if not unknown:
            return
    raise ValueError(
        "Raw output contains barcodes outside the installed chemistry reference"
    )


def _chemistry_evidence(plan, output, limit):
    evidence = read_bounded_json(output / "chemistry.json", limit)
    called = {
        row["called_barcodes"]: _barcode_identity(
            output / (row["sample"] + ".called.tsv"), MAX_ROWS
        )[0]
        for row in plan["samples"]
        if "called_barcodes" in row
    }
    ref = plan["inventory"]["chemistry_reference"]
    if len({ref["canonical_sha256"], *called.values()}) != len(
        called
    ) + 1 or evidence != {
        "installed_reference": ref,
        "input_whitelist_sha256": plan["inputs"]["barcode_whitelist"]["sha256"],
        "input_canonical_sha256": ref["canonical_sha256"],
        "called_canonical_sha256": called,
    }:
        raise ValueError("Retained chemistry and called-barcode evidence mismatch")
    return evidence


def _alevin_records(row, output, limit):
    sample = row["sample"]
    meta = read_bounded_json(output / (sample + ".quant.json"), limit)
    ng, usa = meta["num_genes"], meta["usa_mode"]
    if (
        type(ng) is not int
        or not 1 <= ng <= MAX_ROWS
        or type(usa) is not bool
        or (usa and ng % 3)
    ):
        raise ValueError("Invalid alevin-fry gene-channel metadata")
    labels = [
        r[0]
        for r in _table(output / (sample + ".quants_mat_cols.txt"), limit)
        if len(r) == 1
    ]
    genes = labels[: ng // 3] if usa else labels
    if len(genes) != (ng // 3 if usa else ng) or len(set(genes)) != len(genes):
        raise ValueError("Invalid alevin-fry gene axis")
    cells = _axis(output / (sample + ".quants_mat_rows.txt"), limit)
    called = [
        v.decode() for v in _barcode_rows(output / (sample + ".called.tsv"), MAX_ROWS)
    ]
    if not set(called) <= set(cells):
        raise ValueError(
            "Called alevin-fry barcodes missing from unfiltered quantification"
        )
    native = _matrix(output / (sample + ".quants_mat.mtx"), (len(cells), ng), limit)
    counts: dict[tuple[int, int], int] = {}
    for (cell, channel), value in native.items():
        # pyroe scRNA X = spliced + ambiguous. The retained native matrix preserves U.
        if usa and len(genes) <= channel < 2 * len(genes):
            continue
        key = channel % len(genes), cell
        counts[key] = counts.get(key, 0) + value
    indices = {cell: i for i, cell in enumerate(called)}
    filtered = {
        (i, indices[cells[j]]): v for (i, j), v in counts.items() if cells[j] in indices
    }
    return genes, cells, called, counts, filtered


def _transfer_alevin(row, published, paths, output, budget, limit):
    sample = row["sample"]
    quant = published / "alevin" / (sample + "_alevin_results") / "af_quant"
    for name in ("quants_mat_cols.txt", "quants_mat_rows.txt", "quants_mat.mtx"):
        _copy(quant / "alevin" / name, output / (sample + "." + name), budget)
    meta = quant / "quant.json"
    _copy(
        meta if meta.is_file() else quant / "meta_info.json",
        output / (sample + ".quant.json"),
        budget,
    )
    _copy(paths[row["called_barcodes"]], output / (sample + ".called.tsv"), budget)
    genes, cells, called, counts, filtered = _alevin_records(row, output, limit)
    for tier, axis, entries in (("R0", cells, counts), ("R1", called, filtered)):
        prefix = sample + "." + tier + "."
        for suffix, text in (("features.tsv", genes), ("barcodes.tsv", axis)):
            (output / (prefix + suffix)).write_text("\n".join(text) + "\n")
        _write_matrix(
            output / (prefix + "matrix.mtx"), (len(genes), len(axis)), entries
        )
        budget[0] -= sum(
            (output / (prefix + name)).stat().st_size
            for name in ("features.tsv", "barcodes.tsv", "matrix.mtx")
        )
        if budget[0] < 0:
            raise ValueError("Expanded single-cell matrices exceed output budget")


def _large_star_axis(source, limit):
    # ISIZE selects an encoding only; _packed_barcode_chunks verifies every byte.
    with _open_bounded(source, limit) as (stream, _):
        stream.seek(-4, os.SEEK_END)
        return int.from_bytes(stream.read(4), "little") > MAX_ROWS * 17


def _science_files(plan, output, paths, budget):
    published = ROOT / "published"
    if plan["route"] == "salmon":
        for role, suffix in (
            ("counts.tsv", "gene_counts.tsv"),
            ("tx2gene.tsv", "tx2gene_augmented.tsv"),
            ("effective-lengths.tsv", "gene_lengths.tsv"),
        ):
            _copy(
                published / "star_salmon" / ("salmon.merged." + suffix),
                output / role,
                budget,
            )
        from .fastq_execution import merge_star_gene_counts

        for row in plan["samples"]:
            sample = row["sample"]
            tab = sample + ".ReadsPerGene.out.tab"
            _copy(published / "star_salmon" / "log" / tab, output / tab, budget)
            _copy(
                published / "star_salmon" / sample / "quant.sf",
                output / (sample + ".quant.sf"),
                budget,
            )
        merge_star_gene_counts(published, plan["samples"], output / "raw-counts.tsv")
        budget[0] -= (output / "raw-counts.tsv").stat().st_size
        if budget[0] < 0:
            raise ValueError("Direct count matrix exceeds remaining byte quota")
        return
    for row in plan["samples"]:
        if plan["route"] == "alevin-fry":
            _transfer_alevin(
                row,
                published,
                paths,
                output,
                budget,
                plan["resources"]["max_output_bytes"],
            )
            continue
        sample = row["sample"]
        source = published / "star" / sample / (sample + ".Solo.out") / "Gene"
        for tier, src in (("R0", "raw"), ("R1", "filtered")):
            for asset in ("matrix.mtx", "barcodes.tsv", "features.tsv"):
                native = source / src / (asset + ".gz")
                packed = (
                    tier == "R0"
                    and asset == "barcodes.tsv"
                    and _large_star_axis(native, plan["resources"]["max_output_bytes"])
                )
                name = sample + "." + tier + "." + asset + (".gz" if packed else "")
                _copy(native, output / name, budget, unzip=not packed)


def _selected_files(plan, output=None):
    files = set(_artifact_names(plan, output))
    if plan["route"] != "salmon":
        files.add("chemistry.json")
    for row in plan["samples"]:
        if plan["route"] == "alevin-fry":
            files.update(
                row["sample"] + "." + s
                for s in (
                    "quants_mat.mtx",
                    "quants_mat_cols.txt",
                    "quants_mat_rows.txt",
                    "quant.json",
                    "called.tsv",
                )
            )
        for method in row.get("forensics", {}):
            files.update(
                row["sample"] + "." + method + "." + suffix
                for suffix in ("tsv", "json")
            )
    return files


def _forensic_command(plan, row, method):
    record = row["forensics"][method]
    exe = plan["inventory"]["tools"][FORENSIC_TOOLS[method]]["path"]
    scratch = ROOT / ("forensics." + row["sample"] + "." + method)
    if method == "verifybamid2":
        args = [
            "--BamFile",
            scratch / "sample.bam",
            "--Reference",
            scratch / "reference.fa",
            "--SVDPrefix",
            scratch / "panel",
            "--Output",
            scratch / "out",
        ]
    else:
        vcf = (
            "donors.vcf"
            if record["inputs"]["donor_vcf"].endswith(".vcf")
            else "donors.vcf.gz"
        )
        args = [
            "mbv",
            "--bam",
            scratch / "sample.bam",
            "--vcf",
            scratch / vcf,
            "--out",
            scratch / "out",
        ]
    return [exe, *map(str, args)]


def _forensics(plan, output, paths, budget):
    if not any(row.get("forensics") for row in plan["samples"]):
        return
    from rna_kernels.donor_forensics import _command

    for row in plan["samples"]:
        for method, record in row.get("forensics", {}).items():
            scratch = ROOT / ("forensics." + row["sample"] + "." + method)
            scratch.mkdir()
            selected = {p: paths[name] for p, name in record["inputs"].items()}
            args, table = _command(method, selected, scratch, 1)
            tool = plan["inventory"]["tools"][FORENSIC_TOOLS[method]]
            argv = [tool["path"], *map(str, args)]
            if (
                argv != _forensic_command(plan, row, method)
                or tool["sha256_kind"] != "file"
            ):
                raise ValueError(
                    "Forensic executable or arguments differ from pinned source"
                )
            result = subprocess.run(
                argv,
                cwd=scratch,
                check=True,
                timeout=plan["resources"]["timeout_seconds"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"},
            )
            prefix = row["sample"] + "." + method + "."
            _copy(table, output / (prefix + "tsv"), budget)
            worker.write_json(
                output / (prefix + "json"),
                {
                    "argv": argv,
                    "exit_code": result.returncode,
                    "executable_sha256": tool["sha256"],
                    "version": tool["version"],
                    "inputs": {
                        p: plan["inputs"][v]["sha256"]
                        for p, v in record["inputs"].items()
                    },
                    "report_sha256": hash_bounded_file(
                        output / (prefix + "tsv"), plan["resources"]["max_output_bytes"]
                    ),
                },
            )


def _trace_command(row, command_path, limits, route):
    command = read_bounded_file(command_path, min(limits["max_output_bytes"], 1 << 20))
    if not command.strip():
        raise ValueError("Nextflow task command is empty")
    process = row["name"].split(" (")[0].split(":")[-1]
    chemistry_file = b"10x_V3_barcode_whitelist.txt.gz"
    if process == "SIMPLEAF_QUANT" and any(
        token not in command
        for token in (
            b"simpleaf quant",
            b"-u whitelist.uncompressed.txt",
            b"-c 10xv3",
            b"gzip -dcf " + chemistry_file + b" > whitelist.uncompressed.txt",
        )
    ):
        raise ValueError("Raw alevin-fry chemistry whitelist mode is unverified")
    if (
        process == "STAR_ALIGN"
        and route == "starsolo"
        and any(
            token not in command
            for token in (
                b"--soloCBwhitelist <(gzip -cdf " + chemistry_file + b")",
                b"--soloType CB_UMI_Simple",
                b"--soloFeatures Gene",
                b"--soloUMIlen 12",
            )
        )
    ):
        raise ValueError("Raw STARsolo chemistry whitelist mode is unverified")
    if (
        route == "salmon"
        and process == "STAR_ALIGN"
        and b"--quantMode TranscriptomeSAM GeneCounts" not in command
    ):
        raise ValueError("Actual STAR GeneCounts command is missing")
    return process


def _trace(plan, output, copy_budget=None):
    raw = read_bounded_file(
        output / "trace.tsv", min(plan["resources"]["max_output_bytes"], 1 << 20)
    ).decode()
    attempts = worker.parse_trace_text(raw)
    rows = list(csv.DictReader(io.StringIO(raw), delimiter="\t"))
    if not rows:
        raise ValueError("Nextflow task trace missing")
    limits = plan["resources"]
    caps = {
        "cpus": limits["cpu"],
        "memory": limits["memory_mb"] // 2 * 1024**2,
        "time": (limits["timeout_seconds"] - 8) * 1000,
    }
    commands, task_names = set(), set()
    for row, attempt in zip(rows, attempts, strict=True):
        task_id, task_hash = row["task_id"], row["hash"]
        if (
            not re.fullmatch(r"[1-9]\d{0,4}", task_id)
            or not re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{6,30}", task_hash)
            or attempt["status"] != "COMPLETED"
            or attempt["attempt"] != 1
            or attempt["exit"] != 0
            or attempt["error_action"] not in {None, "terminate"}
        ):
            raise ValueError("Invalid, cached or failed upstream task")
        resources = attempt["resources"]
        if set(resources) != caps.keys() or any(
            not 0 < int(resources[key]["value"]) <= cap for key, cap in caps.items()
        ):
            raise ValueError(
                "Raw trace task resources exceed frozen bounds or are missing"
            )
        workdir = Path(row["workdir"])
        rel = workdir.relative_to(ROOT / "work")
        if not re.fullmatch(
            r"[0-9a-f]{2}/[0-9a-f]{30}", rel.as_posix()
        ) or not rel.as_posix().startswith(task_hash):
            raise ValueError("Raw trace work directory contradicts task identity")
        name = "command." + task_id + ".sh"
        if name in commands:
            raise ValueError("Duplicate trace task identity")
        commands.add(name)
        if copy_budget is not None:
            _copy(workdir / ".command.sh", output / name, copy_budget)
        task_names.add(_trace_command(row, output / name, limits, plan["route"]))
    required = {
        "salmon": {"STAR_ALIGN", "SALMON_QUANT", "TXIMETA_TXIMPORT"},
        "starsolo": {"STAR_ALIGN"},
        "alevin-fry": {"SIMPLEAF_QUANT"},
    }[plan["route"]]
    if not required <= task_names:
        raise ValueError(
            "Frozen workflow quantification tasks missing from raw Nextflow trace"
        )
    return commands


def _family_evidence(plan, output, limit):
    if plan["route"] == "salmon":
        return _bulk_summary(plan, output, limit)
    summaries = []
    for row in plan["samples"]:
        summary = _capture_summary(row, output, limit)
        if plan["route"] == "alevin-fry":
            genes, cells, called, counts, filtered = _alevin_records(row, output, limit)
            prefix = row["sample"] + "."
            if (
                hash_bounded_file(output / (prefix + "called.tsv"), limit)
                != plan["inputs"][row["called_barcodes"]]["sha256"]
            ):
                raise ValueError(
                    "Alevin filtered barcodes differ from pinned cell selection"
                )
            for tier, axis, data in (("R0", cells, counts), ("R1", called, filtered)):
                base = prefix + tier + "."
                if (
                    _axis(output / (base + "features.tsv"), limit) != genes
                    or _axis(output / (base + "barcodes.tsv"), limit) != axis
                    or _matrix(
                        output / (base + "matrix.mtx"), (len(genes), len(axis)), limit
                    )
                    != data
                ):
                    raise ValueError(
                        "Published alevin-fry counts differ from native matrix"
                    )
            summary["usa_projection"] = "S+A if USA mode, otherwise all gene counts"
        summaries.append(summary)
    return {
        "captures": summaries,
        "chemistry": _chemistry_evidence(plan, output, limit),
    }


def _genetic_evidence(plan, output, limit):
    if not any(row.get("forensics") for row in plan["samples"]):
        return []
    from rna_kernels.donor_forensics import _bulk

    findings = []
    for row in plan["samples"]:
        for method, record in row.get("forensics", {}).items():
            prefix = row["sample"] + "." + method + "."
            data = read_bounded_file(output / (prefix + "tsv"), limit)
            tool = plan["inventory"]["tools"][FORENSIC_TOOLS[method]]
            receipt = read_bounded_json(output / (prefix + "json"), limit)
            if receipt != {
                "argv": _forensic_command(plan, row, method),
                "exit_code": 0,
                "executable_sha256": tool["sha256"],
                "version": tool["version"],
                "inputs": {
                    p: plan["inputs"][v]["sha256"] for p, v in record["inputs"].items()
                },
                "report_sha256": _sha(data),
            }:
                raise ValueError(
                    "Forensic receipt does not bind actual report and executable"
                )
            result = _bulk(method, io.StringIO(data.decode()), record["expected_donor"])
            findings.append(
                {
                    "sample": row["sample"],
                    "method": method,
                    "source": "independently_pinned_input_bam",
                    "report_sha256": _sha(data),
                    "result": result.model_dump(mode="json"),
                }
            )
    return findings


def _summary(plan, output, request_sha):
    limit = plan["resources"]["max_output_bytes"]
    commands = _trace(plan, output)
    expected = GENERIC_FILES | _selected_files(plan, output) | commands
    files = [p for p in output.iterdir() if p.name != "summary.json"]
    if (
        any(p.is_symlink() or not p.is_file() for p in files)
        or {p.name for p in files} != expected
    ):
        raise ValueError("Unexpected or missing upstream output artifact")
    if sum(p.stat().st_size for p in files) > limit:
        raise ValueError("Output byte quota exceeded")
    invocation = read_bounded_json(output / "invocation.json", limit)
    session = invocation["environment"]["NXF_UUID"]
    if str(UUID(session)) != session:
        raise ValueError("Invalid Nextflow session")
    params, config, command = _setup(plan, session)
    if (
        invocation != command
        or read_bounded_json(output / "params.json", limit) != params
        or read_bounded_file(output / "local.config", limit) != config.encode()
        or read_bounded_file(output / "samples.csv", limit)
        != _samplesheet(plan).encode()
    ):
        raise ValueError("Raw launcher evidence differs from frozen upstream plan")
    state = read_bounded_json(output / "engine-state.json", limit)
    if (
        state.get("engine_started") is not True
        or state.get("engine_exit_code") != 0
        or state.get("outcome") != "completed"
        or ("Session UUID: " + session).encode()
        not in read_bounded_file(output / "nextflow.log", limit)
    ):
        raise ValueError("Actual successful Nextflow session is unverified")
    output_digests = {p.name: hash_bounded_file(p, limit) for p in files}
    return {
        "format": "devbench.nfcore-upstream-receipt/1",
        "request_sha256": request_sha,
        "plan_sha256": plan["plan_sha256"],
        "inventory_sha256": worker.digest(plan["inventory"]),
        "workflow": plan["workflow"],
        "workflow_commit": PINS[plan["workflow"]][1],
        "image_id": plan["inventory"]["image_id"],
        "route": plan["route"],
        "session_id": session,
        "input_sha256": {k: v["sha256"] for k, v in plan["inputs"].items()},
        "output_sha256": output_digests,
        "custody": _family_evidence(plan, output, limit),
        "forensics": _genetic_evidence(plan, output, limit),
        "clinical_release_allowed": False,
        "evidence_scope": "upstream_execution_and_custody_only",
    }


def verify_upstream_outputs(plan, output_dir, *, request_sha256):
    """Independently recompute custody, raw evidence and all hashes after execution."""
    _check_plan(plan)
    if not SHA.fullmatch(request_sha256):
        raise ValueError("Pinned request digest required")
    output = Path(output_dir)
    limit = plan["resources"]["max_output_bytes"]
    if sum(p.stat().st_size for p in output.iterdir()) > limit:
        raise ValueError("Retained artifacts exceed output budget")
    receipt = read_bounded_json(output / "summary.json", limit)
    expected = _summary(plan, output, request_sha256)
    if canonical_json(receipt) != canonical_json(expected):
        raise ValueError("Upstream custody receipt differs from retained evidence")
    return expected


def _check_distinct_read_streams(plan, paths):
    observed = set()
    for row in plan["samples"]:
        for mate in ("fastq_1", "fastq_2"):
            with gzip.open(paths[row[mate]], "rb") as stream:
                digest, total = hashlib.sha256(), 0
                while block := stream.read(1 << 20):
                    total += len(block)
                    if total > 128 << 30:
                        raise ValueError(
                            "Decoded FASTQ stream exceeds admission budget"
                        )
                    digest.update(block)
            if digest.digest() in observed:
                raise ValueError("Reused uncompressed FASTQ stream across input roles")
            observed.add(digest.digest())


def _check_mounted_sources(plan, paths):
    _check_sources(plan, paths)
    from .fastq_contract import _check_fastq_prefix, _validate_reference

    for sample in plan["samples"]:
        for mate in ("fastq_1", "fastq_2"):
            _check_fastq_prefix(paths[sample[mate]])
    _validate_reference(paths["fasta"], paths["gtf"])
    if plan["route"] != "salmon":
        _check_distinct_read_streams(plan, paths)


def _preflight_mounted(plan, paths, outputs):
    _check_mounted_sources(plan, paths)
    _check_installation(plan)
    if plan["route"] != "salmon":
        worker.write_json(outputs / "chemistry.json", _chemistry_binding(plan, paths))


def run_mounted_upstream(inputs: Path, outputs: Path, request_sha256: str) -> dict:
    """Installed OCI worker entrypoint. It never launches a container itself."""
    if hash_bounded_file(inputs / "request.json", 1 << 20) != request_sha256:
        raise ValueError("Mounted upstream request digest mismatch")
    request = read_bounded_json(inputs / "request.json", 1 << 20)
    if set(request) != {"plan"}:
        raise ValueError("Expected a single frozen upstream plan")
    plan = request["plan"]
    _check_plan(plan)
    if {p.name for p in inputs.iterdir()} != {"request.json", *plan["inputs"]} or any(
        outputs.iterdir()
    ):
        raise ValueError("Unexpected worker input or pre-existing output")
    paths = {role: inputs / role for role in plan["inputs"]}
    _preflight_mounted(plan, paths, outputs)
    ROOT.mkdir(mode=0o700)
    (ROOT / "offline-configs").mkdir()
    for name in ("nfcore_custom.config", "pipeline/rnaseq.config"):
        target = ROOT / "offline-configs" / name
        target.parent.mkdir(exist_ok=True)
        target.write_text("")
    for role, name in (
        ("fasta", "genome.fa"),
        ("gtf", "genes.gtf"),
    ):
        if role in paths:
            (ROOT / name).symlink_to(paths[role])
    params, config, invocation = _setup(plan, str(uuid4()))
    worker.write_json(ROOT / "params.json", params)
    worker.write_json(ROOT / "invocation.json", invocation)
    (ROOT / "local.config").write_text(config)
    (ROOT / "samples.csv").write_text(_samplesheet(plan))
    code = worker.run_engine(
        invocation["argv"],
        invocation["environment"],
        ROOT,
        plan["resources"]["timeout_seconds"] - 6,
    )
    limit = plan["resources"]["max_output_bytes"]
    budget = [limit]
    for name in sorted(GENERIC_FILES):
        if (ROOT / name).is_file():
            _copy(ROOT / name, outputs / name, budget)
    if code:
        raise ValueError("Upstream Nextflow engine failed: " + str(code))
    _trace(plan, outputs, budget)
    _science_files(plan, outputs, paths, budget)
    _verify_raw_barcode_membership(plan, outputs, limit)
    _forensics(plan, outputs, paths, budget)
    receipt = _summary(plan, outputs, request_sha256)
    worker.write_json(outputs / "summary.json", receipt)
    return verify_upstream_outputs(plan, outputs, request_sha256=request_sha256)


def verify_installed_upstream(inv):
    from devbench.engine.method_executor import LocalDockerExecutor

    observed = LocalDockerExecutor().inspect_image(inv["image"])
    if (
        observed["image_id"] != inv["image_id"]
        or observed["platform"] != inv["platform"]
        or observed["inventory"] != {k: v for k, v in inv.items() if k != "image_id"}
    ):
        raise ValueError("Installed upstream OCI identity mismatch")


def execute_upstream_plan(
    plan: dict, *, input_paths: dict[str, Path], output_dir: Path
) -> dict:
    """Run through the registered daemon OCI backend with the frozen resource limits."""
    from devbench.engine.mounted_kernel_oci import run_mounted_container

    _check_plan(plan)
    _check_sources(plan, input_paths)
    inv = plan["inventory"]
    verify_installed_upstream(inv)

    limits = plan["resources"]
    output_dir = Path(output_dir)
    if output_dir.resolve() != output_dir or output_dir.exists():
        raise ValueError("A new canonical destination is required")
    with TemporaryDirectory(dir=output_dir.parent) as temp:
        stage = Path(temp) / "stage"
        inputs, outputs = stage / "inputs", stage / "outputs"
        inputs.mkdir(parents=True)
        outputs.mkdir()
        for role, path in input_paths.items():
            _copy(path, inputs / role, [plan["inputs"][role]["size_bytes"]])
        request = canonical_json({"plan": plan})
        (inputs / "request.json").write_bytes(request)
        request_sha = _sha(request)
        result = run_mounted_container(
            stage,
            request_sha=request_sha,
            image_id=inv["image_id"],
            attempt_id=uuid4().hex,
            worker_module="devbench.analysis.nfcore_upstream",
            resource_profile={
                "cpus": limits["cpu"],
                "memory_mb": limits["memory_mb"],
                "pids_limit": limits["pids"],
                "scratch_mb": max(1, limits["scratch_bytes"] // 1024**2),
                "timeout_sec": limits["timeout_seconds"],
            },
        )
        if result["error_type"] is not None or not result["cleanup_confirmed"]:
            raise ValueError("Upstream OCI execution or cleanup failed")
        receipt = verify_upstream_outputs(plan, outputs, request_sha256=request_sha)
        # Publish the complete verified directory in one same-filesystem rename.
        # Reserve an empty destination first to refuse an existing result on retry.
        output_dir.mkdir(mode=0o700)
        try:
            os.replace(outputs, output_dir)
        except OSError:
            with suppress(OSError):
                output_dir.rmdir()
            raise
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("request_sha256", nargs="?")
    group.add_argument("--request-sha256", dest="explicit_sha256")
    args = parser.parse_args()
    run_mounted_upstream(
        Path("/inputs"), Path("/outputs"), args.request_sha256 or args.explicit_sha256
    )
