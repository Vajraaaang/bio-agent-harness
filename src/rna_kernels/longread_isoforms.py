"""Reconstruct long-read isoforms and curate each transcript using SQANTI3 v6."""

from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

EVIDENCE_OPTIONS = {
    "junction_coverage": "--coverage",
    "cage_peaks": "--CAGE_peak",
    "polya_peaks": "--polyA_peak",
    "polya_motifs": "--polyA_motif_list",
}
CATEGORIES = {
    "full-splice_match": "FSM",
    "incomplete-splice_match": "ISM",
    "novel_in_catalog": "NIC",
    "novel_not_in_catalog": "NNC",
}


def _version(command: list[str]) -> str:
    output = subprocess.check_output(
        command, stderr=subprocess.STDOUT, text=True, timeout=60
    )
    matches = re.findall(r"(?im)^SQANTI3\s+v?(\d+\.\d+(?:\.\d+)?)\s*$", output)
    if len(matches) != 1 or not matches[0].startswith("6."):
        raise ValueError("SQANTI3 v6.x required")
    return matches[0]


def _run(command, scratch):
    with (scratch / "worker.log").open("ab") as log:
        subprocess.run(
            command,
            cwd=scratch,
            check=True,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "HOME": str(scratch),
                "XDG_CONFIG_HOME": str(scratch / ".config"),
            },
        )


def _one(directory, pattern):
    matches = list(directory.rglob(pattern))
    if len(matches) != 1 or not matches[0].is_file():
        raise ValueError(f"expected one native {pattern} output")
    return matches[0]


def _assemble(engine, inputs, scratch, threads, data_type):
    # Native tools generate genome and alignment sidecars alongside their inputs.
    # Use private writable directory entries for these indexes, preserving custody.
    for port, filename in {
        "reads_bam": "reads.bam",
        "annotation_gtf": "annotation.gtf",
        "genome_fasta": "genome.fa",
        "reads_bai": "reads.bam.bai",
        "genome_fai": "genome.fa.fai",
    }.items():
        if port in inputs:
            # Existing indexes are copied because native tools may rewrite them.
            destination = scratch / filename
            if port.endswith(("bai", "fai")):
                shutil.copyfile(inputs[port], destination)
            else:
                destination.symlink_to(inputs[port].resolve(strict=True))
    if "reads_bai" not in inputs:
        _run(["samtools", "index", "reads.bam", "reads.bam.bai"], scratch)
    if "genome_fai" not in inputs:
        _run(["samtools", "faidx", "genome.fa"], scratch)
    if engine == "bambu":
        script = Path(__file__).with_name("r") / "longread_bambu.R"
        _run(
            [
                "Rscript",
                "--vanilla",
                str(script),
                "reads.bam",
                "genome.fa",
                "annotation.gtf",
                str(threads),
                "assembly",
            ],
            scratch,
        )
        return _one(scratch / "assembly", "extended_annotations.gtf")
    _run(
        [
            "isoquant.py",
            "--reference",
            "genome.fa",
            "--genedb",
            "annotation.gtf",
            "--bam",
            "reads.bam",
            "--threads",
            str(threads),
            "--data_type",
            data_type,
            "--output",
            "assembly",
            "--prefix",
            "sample",
        ],
        scratch,
    )
    return _one(scratch / "assembly", "*.transcript_models.gtf")


def _support(row, bound):
    evidence = []
    minimum = row.get("min_cov") or ""
    if "junction_coverage" in bound and minimum.isdecimal() and int(minimum) > 0:
        evidence.append("short_read_junction_coverage")
    for port, column in (
        ("cage_peaks", "within_CAGE_peak"),
        ("polya_peaks", "within_polyA_site"),
        ("polya_motifs", "polyA_motif_found"),
    ):
        if port in bound and row.get(column, "").upper() == "TRUE":
            evidence.append(port)
    return evidence


def _curate(classification, inclusion, bound, output):
    with inclusion.open() as stream:
        passed = {line.strip() for line in stream if line.strip()}
    observed: set[str] = set()
    counts: Counter[str] = Counter()
    with classification.open() as source, output.open("w") as target:
        reader = csv.DictReader(source, delimiter="\t")
        needed = {
            "isoform",
            "structural_category",
            "RTS_stage",
            "perc_A_downstream_TTS",
        }
        if not needed <= set(reader.fieldnames or []):
            raise ValueError("incomplete SQANTI3 structural and artifact diagnostics")
        writer = csv.writer(target, delimiter="\t", lineterminator="\n")
        writer.writerow(
            [
                "isoform",
                "category",
                "RTS_stage",
                "perc_A_downstream_TTS",
                "filter_passed",
                "support",
                "disposition",
                "evidence_ceiling",
                "epistemic_tier",
                "structural_filter_eligible",
            ]
        )
        for row in reader:
            name = row["isoform"]
            if not name or name in observed:
                raise ValueError("missing or duplicate SQANTI3 transcript")
            observed.add(name)
            raw = row["structural_category"]
            category = CATEGORIES.get(raw, raw)
            support = _support(row, bound)
            disposition = "structurally_classified" if name in passed else "filtered"
            if category in {"NIC", "NNC"}:
                disposition = (
                    "supported_novel_candidate"
                    if name in passed and support
                    else "provisional_novel_isoform"
                )
            # Orthogonal overlap is still a candidate, not an independent replication.
            writer.writerow(
                [
                    name,
                    category,
                    row["RTS_stage"],
                    row["perc_A_downstream_TTS"],
                    name in passed,
                    ",".join(support),
                    disposition,
                    "E2",
                    "exploratory",
                    name in passed
                    and (category not in {"NIC", "NNC"} or bool(support)),
                ]
            )
            counts[disposition] += 1
    if not observed or passed - observed:
        raise ValueError("empty or discordant SQANTI3 classification and filter")
    return dict(counts)


def execute(
    operation: str, inputs: dict[str, Path], parameters: dict, outputs: Path
) -> dict:
    required = {"reads_bam", "genome_fasta", "annotation_gtf"}
    allowed = required | set(EVIDENCE_OPTIONS) | {"reads_bai", "genome_fai"}
    if operation != "longread_isoforms" or not required <= inputs.keys() <= allowed:
        raise ValueError("invalid longread_isoforms operation or input ports")
    if parameters.keys() - {"engine", "data_type", "threads"}:
        raise ValueError("unknown long-read parameter")
    engine = parameters.get("engine", "bambu")
    data_type = parameters.get("data_type", "nanopore")
    threads = parameters.get("threads", 1)
    if engine not in {"bambu", "isoquant"} or data_type not in {
        "nanopore",
        "pacbio_ccs",
    }:
        raise ValueError("unsupported long-read engine or data type")
    if type(threads) is not int or not 1 <= threads <= 8:
        raise ValueError("threads outside worker bounds")
    version = _version(["sqanti3_qc.py", "--version"])
    if _version(["sqanti3_filter.py", "rules", "--version"]) != version:
        raise ValueError("SQANTI3 QC and filter version mismatch")
    outputs.mkdir(exist_ok=True)
    with TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        models = _assemble(engine, inputs, scratch, threads, data_type)
        optional = [
            arg
            for port, flag in EVIDENCE_OPTIONS.items()
            if port in inputs
            for arg in (flag, str(inputs[port].resolve(strict=True)))
        ]
        _run(
            [
                "sqanti3_qc.py",
                "--isoforms",
                str(models),
                "--refGTF",
                "annotation.gtf",
                "--refFasta",
                "genome.fa",
                "-o",
                "qc",
                "-d",
                "qc",
                "--report",
                "skip",
                "-t",
                str(threads),
                *optional,
            ],
            scratch,
        )
        classification = _one(scratch / "qc", "*_classification.txt")
        _run(
            [
                "sqanti3_filter.py",
                "rules",
                "--sqanti_class",
                str(classification),
                "-o",
                "curated",
                "-d",
                "filter",
                "--skip_report",
            ],
            scratch,
        )
        inclusion = _one(scratch / "filter", "curated_pass_isoforms.txt")
        counts = _curate(classification, inclusion, inputs, scratch / "isoforms.tsv")
        for source, dest in (
            (models, "models.gtf"),
            (classification, "classification.tsv"),
            (inclusion, "filter-inclusion.txt"),
            (scratch / "isoforms.tsv", "isoforms.tsv"),
        ):
            shutil.copyfile(source, outputs / dest)
    return {
        "status": "completed",
        "engine": engine,
        "sqanti3_version": version,
        "isoform_dispositions": counts,
        "claim_ceiling": "E2",
        "clinical_release_allowed": False,
    }
