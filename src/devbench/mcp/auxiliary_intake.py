"""Privacy checks for native data passed to the mounted forensic/QC adapters."""

import gzip
import struct
from contextlib import ExitStack

import h5py

from devbench.core.hdf5_custody import validate_hdf5_tree

from ._sources import BLOCK, MAX_HEADER_BYTES, check_time, clinical


def _tenx_sensitive(stream):
    from devbench.core.tenx import _checked_matrix_axes

    with h5py.File(stream, "r") as handle:
        validate_hdf5_tree(handle)
        if set(handle) != {"matrix"}:
            return True
        group = handle["matrix"]
        _checked_matrix_axes(group, 128 * BLOCK)
        if any(clinical(key) for key in group) or any(
            clinical(key) for key in group["features"]
        ):
            return True
        # Feature/barcode metadata can carry identifiers in values as well as keys.
        for dataset in (
            group["barcodes"],
            group["features/id"],
            group["features/name"],
        ):
            for start in range(0, len(dataset), 1024):
                if any(clinical(v) for v in dataset.asstr()[start : start + 1024]):
                    return True
    return False


def _bam_sensitive(reader):
    if reader.read(4) != b"BAM\x01":
        return True
    size = struct.unpack("<i", reader.read(4))[0]
    if not 0 <= size <= MAX_HEADER_BYTES:
        return True
    text = reader.read(size)
    return len(text) != size or clinical(text.decode("utf-8"))


def _index_sensitive(reader, fmt):
    if reader.read(4) != (fmt.upper().encode("ascii") + b"\x01"):
        return True
    if fmt == "bai":
        return False
    # Tabix stores eight header integers ending in the reference-name byte
    # length. CSI places its optional auxiliary header after min_shift/depth.
    integers = 8 if fmt == "tbi" else 3
    size = struct.unpack("<" + "i" * integers, reader.read(4 * integers))[-1]
    if not 0 <= size <= MAX_HEADER_BYTES:
        return True
    header = reader.read(size)
    return len(header) != size or clinical(header.decode("ascii", errors="replace"))


def _text_sensitive(reader, fmt, until):
    for line in iter(lambda: reader.readline(MAX_HEADER_BYTES + 1), b""):
        check_time(until)
        if (
            len(line) > MAX_HEADER_BYTES
            or b"\0" in line
            or clinical(line.decode("utf-8"))
        ):
            return True
        if fmt == "vcf" and line.startswith(b"#CHROM\t"):
            return False
    return fmt == "vcf"


def _fastq_sensitive(reader, until):
    # Canonical four-line FASTQ records. Check identifiers and preserve read custody.
    seen = False
    while header := reader.readline(MAX_HEADER_BYTES + 1):
        check_time(until)
        seq, plus, qual = (reader.readline(MAX_HEADER_BYTES + 1) for _ in range(3))
        if (
            not header.startswith(b"@")
            or not plus.startswith(b"+")
            or max(map(len, (header, seq, plus, qual))) > MAX_HEADER_BYTES
            or not seq.strip()
            or len(seq.rstrip(b"\r\n")) != len(qual.rstrip(b"\r\n"))
        ):
            raise ValueError("Malformed FASTQ record")
        if clinical(header.decode("utf-8")) or clinical(plus.decode("utf-8")):
            return True
        seen = True
    if not seen:
        raise ValueError("Missing FASTQ records")
    return False


def auxiliary_sensitive(stream, fmt, until):
    """Unsupported/opaque native layouts retain local private custody."""
    try:
        if fmt in {"rds", "annoy", "pt", "majiq", "sql"}:
            # Binary reference internals cannot be screened for identifiers.
            return True
        if fmt == "h5":
            return _tenx_sensitive(stream)
        magic = stream.read(4)
        stream.seek(0)
        with ExitStack() as stack:
            reader = (
                stack.enter_context(gzip.GzipFile(fileobj=stream))
                if magic[:2] == b"\x1f\x8b"
                else stream
            )
            if fmt in {"fastq", "fq"}:
                return _fastq_sensitive(reader, until)
            if fmt == "bam":
                return _bam_sensitive(reader)
            if fmt in {"bai", "tbi", "csi"}:
                return _index_sensitive(reader, fmt)
            return _text_sensitive(reader, fmt, until)
    except (ValueError, KeyError, OSError, UnicodeError, struct.error, EOFError):
        return True


def splicing_measurement(profile, representation, until):
    """Recognize native measurement structure before advertising B4 to the caller."""
    import re
    from pathlib import Path

    from ._sources import pinned_file, text_input

    fmt = profile["format"]
    if representation != "raw_reads_or_droplets" or fmt not in {
        "counts",
        "tsv",
        "majiq",
    }:
        return None
    path = Path(profile["canonical_path"])
    with pinned_file(path, until, expected=profile["sha256"]) as (stream, _, _):
        if fmt == "majiq":
            from rna_kernels.bulk_splicing import _validate_majiq_build

            try:
                _validate_majiq_build(stream)
            except ValueError:
                return None
            return "majiq_build"
        magic = stream.read(2)
        stream.seek(0)
        with text_input(stream, magic == b"\x1f\x8b") as data:
            header = data.readline(MAX_HEADER_BYTES + 1).split()
            width = None
            for line in iter(lambda: data.readline(MAX_HEADER_BYTES + 1), ""):
                check_time(until)
                fields = line.split()
                match = (
                    re.fullmatch(r"[^:\s]+:(\d+):(\d+):[^:\s]+(?::[^:\s]+)?", fields[0])
                    if fields
                    else None
                )
                if (
                    len(line) > MAX_HEADER_BYTES
                    or not match
                    or int(match[1]) >= int(match[2])
                    or len(fields) < 3
                    or len(header) not in {len(fields), len(fields) - 1}
                    or (width is not None and len(fields) != width)
                    or not all(re.fullmatch(r"[0-9]{1,15}", v) for v in fields[1:])
                ):
                    return None
                width = len(fields)
    return "junction_counts" if width is not None else None


def extension_directory_sensitive(tree, fmt):
    """Apply the regular BAM/index header policy to every bound cohort member."""
    from ._sources import pinned_file, scoped_path

    star_names = {
        "Genome",
        "SA",
        "SAindex",
        "Log.out",
        "chrLength.txt",
        "chrName.txt",
        "chrNameLength.txt",
        "chrStart.txt",
        "exonGeTrInfo.tab",
        "exonInfo.tab",
        "geneInfo.tab",
        "genomeParameters.txt",
        "sjdbInfo.txt",
        "sjdbList.fromGTF.out.tab",
        "sjdbList.out.tab",
        "transcriptInfo.tab",
    }
    if fmt == "star_index" and not tree.top_names <= star_names:
        return True
    for name in tree.top_names:
        path = scoped_path(tree.path, name)
        if not path.is_file():
            return True
        if fmt == "star_index" and name in {"Genome", "SA", "SAindex"}:
            continue
        kind = path.suffix[1:] if fmt == "bam_cohort" else "txt"
        with pinned_file(path, tree.until) as (stream, _, _):
            if auxiliary_sensitive(stream, kind, tree.until):
                return True
    return False
