"""Synthetic B11 contracts and optional native donor-level controls."""

import csv
import json
import random
import shutil

import numpy as np
import pytest

from rna_kernels import eqtl_ase_somatic as b11


@pytest.mark.parametrize("method", list(b11.COMPARATORS))
def test_comparator_admission_and_promotion(method, tmp_path):
    receipt = b11.execute("tensorqtl", {}, {"method": method}, tmp_path)
    assert (receipt["tier"], receipt["lane"]) == (2, "E4")
    assert receipt["doi"] == b11.COMPARATORS[method]
    assert (
        receipt["native_fit_executed"] is receipt["clinical_release_allowed"] is False
    )
    with pytest.raises(ValueError, match="L2.*ADR-16"):
        b11.execute("tensorqtl", {}, {"method": method, "tier": 1}, tmp_path)
    with pytest.raises(ValueError):
        b11.execute(
            "tensorqtl", {}, {"method": method, "donor_permutation_u": 0}, tmp_path
        )


def test_adr32_failed_rows_remain_in_denominator():
    rows = b11._multiplicity([("X", "v", 0.01), ("Y", "v", np.nan)])
    assert rows[0]["q_value"] == pytest.approx(0.03)
    assert rows[1]["fit_status"] == "unestimable_or_failed"
    assert rows[1]["p_value"] is rows[1]["q_value"] is None
    json.dumps(rows, allow_nan=False)


@pytest.mark.parametrize("kind", ["fusions", "rna_editing", "expressed_variants"])
@pytest.mark.parametrize("matched", [True, False])
def test_somatic_candidate_scope_and_matched_donor(tmp_path, kind, matched):
    outputs = tmp_path / "out"
    outputs.mkdir()
    candidates = tmp_path / "candidates.tsv"
    candidates.write_text(f"donor\tevent_id\tkind\tsupporting_reads\nA\te\t{kind}\t3\n")
    ports = {"candidates": candidates}
    if matched:
        normal = tmp_path / "normal.tsv"
        normal.write_text("donor\tsample\nA\tnormalDNA\n")
        ports["matched_normal"] = normal
    params = {"kind": kind, "matched_normal_present": matched}
    result = b11.execute("somatic_rna", ports, params, outputs)
    assert result["matched_normal_present"] is matched
    assert result["somatic_origin_confirmed"] is False
    assert "unconfirmed" in result["origin_disclosure"]
    assert result["clinical_release_allowed"] is False
    if matched:
        normal.write_text("donor\tsample\nB\tnormalDNA\n")
        with pytest.raises(ValueError, match="must match tumor"):
            b11.execute("somatic_rna", ports, params, outputs)
    with pytest.raises(ValueError, match="ports"):
        b11.execute(
            "somatic_rna",
            ports,
            {**params, "matched_normal_present": not matched},
            outputs,
        )


def test_b1_and_nonboolean_normal_refuse(tmp_path):
    with pytest.raises(ValueError, match="B1"):
        b11.execute(
            "somatic_rna",
            {},
            {"kind": "tumor_vs_normal_de", "matched_normal_present": False},
            tmp_path,
        )
    with pytest.raises(ValueError):
        b11.execute(
            "somatic_rna",
            {},
            {"kind": "fusions", "matched_normal_present": "false"},
            tmp_path,
        )


def test_covariate_cohort_rank_and_explicit_pcs(tmp_path):
    pcs, cov = tmp_path / "pcs", tmp_path / "cov"
    params = {"genotype_pcs": pcs, "expression_covariates": cov}
    pcs.write_text("donor\tPC1\n" + "".join(f"d{i}\t{i}\n" for i in range(8)))
    cov.write_text("donor\tbatch\n" + "".join(f"d{i}\t{i % 2}\n" for i in range(8)))
    assert b11._covariates(params).shape == (8, 2)
    cov.write_text(pcs.read_text().replace("PC1", "batch"))
    with pytest.raises(ValueError, match="rank"):
        b11._covariates(params)
    cov.write_text(cov.read_text().replace("d5", "other"))
    with pytest.raises(ValueError, match="cohort"):
        b11._covariates(params)


def test_self_attested_forensics_refuse(tmp_path):
    outputs = tmp_path / "out"
    outputs.mkdir()
    bogus = tmp_path / "receipt"
    bogus.write_text('{"method":"qtltools_mbv","status":"passed"}')
    with pytest.raises(ValueError, match="ports"):
        b11.execute("tensorqtl", {"a1_receipt": bogus}, {}, outputs)


def _cohort_data(tmp):
    """Eight synthetic human-like donor genotypes with 96 covered markers."""
    pysam = pytest.importorskip("pysam")
    rng = np.random.default_rng(942)
    ds = [f"D{i}" for i in range(8)]
    gt = rng.integers(0, 3, (96, len(ds)))
    chrom = "".join(random.Random(77).choices("ACGT", k=20_000))
    positions = [200 + 180 * i for i in range(len(gt))]
    ref = tmp / "ref.fa"
    ref.write_text(">chr1\n" + chrom + "\n")
    panel = tmp / "panel.vcf"
    geno = ["0|0", "0|1", "1|1"]
    with panel.open("w") as f:
        f.write(
            "##fileformat=VCFv4.2\n##contig=<ID=chr1,length=20000>\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            + "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t"
            + "\t".join(ds)
            + "\n"
        )
        for i, x in enumerate(positions):
            alt = next(b for b in "ACGT" if b != chrom[x])
            f.write(
                f"chr1\t{x + 1}\trs{i}\t{chrom[x]}\t{alt}\t99\tPASS\t.\tGT\t"
                + "\t".join(geno[k] for k in gt[i])
                + "\n"
            )
    vcf = tmp / "panel.vcf.gz"
    pysam.tabix_index(str(panel), preset="vcf")
    bams = tmp / "bams"
    bams.mkdir()
    for j, donor in enumerate(ds):
        path = bams / f"{donor}.bam"
        header = {
            "HD": {"VN": "1.6", "SO": "coordinate"},
            "SQ": [{"SN": "chr1", "LN": len(chrom)}],
            "RG": [{"ID": "rg", "SM": donor}],
        }
        with pysam.AlignmentFile(str(path), "wb", header=header) as out:
            for i, x in enumerate(positions):
                for k in range(24):
                    a = pysam.AlignedSegment()
                    a.query_name = f"r{i}_{k}"
                    a.flag = 0
                    a.reference_id, a.reference_start = 0, x - 15
                    a.mapping_quality, a.cigarstring = 60, "40M"
                    seq = list(chrom[x - 15 : x + 25])
                    if gt[i, j] == 2 or (gt[i, j] == 1 and k % 2):
                        seq[15] = next(b for b in "ACGT" if b != chrom[x])
                    a.query_sequence = "".join(seq)
                    a.query_qualities = pysam.qualitystring_to_array("I" * len(seq))
                    assigned = k < 5 + 5 * gt[0, j] + (j % 3)
                    a.set_tags(
                        [
                            ("GX", "A" if assigned else "B"),
                            ("CB", "cell"),
                            ("UB", f"umi{i}_{k}"),
                            ("RG", "rg"),
                            ("NH", 1),
                        ]
                    )
                    out.write(a)
        pysam.index(str(path))
    ports = {
        "donor_vcf": vcf,
        "donor_vcf_index": tmp / "panel.vcf.gz.tbi",
        "rna_bams": bams,
        "phenotype_bed": tmp / "genes.bed",
        "genotype_pcs": tmp / "pcs.tsv",
        "expression_covariates": tmp / "cov.tsv",
    }
    ports["phenotype_bed"].write_text(
        "#chr\tstart\tend\tphenotype_id\nchr1\t200\t201\tA\nchr1\t8000\t8001\tB\n"
    )
    ports["genotype_pcs"].write_text(
        "donor\tPC1\n"
        + "".join(f"{d}\t{v}\n" for d, v in zip(ds, rng.normal(size=8), strict=True))
    )
    ports["expression_covariates"].write_text(
        "donor\tRNA_batch\n" + "".join(f"{d}\t{i % 2}\n" for i, d in enumerate(ds))
    )
    return ports, positions, gt, chrom


@pytest.mark.parametrize(
    ("mode", "assay"), [("cis", "bulk"), ("trans", "donor_pseudobulk")]
)
def test_native_donor_genotype_mapping(tmp_path, mode, assay):
    pytest.importorskip("tensorqtl", exc_type=ImportError)
    if not shutil.which("QTLtools"):
        pytest.skip("native QTLtools unavailable")
    ports, *_ = _cohort_data(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    result = b11.execute(
        "tensorqtl",
        ports,
        {"mode": mode, "assay": assay, "window_bp": 200, "nperm": 100},
        out,
    )
    assert len(result["donor_matches"]) == 8
    assert result["multiplicity"]["attempted"] == len(result["rows"])
    assert any(r["fit_status"] == "fitted" for r in result["rows"])
    assert all(
        r["p_value"] is None or 0 <= r["p_value"] <= r["q_value"] <= 1
        for r in result["rows"]
    )
    json.dumps(result, allow_nan=False)
    if mode == "cis":
        assert result["rows"][0]["p_value"] < 0.1
        (ports["rna_bams"] / "D0.bam").write_bytes(
            (ports["rna_bams"] / "D1.bam").read_bytes()
        )
        (ports["rna_bams"] / "D0.bam.bai").write_bytes(
            (ports["rna_bams"] / "D1.bam.bai").read_bytes()
        )
        with pytest.raises(ValueError, match="MBV"):
            b11.execute("tensorqtl", ports, {}, out)


def test_star_tag_filter_excludes_biased_alignments(tmp_path):
    ps = pytest.importorskip("pysam")
    bam, filtered = tmp_path / "orig.bam", tmp_path / "kept.bam"
    with ps.AlignmentFile(
        str(bam), "wb", header={"SQ": [{"SN": "chr1", "LN": 100}]}
    ) as stream:
        for name, v in enumerate([1, 2, None, 3]):
            r = ps.AlignedSegment()
            r.query_name, r.query_sequence, r.flag = str(name), "A", 4
            if v is not None:
                r.set_tag("vW", v)
            stream.write(r)
    assert b11._filter_tags(bam, filtered) == 1
    with ps.AlignmentFile(str(filtered), "rb") as src:
        assert [r.query_name for r in src.fetch(until_eof=True)] == ["0"]


def ase_fixture(tmp_path, generate_index, *, single_cell=False):
    ports, positions, gt, chrom = _cohort_data(tmp_path)
    ref, index = tmp_path / "ref.fa", tmp_path / "index"
    index.mkdir()
    gtf = tmp_path / "genes.gtf"
    gtf.write_text(
        "chr1\tsynthetic\texon\t1\t20000\t.\t+\t.\t"
        'gene_id "g1"; transcript_id "tx1"; gene_name "g1";\n'
    )
    generate_index(
        [
            "--runMode",
            "genomeGenerate",
            "--genomeDir",
            index,
            "--genomeFastaFiles",
            ref,
            *(["--sjdbGTFfile", gtf, "--sjdbOverhang", "59"] if single_cell else []),
            "--genomeSAindexNbases",
            "5",
            "--genomeChrBinNbits",
            "12",
            "--outFileNamePrefix",
            tmp_path / "index-",
        ],
    )
    reads = [tmp_path / "R1.fq", tmp_path / "R2.fq"]
    with reads[0].open("w") as r1, reads[1].open("w") as r2:
        for i, x in enumerate(positions):
            for k in range(24):
                seq = list(chrom[x - 25 : x + 35])
                if gt[i, 0] == 2 or (gt[i, 0] == 1 and k % 2):
                    seq[25] = next(b for b in "ACGT" if b != chrom[x])
                mate = chrom[x + 40 : x + 100].translate(str.maketrans("ACGT", "TGCA"))[
                    ::-1
                ]
                for stream, fastq in [(r1, "".join(seq)), (r2, mate)]:
                    stream.write(f"@r{i}_{k}\n{fastq}\n+\n" + "I" * len(fastq) + "\n")
    paths = {k: ports[k] for k in ("donor_vcf", "donor_vcf_index")}
    paths.update(star_index=index, read1=reads[0], read2=reads[1])
    if single_cell:
        ps = pytest.importorskip("pysam")
        rng = random.Random(31)
        cells = ["".join(rng.choices("ACGT", k=16)) for _ in range(8)]
        barcode_read = tmp_path / "barcode.fq"
        with ps.FastxFile(str(reads[0])) as src, barcode_read.open("w") as out:
            for i, rec in enumerate(src):
                seq = cells[i % len(cells)] + "".join(rng.choices("ACGT", k=12))
                out.write(f"@{rec.name}\n{seq}\n+\n" + "I" * len(seq) + "\n")
        wl, bc = tmp_path / "whitelist.tsv", tmp_path / "groups.tsv"
        wl.write_text("\n".join(cells) + "\n")
        bc.write_text("".join(f"{cell}\tG\n" for cell in cells))
        paths.update(read1=barcode_read, read2=reads[0], whitelist=wl, barcodes=bc)
    return paths, int((gt[:, 0] == 1).sum())


@pytest.mark.parametrize(
    ("mapper", "assay"),
    [("star_wasp", "bulk"), ("wasp2", "bulk"), ("star_wasp", "single_cell")],
)
def test_native_ase_bias_corrected_counts(tmp_path, mapper, assay):
    import subprocess

    tools = (
        "QTLtools",
        "STAR",
        "wasp2-map",
        "wasp2-count",
        "wasp2-analyze",
        "bcftools",
        "bedtools",
        "samtools",
    )
    if any(not shutil.which(tool) for tool in tools):
        pytest.skip("native STAR, QTLtools and WASP2 toolchain required")
    paths, heterozygous_sites = ase_fixture(
        tmp_path,
        lambda argv: subprocess.run(["STAR", *argv], cwd=tmp_path, check=True),
        single_cell=assay == "single_cell",
    )
    out = tmp_path / "out"
    out.mkdir()
    result = b11.execute(
        "ase_wasp2",
        paths,
        {"donor": "D0", "mapping_bias_control": mapper, "assay": assay},
        out,
    )
    assert result["phasing"]["phased_heterozygous_snvs"] == heterozygous_sites
    assert result["genotyping"]["mbv"]["report_sha256"]
    assert result["clinical_release_allowed"] is False
    assert result["status"] == "completed" and result["multiplicity"]["fitted"] > 0
    assert result["multiplicity"]["attempted"] == heterozygous_sites
    if mapper == "wasp2":
        audit = result["allele_swapping"]
        assert audit["verified_original_haplotypes_realigned"] == 720
        assert audit["incomplete_haplotype_sets"] == 0
    with (out / "imbalance.tsv").open() as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    assert len(rows) == heterozygous_sites
    fitted = [r for r in rows if r["fit_status"] == "fitted"]
    assert all(0 <= float(r["p_value"]) <= float(r["q_value"]) <= 1 for r in fitted)
    assert all(abs(float(r["mu"]) - 0.5) < 1e-3 for r in fitted)


NUMBAT_GENE_PROJECTION = """
suppressPackageStartupMessages(library(numbat))
g <- as.data.frame(numbat::gtf_hg38)
g <- g[!duplicated(g$gene) & g$CHROM %in% 1:12, ]
panel <- do.call(rbind, lapply(1:12, function(chr) {
  part <- g[g$CHROM == chr, ]
  part <- part[order(part$gene_start), ]
  part[round(seq(1L, nrow(part), length.out=50L)), ]
}))
write.table(panel, commandArgs(trailingOnly=TRUE)[1], sep="\t",
            row.names=FALSE, quote=FALSE)
"""


def numbat_fixture(tmp_path, export_genes):
    """Generate synthetic neutral and amplified clones on hg38 gene positions."""
    ps = pytest.importorskip("pysam")
    rng = np.random.default_rng(1043)
    panel = tmp_path / "genes.tsv"
    export_genes(panel)
    with panel.open() as stream:
        genes = list(csv.DictReader(stream, delimiter="\t"))
    expression = rng.uniform(0.6, 2, len(genes))
    ports = {
        "tumor_bam": tmp_path / "tumor.bam",
        "allele_counts": tmp_path / "alleles.tsv",
        "reference_expression": tmp_path / "reference.tsv",
    }
    header = {
        "HD": {"VN": "1.6"},
        "SQ": [{"SN": str(i), "LN": 300_000_000} for i in range(1, 23)],
        "RG": [{"ID": "r", "SM": "synthetic"}],
    }
    with (
        ps.AlignmentFile(str(ports["tumor_bam"]), "wb", header=header) as bam,
        ports["allele_counts"].open("w") as al,
        ports["reference_expression"].open("w") as ref,
    ):
        print("cell\tsnp_id\tCHROM\tPOS\tcM\tREF\tALT\tAD\tDP\tGT\tgene", file=al)
        print("gene\tneutral", file=ref)
        for gi, g in enumerate(genes):
            chrom = g["CHROM"]
            pos = int(g["gene_start"]) + 10
            print(g["gene"], expression[gi] / expression.sum(), sep="\t", file=ref)
            for ci in range(150):
                altered = chrom in {"1", "2", "3"} and ci >= 75
                cell = f"C{ci:04}"
                count = rng.poisson(expression[gi] * (1.7 if altered else 1.0))
                if count:
                    alt = rng.binomial(count, 0.29 if altered else 0.5)
                    print(
                        cell,
                        f"{chrom}_{pos}_A_C",
                        chrom,
                        pos,
                        pos / 1e6,
                        "A",
                        "C",
                        alt,
                        count,
                        "1|0",
                        g["gene"],
                        sep="\t",
                        file=al,
                    )
                for j in range(count):
                    read = ps.AlignedSegment()
                    read.reference_id, read.reference_start = int(chrom) - 1, pos - 1
                    read.mapping_quality, read.query_name = 60, f"r{gi}_{ci}_{j}"
                    read.query_sequence, read.cigarstring = "A" * 30, "30M"
                    read.set_tags(
                        [("GN", g["gene"]), ("CB", cell), ("UB", f"U{j}"), ("RG", "r")]
                    )
                    bam.write(read)
    return ports


@pytest.mark.parametrize(
    "field",
    [
        "pval",
        "fdr_pval",
        "mu",
        "alt_ll",
        "null_ll",
        "snp_count",
        "ref_count",
        "alt_count",
        "N",
        "lrt",
    ],
)
def test_ase_native_failures_remain_in_frozen_family(tmp_path, field):
    raw = tmp_path / "native.tsv"
    row = dict(
        region="valid",
        pval=".01",
        fdr_pval=".02",
        mu=".5",
        null_ll="-2",
        alt_ll="-1",
        snp_count="1",
        ref_count="4",
        alt_count="6",
        N="10",
        lrt="2",
    )
    with raw.open("w") as out:
        writer = csv.DictWriter(out, list(row), delimiter="\t")
        writer.writeheader()
        writer.writerow(row)
        writer.writerow({**row, "region": "bad", field: "nan"})
    family = [("", site) for site in ["valid", "bad", "absent"]]
    rows = b11._ase_statistics(raw, family, "BY")
    assert rows[0]["q_value"] == pytest.approx(0.055)
    assert [r["fit_status"] for r in rows] == [
        "fitted",
        "unestimable_or_failed",
        "unestimable_or_failed",
    ]
    assert all(r["p_value"] is None and r["mu"] is None for r in rows[1:])
    assert all(r["q_value"] is None for r in rows[1:])
    json.dumps(rows, allow_nan=False)


@pytest.mark.parametrize("method", ["BH", "BY", "holm"])
def test_flat_adr32_procedures(method):
    args = {
        "procedure": method,
        "dependence": "independence",
        "dependence_rationale": "Prespecified independent synthetic draws",
    }
    b11.QTLParameters(**args)
    b11.ASEParameters(donor="D1", **args)
    q = b11._adjust_attempts([0.01, 0.03, None], method)
    assert q[0] == pytest.approx(0.055 if method == "BY" else 0.03)
    if method == "holm":
        with pytest.raises(ValueError, match="20"):
            b11._adjust_attempts([0.1] * 21, method)


@pytest.mark.parametrize(
    "args",
    [
        {"procedure": "stageR_OFDR"},
        {"procedure": "BH"},
        {"procedure": "BH", "dependence": "independence"},
    ],
)
def test_adr32_missing_hierarchy_or_dependence_refuses(args):
    with pytest.raises(ValueError):
        b11.QTLParameters(**args)


def test_tumor_consensus_interval_validation(tmp_path):
    table = tmp_path / "segs_consensus_2.tsv"
    columns = "sample\tCHROM\tseg_start\tseg_end\tcnv_state\tcnv_state_post\n"
    table.write_text(columns + "\t1\t1\t100\tneu\tneu\n")
    assert b11._consensus_segments(tmp_path) == (table, 1)
    table.write_text(columns + "1\t1\t100\t10\tamp\tamp\n")
    with pytest.raises(ValueError, match="interval"):
        b11._consensus_segments(tmp_path)


def test_missing_changed_haplotype_fails_closed():
    import io

    ps = pytest.importorskip("pysam")
    header = ps.AlignmentHeader.from_dict({"SQ": [{"SN": "chr1", "LN": 1000}]})
    mates = {}
    for i, flag in enumerate((99, 147)):
        r = ps.AlignedSegment(header)
        r.query_name, r.flag = "fragment", flag
        r.reference_id, r.reference_start = 0, 30 * i
        r.cigarstring = "4M"
        r.query_sequence = "ACGT"
        r.query_qualities = ps.qualitystring_to_array("IIII")
        r.set_tag("NH", 1)
        mates[i] = r
    # At positions zero and one the read matches different donor haplotypes.
    # Neither phased sequence equals the omitted original.
    panel = {("chr1", 0): ("A", "T"), ("chr1", 1): ("G", "C")}
    emitted = b11._DiploidPair((0, 30), {0: ("AGGT", "ACGT")})
    with pytest.raises(ValueError, match="Missing changed haplotype"):
        b11._emit_verified_original(
            "fragment", emitted, mates, panel, [io.StringIO(), io.StringIO()]
        )


def test_all_unestimable_tensorqtl_abstains(tmp_path):
    pytest.importorskip("tensorqtl", exc_type=ImportError)
    if not shutil.which("QTLtools"):
        pytest.skip("native QTLtools unavailable")
    ports, *_ = _cohort_data(tmp_path)
    ports["phenotype_bed"].write_text(
        "#chr\tstart\tend\tphenotype_id\nchr1\t200\t201\tNO_GENE\n"
    )
    out = tmp_path / "res"
    out.mkdir()
    result = b11.execute("tensorqtl", ports, {"procedure": "holm"}, out)
    assert result["status"] == "abstained" and result["findings"] == [
        "no_estimable_qtl"
    ]
    assert result["rows"][0]["p_value"] is result["rows"][0]["q_value"] is None
    assert result["multiplicity"]["failed_or_missing"] == 1


def test_native_numbat_two_clones(tmp_path):
    import subprocess

    pytest.importorskip("pysam")
    if (
        not shutil.which("Rscript")
        or subprocess.run(
            [
                "Rscript",
                "--vanilla",
                "-e",
                'quit(status=!requireNamespace("numbat",quietly=TRUE))',
            ]
        ).returncode
    ):
        pytest.skip("native Numbat unavailable")

    def export(path):
        subprocess.run(
            ["Rscript", "--vanilla", "-e", NUMBAT_GENE_PROJECTION, path], check=True
        )

    ports = numbat_fixture(tmp_path, export)
    out = tmp_path / "out"
    out.mkdir()
    result = b11.execute(
        "somatic_rna",
        ports,
        {"kind": "inferred_cnvs", "matched_normal_present": False},
        out,
    )
    assert (
        result["status"] == "completed" and result["somatic_origin_confirmed"] is False
    )
    with (out / result["consensus_segments"]).open() as stream:
        segments = list(csv.DictReader(stream, delimiter="\t"))
    states = {row["CHROM"]: row["cnv_state_post"] for row in segments}
    assert all(states[str(i)] == ("amp" if i <= 3 else "neu") for i in range(1, 13))
