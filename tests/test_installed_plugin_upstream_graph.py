"""Real offline nf-core runs using the installed image's workflow and chemistry."""

from __future__ import annotations

import gzip
import json
import random
import subprocess

import pytest

from devbench.analysis.community_workflow import PROFILE
from devbench.analysis.nfcore_upstream import TENX_V3
from devbench.engine.m4_images import installed_pins
from tests.test_installed_plugin_m4_extensions_graph import exercise_installed
from tests.test_research_daemon import _admission

pytestmark = pytest.mark.wal


def _reference(root, single):
    dna = "".join(random.Random(1437).choices("ACGT", k=200000))
    fasta = root / "genome.fa"
    fasta.write_text(">chr1\n" + dna + "\n")
    genes = root / "genes.gtf"
    with genes.open("w") as out:
        for i in range(40 if single else 1):
            a, b = (100 + i * 4000, 3000 + i * 4000) if single else (101, 19000)
            attrs = (
                f'gene_id "G{i}"; gene_name "GN{i}"; '
                f'transcript_id "TX{i}"; gene_biotype "protein_coding";'
            )
            for kind in ("gene", "transcript", "exon"):
                out.write(f"chr1\tsynthetic\t{kind}\t{a}\t{b}\t.\t+\t.\t{attrs}\n")
    return dna, {"fasta": fasta, "gtf": genes}


def _library(root, dna, barcodes, i):
    rng = random.Random(1437 + i)
    sid = f"S{i + 1}"
    row = {"sample": sid}
    files = {}
    for mate in (1, 2):
        path = root / f"{sid}_R{mate}.fq.gz"
        row[f"fastq_{mate}"] = path.name
        files[path.name] = path
        with gzip.open(path, "wt") as out:
            for n in range(12000 if barcodes else 1500):
                position = (
                    200 + i * 37 + (n % 40) * 4000 + (n // 40) % 1000
                    if barcodes
                    else 101 + n * 7 + i * 11
                )
                seq = dna[position : position + 75]
                if barcodes and mate == 1:
                    seq = barcodes[(n // 40) % 8] + "".join(rng.choices("ACGT", k=12))
                if not barcodes and mate == 2:
                    seq = dna[position + 110 : position + 185].translate(
                        str.maketrans("ACGT", "TGCA")
                    )[::-1]
                out.write(f"@r{n}/{mate}\n{seq}\n+\n" + "I" * len(seq) + "\n")
    if not barcodes:
        row["strandedness"] = "unstranded"
    return files, row


def _sources(inputs, name):
    pins = installed_pins(name)
    assert len(pins) == 1, f"local admitted upstream image required for {name}"
    (image,) = pins
    inspected = json.loads(
        subprocess.check_output(["docker", "image", "inspect", image])
    )[0]
    inv = json.loads(inspected["Config"]["Labels"]["devbench.community.inventory"])
    inv.update(image_id=inspected["Id"], image=inspected["RepoDigests"][0])
    single = name == "nfcore_scrnaseq"
    dna, files = _reference(inputs, single)
    barcodes = []
    if single:
        path = inputs / "barcode-whitelist.txt.gz"
        with path.open("xb") as target:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--entrypoint",
                    "cat",
                    image,
                    TENX_V3["path"],
                ],
                stdout=target,
                check=True,
            )
        files["barcode_whitelist"] = path
        with gzip.open(path, "rt") as handle:
            barcodes = [next(handle).strip() for _ in range(8)]
    samples = []
    for group in range(2 if single else 1):
        reads, row = _library(inputs, dna, barcodes, group)
        files.update(reads)
        samples.append(row)
    bodies = {}
    for key, path in files.items():
        body = _admission(path)
        raw = key.endswith(".fq.gz")
        body["input"]["file_kind"] = "expression" if raw else "reference"
        body["representation_class"] = (
            "raw_reads_or_droplets" if raw else "reference_only"
        )
        bodies[key] = body
    return bodies, {
        "route": "starsolo" if single else "salmon",
        "inventory": inv,
        "samples": samples,
        "resources": {
            **PROFILE,
            "cpu": 2,
            "memory_mb": 8192,
            "scratch_bytes": 512000000,
            "max_output_bytes": 60000000,
            "timeout_seconds": 1800,
        },
    }


@pytest.mark.parametrize("operation", ["nfcore_rnaseq", "nfcore_scrnaseq"])
def test_upstream_installed(request, workspace_tmp_path, operation):
    exercise_installed(request, workspace_tmp_path, operation, _sources)
