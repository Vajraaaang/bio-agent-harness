"""Mounted ADR-36 research workers. Native callers consume local projections only."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import itertools
import re
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from devbench.core._files import read_bounded_file
from devbench.core._hashing import canonical_sha256
from devbench.core.joint_bh import _adjust_flat
from rna_kernels.donor_forensics import _bulk
from rna_kernels.m2_contract import source_digest

COMPARATORS = {
    "jaxQTL": "10.1038/s41588-026-02830-5",
    "SAIGE-QTL": "10.1038/s41588-026-02798-2",
}
_TABLE_LIMIT = 32 << 20
_MAX_PAIRS = 100_000
_SAFE_DONOR = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"


class _Settings(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class _MultiplicitySettings(_Settings):
    procedure: Literal["BH", "BY", "holm", "stageR_OFDR"] = "BY"
    dependence: Literal[
        "independence", "positive_regression_dependence", "arbitrary_or_negative"
    ] = "arbitrary_or_negative"
    dependence_rationale: str | None = Field(default=None, max_length=2048)

    @model_validator(mode="after")
    def validate_procedure(self):
        if self.procedure == "stageR_OFDR":
            raise ValueError(
                "stageR_OFDR requires a frozen hierarchy and omnibus evidence"
            )
        if self.procedure == "BH" and (
            self.dependence == "arbitrary_or_negative"
            or not (self.dependence_rationale or "").strip()
        ):
            raise ValueError(
                "BH requires prespecified independence or PRDS and its rationale"
            )
        return self


class QTLParameters(_MultiplicitySettings):
    method: Literal["tensorQTL", "jaxQTL", "SAIGE-QTL"] = "tensorQTL"
    tier: Literal[1, 2] | None = None
    mode: Literal["cis", "trans"] = "cis"
    assay: Literal["bulk", "donor_pseudobulk"] = "bulk"
    window_bp: int = Field(default=1_000_000, ge=1, le=10_000_000)
    nperm: int = Field(default=1000, ge=100, le=10_000)
    seed: int = Field(default=1, ge=0, le=2**31 - 1)


class ASEParameters(_MultiplicitySettings):
    donor: str = Field(pattern="^" + _SAFE_DONOR + "$")
    assay: Literal["bulk", "single_cell"] = "bulk"
    mapping_bias_control: Literal["star_wasp", "wasp2"] = "star_wasp"


class SomaticParameters(_Settings):
    kind: Literal[
        "fusions",
        "rna_editing",
        "expressed_variants",
        "inferred_cnvs",
        "tumor_vs_normal_de",
    ]
    matched_normal_present: bool


def _ports(inputs, required):
    if set(inputs) != set(required):
        raise ValueError(f"Expected mounted ports {sorted(required)}")


def _run(command, scratch):
    executable = shutil.which(command[0])
    if executable is None:
        raise RuntimeError(f"Required native runtime unavailable: {command[0]}")
    subprocess.run(
        [executable, *command[1:]],
        cwd=scratch,
        check=True,
        timeout=14400,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    return source_digest(Path(executable).resolve())


def _read_table(path):
    data = read_bounded_file(path, _TABLE_LIMIT)
    header = next(csv.reader(io.StringIO(data.decode()), delimiter="\t"), [])
    if len(header) != len(set(header)) or not all(header):
        raise ValueError("Ambiguous table header")
    return pd.read_csv(io.BytesIO(data), sep="\t", dtype=str, keep_default_na=False)


def _covariates(paths):
    frames = []
    for key in ("genotype_pcs", "expression_covariates"):
        df = _read_table(paths[key]).set_index("donor")
        if df.shape[1] == 0 or not df.index.is_unique or df.empty:
            raise ValueError("Distinct donors and explicit covariate columns required")
        if not all(re.fullmatch(_SAFE_DONOR, name) for name in df.index):
            raise ValueError("Invalid donor identifier")
        frames.append(df.astype(float))
    pcs, cov = frames
    if set(pcs.index) != set(cov.index) or set(pcs.columns) & set(cov.columns):
        raise ValueError("Covariate cohorts or column names conflict")
    frame = pcs.join(cov)
    design = np.column_stack([np.ones(len(frame)), frame])
    if (
        not np.isfinite(design).all()
        or len(frame) <= design.shape[1] + 1
        or np.linalg.matrix_rank(design) != design.shape[1]
    ):
        raise ValueError("Covariate model is nonfinite, rank deficient or saturated")
    return frame


def _panel(paths, scratch):
    # Preserve the canonical VCF/index names required by native HTSlib tools.
    vcf = scratch / "panel.vcf.gz"
    vcf.symlink_to(paths["donor_vcf"])
    Path(str(vcf) + ".tbi").symlink_to(paths["donor_vcf_index"])
    return vcf


def _mbv(bam, vcf, donor, cohort, scratch):
    report = scratch / f"mbv-{donor}.tsv"
    digest = _run(
        ["QTLtools", "mbv", "--bam", bam, "--vcf", vcf, "--out", report], scratch
    )
    raw = read_bounded_file(report, _TABLE_LIMIT)
    observed = _bulk("qtltools_mbv", io.StringIO(raw.decode()), donor)
    if observed.status != "passed" or {d.donor for d in observed.per_donor} != cohort:
        raise ValueError(f"A1 QTLtools MBV failed cohort identity for {donor}")
    return {
        "report_sha256": hashlib.sha256(raw).hexdigest(),
        "executable_sha256": digest,
    }


def _positions(path):
    frame = _read_table(path)
    if list(frame) != ["#chr", "start", "end", "phenotype_id"]:
        raise ValueError("phenotype_bed requires a four-column BED of single-base TSSs")
    frame = frame.set_index("phenotype_id").rename(columns={"#chr": "chr"})
    start, end = frame.start.astype(int), frame.end.astype(int)
    if (
        frame.empty
        or len(frame) > _MAX_PAIRS
        or not frame.index.is_unique
        or "" in frame.index
        or (frame.chr == "").any()
        or (start < 0).any()
        or (end != start + 1).any()
    ):
        raise ValueError("Invalid TSS coordinates or gene identifiers")
    return frame.assign(pos=end)[["chr", "pos"]]


def _genotypes(vcf, donors):
    import pysam

    positions, values = {}, []
    with pysam.VariantFile(str(vcf)) as panel:
        if set(panel.header.samples) != set(donors):
            raise ValueError("Genotype and expression donor cohorts differ")
        for row in panel:
            if len(positions) * len(donors) >= 2_000_000:
                raise ValueError("Genotype panel exceeds bounded fit size")
            if not row.alts or len(row.alts) != 1:
                raise ValueError("Split multiallelic variants before eQTL fitting")
            key = f"{row.chrom}_{row.pos}_{row.ref}_{row.alts[0]}"
            if key in positions:
                raise ValueError("Repeated VCF locus and allele")
            calls = [row.samples[d].get("GT") for d in donors]
            if any(not gt or len(gt) != 2 or not set(gt) <= {0, 1} for gt in calls):
                raise ValueError("Complete diploid genotypes required")
            values.append([sum(gt) for gt in calls])
            positions[key] = (row.chrom, row.pos)
    if not values:
        raise ValueError("Empty genotype panel")
    variants = pd.DataFrame.from_dict(
        positions, orient="index", columns=["chrom", "pos"]
    )
    return pd.DataFrame(values, index=variants.index, columns=donors), variants


def _assigned_reads(records, pseudobulk, gene_tag):
    seen = set()
    for read in records:
        if read.flag & (4 | 256 | 512 | 2048) or not read.has_tag(gene_tag):
            continue
        gene = read.get_tag(gene_tag)
        if not gene or ";" in gene or (read.has_tag("NH") and read.get_tag("NH") != 1):
            continue
        if not pseudobulk:
            if not read.is_duplicate and (not read.is_paired or read.is_read1):
                yield gene, ""
        elif read.has_tag("CB") and read.has_tag("UB"):
            cell, umi = read.get_tag("CB"), read.get_tag("UB")
            key = (gene, cell, umi)
            if cell and umi and key not in seen:
                seen.add(key)
                if len(seen) > 2_000_000:
                    raise ValueError("Donor UMI inventory exceeds worker memory budget")
                yield gene, cell


def _bam_counts(bam, pseudobulk, gene_tag="GX"):
    import pysam

    with pysam.AlignmentFile(str(bam), "rb") as stream:
        counts = Counter(
            _assigned_reads(stream.fetch(until_eof=True), pseudobulk, gene_tag)
        )
    if not counts:
        raise ValueError("No uniquely gene-assigned fragments or tagged molecules")
    return counts


def _expression(paths, vcf, cov, pos, assay, scratch):
    expression, evidence = {}, {}
    cohort = set(cov.index)
    root = paths["rna_bams"]
    expected = {f"{d}.bam{suffix}" for d in cohort for suffix in ("", ".bai")}
    if {p.name for p in root.iterdir()} != expected:
        raise ValueError("RNA BAM/index inventory differs from the fitted donor cohort")
    for d in cov.index:
        bam = root / f"{d}.bam"
        evidence[d] = _mbv(bam, vcf, d, cohort, scratch)
        molecules = _bam_counts(bam, assay == "donor_pseudobulk")
        counts: Counter = Counter()
        for (gene, _), n in molecules.items():
            counts[gene] += n
        expression[d] = np.log1p(
            1e6 * np.array([counts[g] for g in pos.index]) / counts.total()
        )
        evidence[d]["rna_bam_sha256"] = source_digest(bam)
    return pd.DataFrame(expression, index=pos.index), evidence


def _estimable(frame, cov):
    design = np.column_stack([np.ones(len(cov)), cov])
    y = frame.to_numpy(dtype=float).T
    residual = y - design @ np.linalg.lstsq(design, y, rcond=None)[0]
    return np.linalg.norm(residual, axis=0) > 1e-6 * np.maximum(
        np.linalg.norm(y, axis=0), 1
    )


def _tensor_fit(g, variants, y, pos, cov, params):
    from tensorqtl import cis, trans

    if len(g) * len(pos) > _MAX_PAIRS:
        raise ValueError("Variant-by-phenotype inventory exceeds bounded worker size")
    near = (variants.chrom.to_numpy()[:, None] == pos.chr.to_numpy()) & (
        abs(variants.pos.to_numpy()[:, None] - pos.pos.to_numpy()) <= params.window_bp
    )
    if not set(pos.chr) & set(variants.chrom):
        raise ValueError("No shared contigs; check coordinate systems")
    _validate_family_size(
        params.procedure, len(pos) if params.mode == "cis" else int((~near).sum())
    )
    valid_g, valid_y = _estimable(g, cov), _estimable(y, cov)
    rows = []
    if params.mode == "cis":
        use_y = valid_y & near[valid_g, :].any(axis=0)
        calls = {}
        if use_y.any():
            fit = cis.map_cis(
                g[valid_g],
                variants[valid_g],
                y[use_y],
                pos[use_y],
                cov,
                beta_approx=False,
                nperm=params.nperm,
                seed=params.seed,
                window=params.window_bp,
                verbose=False,
            )
            calls = fit.to_dict(orient="index")
        for gene in pos.index:
            call = calls.get(gene, {})
            rows.append((gene, call.get("variant_id"), call.get("pval_perm")))
    else:
        candidates = np.argwhere(~near)
        if not len(candidates):
            raise ValueError("No trans hypotheses outside the cis window")
        p = pd.DataFrame(index=g.index, columns=y.index, dtype=float)
        if valid_g.any() and valid_y.any():
            fitted, _, _, _ = trans.map_trans(
                g[valid_g],
                y[valid_y],
                cov,
                return_sparse=False,
                maf_threshold=0,
                verbose=False,
            )
            p.loc[fitted.index, fitted.columns] = fitted
        rows = [(y.index[j], g.index[i], p.iat[i, j]) for i, j in candidates]
    return _multiplicity(rows, params.procedure)


def _validate_family_size(procedure, size):
    if procedure == "holm" and size > 20:
        raise ValueError(
            "ADR-32 primary Holm panels are limited to 20 attempted hypotheses"
        )


def _adjust_attempts(probabilities, procedure):
    _validate_family_size(procedure, len(probabilities))
    return _adjust_flat([1.0 if p is None else p for p in probabilities], procedure)


def _multiplicity_summary(params, total, fitted):
    return {
        "procedure": params.procedure,
        "dependence": params.dependence,
        "dependence_rationale": params.dependence_rationale,
        "assumption_source": "frozen_request" if params.dependence_rationale else None,
        "scope": "within_fit",
        "attempted": total,
        "fitted": fitted,
        "failed_or_missing": total - fitted,
        "cross_aim_release": False,
    }


def _multiplicity(rows, procedure="BY"):
    probabilities = []
    for _, _, value in rows:
        if value is None or not np.isfinite(value):
            probabilities.append(None)
        elif not 0 <= value <= 1:
            raise ValueError("Native solver returned an invalid probability")
        else:
            probabilities.append(float(value))
    qs = _adjust_attempts(probabilities, procedure)
    return [
        {
            "gene": gene,
            "variant": variant,
            "p_value": p,
            "q_value": None if p is None else max(p, q),
            "fit_status": "unestimable_or_failed" if p is None else "fitted",
        }
        for (gene, variant, _), p, q in zip(rows, probabilities, qs, strict=True)
    ]


def _tensor(paths, params, scratch):
    if params.method in COMPARATORS:
        if params.tier == 1:
            raise ValueError(
                "Tier 1 requires verified donor-permutation L2 U <= 0.075 "
                "and ADR-16 architecture parity"
            )
        _ports(paths, set())
        return {
            "status": "comparator_admitted",
            "lane": "E4",
            "tier": 2,
            "method": params.method,
            "doi": COMPARATORS[params.method],
            "native_fit_executed": False,
            "tier1_promoted": False,
        }
    if params.tier == 2:
        raise ValueError("tensorQTL is the primary B11 method")
    _ports(
        paths,
        {
            "donor_vcf",
            "donor_vcf_index",
            "rna_bams",
            "phenotype_bed",
            "genotype_pcs",
            "expression_covariates",
        },
    )
    cov, pos = _covariates(paths), _positions(paths["phenotype_bed"])
    vcf = _panel(paths, scratch)
    g, variants = _genotypes(vcf, cov.index)
    y, matches = _expression(paths, vcf, cov, pos, params.assay, scratch)
    rows = _tensor_fit(g, variants, y, pos, cov, params)
    fitted = sum(row["p_value"] is not None for row in rows)
    return {
        "status": "completed" if fitted else "abstained",
        "findings": [] if fitted else ["no_estimable_qtl"],
        "method": "tensorQTL",
        "version": version("tensorqtl"),
        "tier": 1,
        "evidence_level": "L1",
        "assay": params.assay,
        "mode": params.mode,
        "donor_matches": matches,
        "donor_count": len(cov),
        "rows": rows,
        "expression_scale": "log1p(CPM)",
        "covariates": list(cov.columns),
        "multiplicity": _multiplicity_summary(params, len(rows), fitted),
    }


def _ase_panel(vcf, donor, scratch):
    import pysam

    target = scratch / "phased.vcf"
    het = 0
    with pysam.VariantFile(str(vcf)) as panel:
        cohort = set(panel.header.samples)
        if donor not in cohort or len(cohort) < 2:
            raise ValueError("ASE requires the named donor and competing genotypes")
        panel.subset_samples([donor])
        with pysam.VariantFile(str(target), "w", header=panel.header) as out:
            for record in panel:
                alleles = record.alleles or ()
                if len(alleles) != 2 or not set(alleles) <= {"A", "C", "G", "T"}:
                    continue
                call = record.samples[donor]
                if set(call.get("GT") or ()) == {0, 1}:
                    if not call.phased or len(call["GT"]) != 2:
                        raise ValueError(
                            "A phased diploid donor GT is required for ASE"
                        )
                    out.write(record)
                    het += 1
    if not het:
        raise ValueError("No phased biallelic heterozygous SNVs")
    compressed = pysam.tabix_index(str(target), preset="vcf", keep_original=True)
    return target, Path(compressed), cohort, het


def _star(paths, reads, scratch, prefix, *, phased_vcf=None, single_cell=False):
    # For STARsolo the cDNA read precedes the barcode/UMI read.
    args = [
        "STAR",
        "--genomeDir",
        paths["star_index"],
        "--runThreadN",
        "1",
        "--readFilesIn",
        *reads,
        "--outSAMtype",
        "BAM",
        "SortedByCoordinate",
        "--outFileNamePrefix",
        scratch / prefix,
    ]
    tags = ["NH", "HI", "AS", "nM"]
    with reads[0].open("rb") as stream:
        compressed = stream.read(2) == b"\x1f\x8b"
    with reads[1].open("rb") as stream:
        if (stream.read(2) == b"\x1f\x8b") != compressed:
            raise ValueError("Inconsistent FASTQ compression")
    if compressed:
        args += ["--readFilesCommand", "gunzip", "-c"]
    if single_cell:
        args += [
            "--soloType",
            "CB_UMI_Simple",
            "--soloCBwhitelist",
            paths["whitelist"],
            "--soloCBlen",
            "16",
            "--soloUMIstart",
            "17",
            "--soloUMIlen",
            "12",
        ]
        tags += ["CB", "UB"]
    if phased_vcf:
        args += ["--varVCFfile", phased_vcf, "--waspOutputMode", "SAMtag"]
        tags += ["vG", "vA", "vW"]
    executable_hash = _run([*args, "--outSAMattributes", *tags], scratch)
    bam = scratch / (prefix + "Aligned.sortedByCoord.out.bam")
    return bam, executable_hash


def _filter_tags(bam, destination):
    import pysam

    passed = 0
    with (
        pysam.AlignmentFile(str(bam), "rb") as src,
        pysam.AlignmentFile(str(destination), "wb", template=src) as out,
    ):
        for read in src.fetch(until_eof=True):
            if read.has_tag("vW") and read.get_tag("vW") == 1:
                out.write(read)
                passed += 1
    if not passed:
        raise ValueError("No alignments passed STAR's allele-swap remapping test")
    return passed


_WASP_NAME = re.compile(r"(.+)_WASP_([0-9]+)_([0-9]+)_([12])_2")


def _wasp_name(name):
    match = _WASP_NAME.fullmatch(name)
    if not match or "_WASP_" in match[1]:
        raise ValueError("Unrecognized or ambiguous WASP2 diploid SNV identifier")
    return match[1], (int(match[2]), int(match[3])), int(match[4]) - 1


@dataclass
class _DiploidPair:
    positions: tuple[int, int]
    emitted: dict[int, tuple[str, str]]


def _emitted_pairs(reads):
    import pysam

    pairs: dict[str, _DiploidPair] = {}
    bases = 0
    with (
        pysam.FastxFile(str(reads[0])) as left,
        pysam.FastxFile(str(reads[1])) as right,
    ):
        for r1, r2 in zip(left, right, strict=True):
            name = r1.name.removesuffix("/1")
            if name != r2.name.removesuffix("/2"):
                raise ValueError("Unpaired WASP2 swap products")
            original, pos, phase = _wasp_name(name)
            pair = pairs.setdefault(original, _DiploidPair(pos, {}))
            if pair.positions != pos or phase in pair.emitted:
                raise ValueError("Repeated or ambiguous WASP2 haplotype")
            pair.emitted[phase] = (r1.sequence, r2.sequence)
            bases += len(r1.sequence) + len(r2.sequence)
            if len(pairs) > _MAX_PAIRS or bases > 32 << 20:
                raise ValueError("Swapped fragment inventory exceeds worker budget")
    return pairs


def _phased_bases(vcf, donor):
    import pysam

    alleles = {}
    with pysam.VariantFile(str(vcf)) as panel:
        for site in panel:
            key = (site.chrom, site.pos - 1)
            call = site.samples[donor]
            if key in alleles or not call.phased or set(call["GT"]) != {0, 1}:
                raise ValueError("Ambiguous phased heterozygous SNV")
            alleles[key] = call.alleles
            if len(alleles) > _MAX_PAIRS:
                raise ValueError("WASP2 phased panel exceeds worker budget")
    return alleles


def _mate_haplotypes(read, alleles):
    """Substitute only intersecting phased SNVs, then restore FASTQ strand."""
    if (
        not read.is_proper_pair
        or read.is_secondary
        or read.is_supplementary
        or not read.has_tag("NH")
        or read.get_tag("NH") != 1
        or 5 in dict(read.cigartuples or [])
    ):
        raise ValueError("WASP2 requires unique primary pairs without hard clipping")
    haps = [list(read.query_sequence), list(read.query_sequence)]
    overlap = 0
    for i, pos in read.get_aligned_pairs(matches_only=True):
        bases = alleles.get((read.reference_name, pos))
        if bases:
            overlap += 1
            haps[0][i], haps[1][i] = bases
    sequences = ["".join(hap) for hap in haps]
    if read.is_reverse:
        sequences = [
            seq.translate(str.maketrans("ACGTN", "TGCAN"))[::-1] for seq in sequences
        ]
    return sequences, overlap


def _emit_verified_original(name, pair, mates, alleles, streams):
    import pysam

    if set(mates) != {0, 1}:
        raise ValueError("Missing original mate for WASP2")
    haps, covered = zip(
        *[_mate_haplotypes(mates[k], alleles) for k in (0, 1)], strict=True
    )
    if not sum(covered):
        raise ValueError("WASP2 swap lacks a phased heterozygous site")
    expected = list(zip(*haps, strict=True))
    for phase, seqs in pair.emitted.items():
        if seqs != expected[phase]:
            raise ValueError(
                "Native WASP2 sequence conflicts with the donor haplotypes"
            )
    missing = set(range(2)) - pair.emitted.keys()
    for phase in missing:
        if expected[phase] != tuple(mates[i].get_forward_sequence() for i in (0, 1)):
            raise ValueError(
                "Missing changed haplotype cannot be recovered from original BAM"
            )
        first, second = pair.positions
        label = f"{name}_WASP_{first}_{second}_{phase + 1}_2"
        for i, stream in enumerate(streams):
            qualities = pysam.array_to_qualitystring(mates[i].get_forward_qualities())
            stream.write(f"@{label}/{i + 1}\n{expected[phase][i]}\n+\n{qualities}\n")
    return len(missing)


def _complete_wasp_pairs(reads, bam, vcf, donor, scratch):
    """Re-align unchanged original reads only when independently sequence-verified."""
    import pysam

    pairs = _emitted_pairs(reads)
    alleles = _phased_bases(vcf, donor)
    completed = [scratch / f"complete-r{i}.fq" for i in (1, 2)]
    for src, target in zip(reads, completed, strict=True):
        with src.open("rb") as test:
            unpack = gzip.open if test.read(2) == b"\x1f\x8b" else open
        with unpack(src, "rb") as stream, target.open("wb") as dest:
            shutil.copyfileobj(stream, dest)
    pending: dict[str, dict] = {}
    origins: dict[str, tuple] = {}
    recovered = 0
    with (
        completed[0].open("a") as left,
        completed[1].open("a") as right,
        pysam.AlignmentFile(str(bam), "rb") as source,
    ):
        for read in source.fetch(until_eof=True):
            name = read.query_name
            if name not in pairs:
                continue
            i = 0 if read.is_read1 else 1
            mates = pending.setdefault(name, {})
            pair = pairs[name]
            if (
                name in origins
                or i in mates
                or read.reference_start != pair.positions[i]
            ):
                raise ValueError("WASP2 source alignment identity mismatch")
            mates[i] = read
            if len(mates) == 2:
                recovered += _emit_verified_original(
                    name, pair, mates, alleles, (left, right)
                )
                origins[name] = tuple(_locus(mates[k]) for k in (0, 1))
                del pending[name]
    if pending or origins.keys() != pairs.keys():
        raise ValueError("Incomplete original BAM fragment inventory for WASP2")
    if any(len(pair.emitted) != 2 for pair in _emitted_pairs(completed).values()):
        raise ValueError("Incomplete diploid WASP2 realignment input")
    return completed, recovered, origins, alleles


def _locus(read):
    return (
        read.reference_name,
        read.reference_start,
        read.is_reverse,
        read.cigarstring,
    )


def _audit_remapping(remapped, filtered, origins, alleles):
    import pysam

    verified = Counter()
    invalid = set()
    with pysam.AlignmentFile(str(remapped), "rb") as source:
        for read in source.fetch(until_eof=True):
            name, _, phase = _wasp_name(read.query_name)
            mate = 0 if read.is_read1 else 1
            if (
                name not in origins
                or not read.is_proper_pair
                or not read.has_tag("NH")
                or read.get_tag("NH") != 1
                or _locus(read) != origins[name][mate]
            ):
                invalid.add(name)
            verified[name, phase, mate] += 1
    with pysam.AlignmentFile(str(filtered), "rb") as accepted:
        for read in accepted.fetch(until_eof=True):
            name = read.query_name
            if name not in origins and any(
                (read.reference_name, pos) in alleles
                for pos in read.get_reference_positions()
            ):
                raise ValueError(
                    "Untested fragment overlaps a phased variant in filtered BAM"
                )
            if name in origins and (
                name in invalid
                or any(
                    verified[name, phase, mate] != 1
                    for phase, mate in itertools.product(range(2), repeat=2)
                )
            ):
                raise ValueError(
                    "Native WASP2 accepted an ambiguous or incomplete realignment"
                )


def _wasp_remap(paths, bam, vcf, donor, dest, scratch):
    swap = scratch / "swap"
    swap.mkdir()
    tool_hash = _run(
        ["wasp2-map", "make-reads", bam, vcf, "-s", donor, "-o", swap], scratch
    )

    def only(pattern):
        hits = list(swap.glob(pattern))
        if len(hits) != 1 or hits[0].stat().st_size == 0:
            raise ValueError("Missing or ambiguous WASP2 swapped-read product")
        return hits[0]

    reads = [only("*_swapped_alleles_r1.fq*"), only("*_swapped_alleles_r2.fq*")]
    completed, recovered, origins, alleles = _complete_wasp_pairs(
        reads, bam, vcf, donor, scratch
    )
    metadata = only("*_wasp_data_files.json")
    remapped, _ = _star(paths, completed, scratch, "remapped-")
    _run(
        ["wasp2-map", "filter-remapped", remapped, "-j", metadata, "-o", dest], scratch
    )
    _audit_remapping(remapped, dest, origins, alleles)
    return {
        "incomplete_haplotype_sets": 0,
        "verified_original_haplotypes_realigned": recovered,
        "original_bam_sha256": source_digest(bam),
        "phased_vcf_sha256": source_digest(vcf),
        "realignment_fastq_sha256": [source_digest(p) for p in completed],
        "native_steps": ["wasp2-map make-reads", "STAR", "wasp2-map filter-remapped"],
        "wasp2_map_sha256": tool_hash,
        "swapped_fastq_sha256": [source_digest(p) for p in reads],
        "remapped_bam_sha256": source_digest(remapped),
    }


def _barcode_groups(path):
    cells = {}
    for line in read_bounded_file(path, _TABLE_LIMIT).decode().splitlines():
        fields = line.split("\t")
        if (
            len(fields) != 2
            or fields[0] in cells
            or not fields[0]
            or not re.fullmatch(_SAFE_DONOR, fields[1])
        ):
            raise ValueError(
                "Expected distinct barcode and group pairs without a header"
            )
        cells[fields[0]] = fields[1]
    if not cells:
        raise ValueError("Empty single-cell barcode inventory")
    return cells


def _single_cell_count_args(paths, vcf, scratch):
    import pysam

    cells = _barcode_groups(paths["barcodes"])
    barcodes = scratch / "called-barcodes.tsv"
    barcodes.write_text("\n".join(cells) + "\n")
    sites = scratch / "sites.bed"
    with pysam.VariantFile(str(vcf)) as panel, sites.open("w") as out:
        for site in panel:
            out.write(f"{site.chrom}\t{site.pos - 1}\t{site.pos}\n")
    return [barcodes, "--feature", sites]


def _combine_single_cell_results(scratch, combined):
    tables = []
    bytes_read = 0
    for path in sorted(scratch.glob("imbalance_*.tsv")):
        bytes_read += path.stat().st_size
        if bytes_read > _TABLE_LIMIT:
            raise ValueError("WASP2 single-cell result exceeds worker budget")
        if path.stat().st_size > 1:
            table = _read_table(path)
            tables.append(
                table.assign(barcode_group=path.stem.removeprefix("imbalance_"))
            )
    if tables:
        pd.concat(tables, ignore_index=True).to_csv(combined, sep="\t", index=False)
    else:
        combined.touch()


def _analysis_genotypes(raw, phased, donor, dest):
    """Verify the WASP2 base-encoded GT against the phased donor VCF before recoding."""
    import anndata
    import pysam

    data = anndata.read_h5ad(raw)
    panel = {}
    with pysam.VariantFile(str(phased)) as source:
        for variant in source:
            call = variant.samples[donor]
            if not call.phased or len(variant.alleles) != 2:
                raise ValueError("Phased biallelic genotype required")
            key = (str(variant.chrom), int(variant.pos), *variant.alleles)
            if key in panel:
                raise ValueError("Duplicate phased variant")
            panel[key] = tuple(call["GT"])
    encoded = []
    for chrom, pos, ref, alt, observed in data.obs[
        ["chrom", "pos", "ref", "alt", donor]
    ].itertuples(index=False, name=None):
        gt = panel[(str(chrom), int(pos), str(ref), str(alt))]
        indices = "|".join(map(str, gt))
        bases = "|".join((ref, alt)[i] for i in gt)
        if observed not in (indices, bases):
            raise ValueError("WASP2 count and phased VCF disagree")
        encoded.append(indices)
    data.obs[donor] = encoded
    data.write_h5ad(dest)


def _ase_inventory(phased, barcode_map):
    import pysam

    groups = {""}
    if barcode_map is not None:
        groups = set(_barcode_groups(barcode_map).values())
    sites = []
    with pysam.VariantFile(str(phased)) as panel:
        for rec in panel:
            # Native bulk Rust labels regions from the 1-based count-table "pos".
            # SC labels them from the 0-based site BED passed to count-variants-sc.
            start = rec.pos if barcode_map is None else rec.pos - 1
            sites.append(f"{rec.chrom}_{start}_{start + 1}")
            if len(sites) * len(groups) > _MAX_PAIRS:
                raise ValueError(
                    "ASE region-by-group family exceeds bounded worker budget"
                )
    if len(set(sites)) != len(sites):
        raise ValueError("ASE requires distinct biallelic variant coordinates")
    return list(itertools.product(sorted(groups), sites))


def _finite_native(row, column):
    try:
        value = float(row[column])
    except (ValueError, KeyError, TypeError):
        return None
    return value if np.isfinite(value) else None


def _valid_bulk_statistics(row, delta_ll):
    counts = [_finite_native(row, k) for k in ("ref_count", "alt_count", "N")]
    if any(n is None or n < 0 or not n.is_integer() for n in counts):
        return False
    ref, alt, total = counts
    lrt = _finite_native(row, "lrt")
    return (
        total > 0
        and ref + alt == total
        and lrt is not None
        and lrt >= -1e-8
        and np.isclose(lrt, 2 * delta_ll, rtol=1e-5, atol=1e-7)
    )


def _ase_estimate(row):
    # Both WASP2 outputs expose these quantities. Rust bulk and Python SC have
    # different count columns and both must support at least one tested SNV.
    fields = ("pval", "fdr_pval", "mu", "null_ll", "alt_ll")
    values = {key: _finite_native(row, key) for key in fields}
    if any(x is None for x in values.values()):
        return None
    p, q, mu, null, alt = (values[key] for key in fields)
    if not (0 <= p <= 1 and 0 <= q <= 1 and p <= q + 1e-12 and 0 <= mu <= 1):
        return None
    if alt + 1e-8 * max(1, abs(null)) < null:
        return None
    if "snp_count" in row and not _valid_bulk_statistics(row, alt - null):
        return None
    count = _finite_native(row, "snp_count" if "snp_count" in row else "num_snps")
    if count is None or count < 1 or not count.is_integer():
        return None
    return {
        "p_value": p,
        "native_fdr_pval": q,
        "mu": mu,
        "null_ll": null,
        "alt_ll": alt,
        "snp_count": int(count),
    }


def _ase_statistics(native, inventory, procedure):
    if native.stat().st_size > _TABLE_LIMIT:
        raise ValueError("WASP2 result exceeds table budget")
    estimates = {}
    expected = set(inventory)
    if read_bounded_file(native, _TABLE_LIMIT).strip():
        for row in _read_table(native).to_dict("records"):
            key = (row.get("barcode_group", ""), row.get("region"))
            if key not in expected or key in estimates:
                raise ValueError("Unexpected or duplicated WASP2 group/region")
            estimates[key] = _ase_estimate(row)
    failed = dict.fromkeys(
        ("p_value", "native_fdr_pval", "mu", "null_ll", "alt_ll", "snp_count")
    )
    rows = [
        {
            "barcode_group": group,
            "region": site,
            **(estimates.get((group, site)) or failed),
        }
        for group, site in inventory
    ]
    adjusted = _adjust_attempts([r["p_value"] for r in rows], procedure)
    for row, q in zip(rows, adjusted, strict=True):
        p = row["p_value"]
        row.update(
            q_value=None if p is None else max(q, p),
            fit_status="unestimable_or_failed" if p is None else "fitted",
        )
    return rows


def _ase(paths, params, scratch, outputs):
    sc = params.assay == "single_cell"
    required = {"read1", "read2", "donor_vcf", "donor_vcf_index", "star_index"}
    _ports(paths, required | ({"barcodes", "whitelist"} if sc else set()))
    if sc and params.mapping_bias_control != "star_wasp":
        raise ValueError("Single-cell 10x v3 uses STAR+WASP to preserve CB/UB tags")
    import pysam

    vcf = _panel(paths, scratch)
    phased, compressed, cohort, het = _ase_panel(vcf, params.donor, scratch)
    native_star = params.mapping_bias_control == "star_wasp"
    inventory = _ase_inventory(phased, paths.get("barcodes"))
    _validate_family_size(params.procedure, len(inventory))
    reads = [paths["read2"], paths["read1"]] if sc else [paths["read1"], paths["read2"]]
    bam, star_sha = _star(
        paths,
        reads,
        scratch,
        "first-",
        phased_vcf=phased if native_star else None,
        single_cell=sc,
    )
    pysam.index(str(bam))
    match = _mbv(bam, vcf, params.donor, cohort, scratch)
    filtered = scratch / "accepted.bam"
    if native_star:
        swap = {
            "star_option": "--waspOutputMode SAMtag",
            "required_vW": 1,
            "passed_alignments": _filter_tags(bam, filtered),
        }
    else:
        swap = _wasp_remap(paths, bam, compressed, params.donor, filtered, scratch)
    pysam.index(str(filtered))
    counts = scratch / ("counts.h5ad" if sc else "counts.tsv")
    ai = scratch / "imbalance.tsv"
    count_cmd = (
        [
            "count-variants-sc",
            filtered,
            compressed,
            *_single_cell_count_args(paths, compressed, scratch),
            "--samples",
            params.donor,
            "--out_file",
            counts,
        ]
        if sc
        else ["count-variants", filtered, compressed, "-s", params.donor, "-o", counts]
    )
    analyze_cmd = (
        [
            "find-imbalance-sc",
            counts,
            paths["barcodes"],
            "--sample",
            params.donor,
            "-o",
            ai,
        ]
        if sc
        else ["find-imbalance", counts, "-o", ai]
    )
    count_hash = _run(["wasp2-count", *count_cmd], scratch)
    if sc:
        typed = scratch / "verified-genotypes.h5ad"
        _analysis_genotypes(counts, phased, params.donor, typed)
        analyze_cmd[1] = typed
    analyze_hash = _run(["wasp2-analyze", *analyze_cmd], scratch)
    if counts.stat().st_size <= 0:
        raise ValueError("WASP2 did not emit allele counts")
    if sc:
        _combine_single_cell_results(scratch, ai)
    rows = _ase_statistics(ai, inventory, params.procedure)
    fitted = sum(row["p_value"] is not None for row in rows)
    findings = []
    if not fitted:
        findings.append("no_estimable_allelic_imbalance")
    shutil.copyfile(counts, outputs / counts.name)
    if not findings:
        pd.DataFrame(rows).to_csv(outputs / ai.name, sep="\t", index=False)
    return {
        "status": "abstained" if findings else "completed",
        "findings": findings,
        "multiplicity": _multiplicity_summary(
            params, len(rows), 0 if findings else fitted
        ),
        "evidence_level": "L1",
        "assay": params.assay,
        "method": params.mapping_bias_control,
        "allele_swapping": swap,
        "genotyping": {
            "sample": params.donor,
            "full_panel_sha256": source_digest(paths["donor_vcf"]),
            "mbv": match,
        },
        "phasing": {
            "phased_heterozygous_snvs": het,
            "source": "diploid VCF GT",
            "selected_vcf_sha256": source_digest(phased),
        },
        "filtered_bam_sha256": source_digest(filtered),
        "star_sha256": star_sha,
        "count_executable_sha256": count_hash,
        "analyze_executable_sha256": analyze_hash,
        "allele_counts": counts.name,
        "imbalance_results": None if findings else ai.name,
        "claim_scope": "execution_only"
        if findings
        else "within_sample_allelic_imbalance",
    }


def _normal(paths, donor):
    if "matched_normal" not in paths:
        return "tumor_only_RNA_somatic_origin_unconfirmed"
    normal = _read_table(paths["matched_normal"])
    if (
        normal.empty
        or "donor" not in normal
        or set(normal.donor) != {donor}
        or "sample" not in normal
        or not all(normal["sample"])
    ):
        raise ValueError("Matched-normal sample and donor declaration must match tumor")
    return "declared_matched_normal_supplied_somatic_origin_unconfirmed"


_NUMBAT = """
args <- commandArgs(trailingOnly=TRUE)
suppressPackageStartupMessages(library(numbat))
m <- as(Matrix::readMM(args[1]), "CsparseMatrix")
rownames(m) <- readLines(args[2])
colnames(m) <- readLines(args[3])
ref <- as.matrix(read.delim(args[4], row.names=1, check.names=FALSE))
allele <- read.delim(args[5], check.names=FALSE)
needed <- c("cell","snp_id","CHROM","POS","cM","REF","ALT","AD","DP","GT","gene")
stopifnot(all(needed %in% names(allele)), nrow(allele) > 0L,
          all(allele$cell %in% colnames(m)), all(is.finite(ref)), all(ref >= 0),
          all(is.finite(allele$AD)), all(is.finite(allele$DP)),
          all(allele$AD >= 0 & allele$AD <= allele$DP),
          all(allele$GT %in% c("1|0", "0|1")), any(rownames(ref) %in% rownames(m)))
numbat::run_numbat(m, ref, allele, genome="hg38", ncores=1, plot=FALSE,
                   out_dir=args[6])
"""


def _consensus_segments(folder):
    candidates = {}
    for path in folder.glob("segs_consensus_*.tsv*"):
        match = re.fullmatch(r"segs_consensus_(\d+)\.tsv(?:\.gz)?", path.name)
        if match:
            iteration = int(match[1])
            if iteration in candidates:
                raise ValueError("Duplicate Numbat consensus iteration")
            candidates[iteration] = path
    if not candidates:
        raise ValueError("Numbat emitted no consensus segment table")
    path = candidates[max(candidates)]
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as f:
        raw = f.read(_TABLE_LIMIT + 1)
    if len(raw) > _TABLE_LIMIT:
        raise ValueError("Numbat consensus output exceeds bounded table size")
    table = pd.read_csv(io.BytesIO(raw), sep="\t", dtype=str, keep_default_na=False)
    cols = {"sample", "CHROM", "seg_start", "seg_end", "cnv_state", "cnv_state_post"}
    if (
        table.empty
        or not cols <= set(table.columns)
        or (table[sorted(cols - {"sample"})] == "").any().any()
    ):
        raise ValueError("Missing Numbat consensus interval or state")
    start, end = table.seg_start.astype(int), table.seg_end.astype(int)
    if (start < 1).any() or (start > end).any():
        raise ValueError("Invalid Numbat interval")
    return path, len(table)


def _numbat(paths, scratch, outputs):
    import pysam
    from scipy.io import mmwrite
    from scipy.sparse import coo_matrix

    bam = paths["tumor_bam"]
    with pysam.AlignmentFile(str(bam), "rb") as src:
        names = {rg.get("SM") for rg in src.header.to_dict().get("RG", [])}
    if len(names) != 1 or not all(names):
        raise ValueError(
            "Numbat requires one tumor donor in the BAM read-group metadata"
        )
    donor = names.pop()
    disclosure = _normal(paths, donor)
    counts = _bam_counts(bam, True, gene_tag="GN")
    genes, cells = (sorted({k[i] for k in counts}) for i in (0, 1))
    gi, ci = ({name: i for i, name in enumerate(axis)} for axis in (genes, cells))
    loc = ([gi[g] for g, _ in counts], [ci[c] for _, c in counts])
    m = coo_matrix((list(counts.values()), loc), shape=(len(genes), len(cells)))
    mtx = scratch / "counts.mtx"
    mmwrite(mtx, m, symmetry="general")
    axes = [scratch / "genes.txt", scratch / "cells.txt"]
    for path, axis in zip(axes, (genes, cells), strict=True):
        if any("\n" in item or "\r" in item for item in axis):
            raise ValueError("Invalid count matrix axis")
        path.write_text("\n".join(axis) + "\n")
    if any(
        paths[k].stat().st_size > 64 << 20
        for k in ("reference_expression", "allele_counts")
    ):
        raise ValueError("Numbat requires bounded uncompressed input tables")
    out = scratch / "numbat"
    _run(
        [
            "Rscript",
            "--vanilla",
            "-e",
            _NUMBAT,
            mtx,
            *axes,
            paths["reference_expression"],
            paths["allele_counts"],
            out,
        ],
        scratch,
    )
    segment, segment_count = _consensus_segments(out)
    shutil.copyfile(segment, outputs / segment.name)
    return {
        "method": "Numbat",
        "consensus_segments": segment.name,
        "segment_count": segment_count,
        "claim_scope": "RNA_inferred_CNV",
        "origin_disclosure": disclosure,
    }


def _somatic(paths, params, scratch, outputs):
    if params.kind == "tumor_vs_normal_de":
        raise ValueError("Tumor-versus-normal differential expression belongs to B1")
    required = (
        {"tumor_bam", "allele_counts", "reference_expression"}
        if params.kind == "inferred_cnvs"
        else {"candidates"}
    )
    _ports(
        paths,
        required | ({"matched_normal"} if params.matched_normal_present else set()),
    )
    if params.kind == "inferred_cnvs":
        result = _numbat(paths, scratch, outputs)
    else:
        table = _read_table(paths["candidates"])
        required_cols = {"donor", "event_id", "kind", "supporting_reads"}
        if not required_cols <= set(table.columns) or table.empty:
            raise ValueError(
                "Require an identified RNA event and observed read support"
            )
        if (
            set(table.kind) != {params.kind}
            or len(set(table.donor)) != 1
            or not all(table.donor)
            or not table.event_id.is_unique
            or not all(table.event_id)
            or not table.supporting_reads.str.fullmatch(r"[1-9][0-9]*").all()
        ):
            raise ValueError("Invalid RNA candidate type, donor, identity or support")
        result = {
            "method": "supplied_candidate_review",
            "candidate_count": len(table),
            "claim_scope": "supplied_RNA_candidate_observations",
            "origin_disclosure": _normal(paths, table.donor.iloc[0]),
        }
    return {
        **result,
        "status": "completed",
        "evidence_level": "L1",
        "kind": params.kind,
        "matched_normal_present": params.matched_normal_present,
        "somatic_origin_confirmed": False,
    }


def execute(
    operation: str, inputs: dict[str, Path], parameters: dict, outputs: Path
) -> dict:
    """Run in the admitted offline image; outputs is an empty worker-owned directory."""
    models: dict[str, type[_Settings]] = {
        "tensorqtl": QTLParameters,
        "ase_wasp2": ASEParameters,
        "somatic_rna": SomaticParameters,
    }
    if operation not in models:
        raise ValueError("Unknown B11 operation")
    if not outputs.is_dir() or any(outputs.iterdir()):
        raise ValueError("B11 worker requires an empty output directory")
    params = models[operation].model_validate(parameters)
    hashes = {key: source_digest(path) for key, path in inputs.items()}
    with TemporaryDirectory(dir=outputs) as tmp:
        scratch = Path(tmp)
        if operation == "tensorqtl":
            result = _tensor(inputs, params, scratch)
        elif operation == "ase_wasp2":
            result = _ase(inputs, params, scratch, outputs)
        else:
            result = _somatic(inputs, params, scratch, outputs)
    return {
        **result,
        "operation": operation,
        "input_sha256": hashes,
        "parameters_sha256": canonical_sha256(params.model_dump(mode="json")),
        "clinical_release_allowed": False,
    }
