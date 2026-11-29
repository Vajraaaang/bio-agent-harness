"""Test structural curation from per-transcript native QC and filter products."""

import csv

import pytest

from rna_kernels import longread_isoforms as lr


def test_sqanti_curation_needs_observed_support_and_filter(tmp_path):
    classification = tmp_path / "classification.tsv"
    inclusion = tmp_path / "inclusion.txt"
    table = tmp_path / "result.tsv"
    classification.write_text(
        "isoform\tstructural_category\tRTS_stage\tperc_A_downstream_TTS\t"
        "min_cov\twithin_CAGE_peak\n"
        "T1\tnovel_in_catalog\tFALSE\t5\t0\tFALSE\n"
        "T2\tnovel_not_in_catalog\tFALSE\t5\t2\tFALSE\n"
        "T3\tnovel_in_catalog\tTRUE\t75\t3\tTRUE\n"
        "T4\tfull-splice_match\tFALSE\t0\t0\tFALSE\n"
        "T5\tincomplete-splice_match\tFALSE\t5\t0\tFALSE\n"
    )
    inclusion.write_text("T1\nT2\nT4\nT5\n")
    counts = lr._curate(classification, inclusion, {"junction_coverage"}, table)
    assert counts == {
        "provisional_novel_isoform": 2,
        "supported_novel_candidate": 1,
        "structurally_classified": 2,
    }
    with table.open() as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    assert [r["category"] for r in rows] == ["NIC", "NNC", "NIC", "FSM", "ISM"]
    assert all(r["evidence_ceiling"] == "E2" for r in rows)
    counts = lr._curate(classification, inclusion, {}, table)
    assert counts["provisional_novel_isoform"] == 3
    inclusion.write_text("spurious\n")
    with pytest.raises(ValueError, match="discordant"):
        lr._curate(classification, inclusion, {}, table)


@pytest.mark.parametrize(
    "key, column",
    [
        ("cage_peaks", "within_CAGE_peak"),
        ("polya_peaks", "within_polyA_site"),
        ("polya_motifs", "polyA_motif_found"),
    ],
)
def test_per_transcript_orthogonal_support(key, column):
    assert lr._support({column: "TRUE"}, {key}) == [key]
    assert not lr._support({column: "TRUE"}, set())
    assert not lr._support({column: "FALSE"}, {key})


@pytest.mark.parametrize("tool_version,ok", [("6.1", True), ("5.5", False)])
def test_mandatory_sqanti_version(monkeypatch, tool_version, ok):
    monkeypatch.setattr(
        lr.subprocess, "check_output", lambda *a, **k: "SQANTI3 " + tool_version + "\n"
    )
    if ok:
        assert lr._version(["sqanti3_qc.py", "--version"]) == tool_version
    else:
        with pytest.raises(ValueError, match="v6"):
            lr._version(["sqanti3_qc.py", "--version"])


def synthetic_long_reads(root):
    """Deterministic spliced alignments and a matching artificial reference."""
    import random

    import pysam

    dna = "".join(random.Random(616).choices("ACGT", k=100000))
    genome = root / "genome.fa"
    genome.write_text(">chr1\n" + dna + "\n")
    gtf = root / "genes.gtf"
    bam = root / "reads.bam"
    with (
        gtf.open("w") as g,
        pysam.AlignmentFile(
            bam,
            "wb",
            header={
                "HD": {"VN": "1.6", "SO": "coordinate"},
                "SQ": [{"SN": "chr1", "LN": len(dna)}],
            },
        ) as out,
    ):
        for i in range(30):
            start = 100 + i * 3000
            attributes = f'gene_id "g{i}"; transcript_id "tx{i}"; gene_name "g{i}";'
            for kind, a, b in [
                ("gene", start, start + 1400),
                ("transcript", start, start + 1400),
                ("exon", start, start + 400),
                ("exon", start + 1000, start + 1400),
            ]:
                g.write(
                    f"chr1\tsynthetic\t{kind}\t{a + 1}\t{b}\t.\t+\t.\t{attributes}\n"
                )
            for r in range(12):
                read = pysam.AlignedSegment()
                read.query_name = f"m1/{i * 12 + r}/ccs"
                read.query_sequence = (
                    dna[start : start + 400] + dna[start + 1000 : start + 1400]
                )
                read.reference_id = 0
                read.reference_start = start
                read.mapping_quality = 60
                read.cigarstring = "400M600N400M"
                read.set_tag("NM", 0)
                read.set_tag("XS", "+")
                out.write(read)
    pysam.index(str(bam))
    pysam.faidx(str(genome))
    return {
        "reads_bam": bam,
        "reads_bai": root / "reads.bam.bai",
        "annotation_gtf": gtf,
        "genome_fasta": genome,
        "genome_fai": root / "genome.fa.fai",
    }
