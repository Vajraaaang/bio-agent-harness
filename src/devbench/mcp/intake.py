"""Read-only input inspection and revision-fenced investigation admission."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from contextlib import contextmanager
from itertools import batched
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from devbench.core.count_forensics import CountDistribution
from devbench.engine.workflow_operations import OperationBlocked

from ._inspection import (
    CountInspection,
    axes,
    file_profile,
    mtx_profile,
    raw_declared,
    unassessed,
)
from ._sources import (
    BLOCK,
    PRIVATE,
    QUOTA,
    SCOPE,
    DirectoryInventory,
    canonical,
    check_time,
    clinical,
    deadline,
    pinned_file,
    scoped_path,
)

PUBLIC = {"public", "synthetic"}
_AUXILIARY_FORMATS = {
    "fastq",
    "fq",
    "gtf",
    "counts",
    "majiq",
    "sql",
    "bam",
    "bai",
    "vcf",
    "tbi",
    "csi",
    "fa",
    "fasta",
    "rds",
    "annoy",
    "pt",
    "fai",
    "bed",
    "txt",
    "ud",
    "mu",
    "h5",
}
_FILE_TYPES = _AUXILIARY_FORMATS | {
    "csv",
    "tsv",
    "parquet",
    "h5ad",
    "h5mu",
    "json",
    "mtx",
}
_KINDS = {
    "expression": "expression_matrix",
    "spatial": "expression_matrix",
    "metadata": "metadata",
    "manifest": "metadata",
    "reference": "reference",
}


def _confirmed_private(root, entry):
    terms = (root / entry["path"]).parts
    return (
        entry.get("clinical_metadata", False)
        or entry.get("data_classification", "unclassified") in {"private", "clinical"}
        or any(map(clinical, terms))
    )


def _known_private(root, entry):
    return (
        _confirmed_private(root, entry)
        or entry.get("data_classification", "unclassified") not in PUBLIC
    )


def _file_format(path, hidden=False):
    fmt = path.with_suffix("").suffix if path.suffix == ".gz" else path.suffix
    fmt = fmt.casefold().removeprefix(".")
    if fmt not in _FILE_TYPES:
        if hidden:
            return "opaque"
        raise OperationBlocked("invalid_request")
    return fmt


def _store_format(tree, hidden=False):
    from .intake_zarr import mudata_modalities

    if mudata_modalities(tree):
        return "mudata_zarr"
    if {"Genome", "SA", "SAindex", "genomeParameters.txt"} <= tree.top_names:
        return "star_index"
    if tree.top_names and all(n.endswith((".bam", ".bam.bai")) for n in tree.top_names):
        return "bam_cohort"
    if tree.mtx_members:
        return "10x_mtx"
    if {"tables", "images", "points", "shapes", "labels"} & tree.top_names:
        return "spatialdata_zarr"
    if tree.metadata and {".zgroup", ".zattrs", "zarr.json"} & tree.top_names:
        return "zarr"
    if {"__tiledb_group.tdb", "__group", "__meta"} & tree.top_names:
        return "tiledbsoma"
    if hidden:
        return "opaque"
    raise ValueError("Unsupported directory store")


class _LocalArrayStore(Mapping):
    """Zarr opens only checked numeric arrays using descriptor-bound regular files."""

    def __init__(self, tree):
        self.tree = tree

    def __getitem__(self, key):
        if key in self.tree.metadata:
            return canonical(self.tree.metadata[key])
        if key not in self.tree.array_chunks:
            raise KeyError(key)
        physical = getattr(self.tree, "chunk_paths", {}).get(key, key)
        path = scoped_path(self.tree.path, physical)
        sha = self.tree.array_chunks[key]
        with pinned_file(path, self.tree.until, expected=sha) as (stream, _, size):
            part = getattr(self.tree, "chunk_slices", {}).get(key)
            if part is None:
                start, length = 0, size
            else:
                start, length = part
            if length > 32 * BLOCK:
                raise OperationBlocked(QUOTA)
            stream.seek(start)
            data = stream.read(length)
            if len(data) != length:
                raise OperationBlocked("plan_identity_mismatch")
            return data

    def __iter__(self):
        return iter(self.tree.array_chunks.keys() | self.tree.metadata.keys())

    def __len__(self):
        return len(self.tree.array_chunks.keys() | self.tree.metadata.keys())

    def __contains__(self, key):
        return key in self.tree.metadata or key in self.tree.array_chunks


def _safe_zarr(tree, path):
    import zarr

    meta = tree.metadata.get(f"{path}/.zarray")
    if meta is None:
        return None
    dtype = np.dtype(meta["dtype"])
    chunks = meta["chunks"]
    codecs = [meta.get("compressor"), *(meta.get("filters") or [])]
    if (
        dtype.kind not in "iuf"
        or dtype.hasobject
        or math.prod(chunks) * dtype.itemsize > 8 * BLOCK
        or any(
            c and c.get("id") not in {"blosc", "gzip", "zlib", "zstd", "lz4", "shuffle"}
            for c in codecs
        )
    ):
        return None
    store = zarr.storage.KVStore(_LocalArrayStore(tree))
    return zarr.open_array(store, path=path, mode="r")


def _zarr_axes(tree, inspect_layers):
    metadata = tree.metadata
    array_header = metadata.get("X/.zarray") or metadata.get("X/zarr.json") or {}
    attrs = metadata.get("X/.zattrs", {})
    shape = attrs.get("shape") or array_header.get("shape")
    if not shape or len(shape) != 2:
        shape = (None, None)

    def children(group):
        return sorted(
            {
                key.split("/")[1]
                for key in metadata
                if key.startswith(group + "/")
                and len(key.split("/")) > 2
                and not key.split("/")[1].startswith(".")
            }
        )

    def columns(name):
        record = metadata.get(name + "/.zattrs", {})
        return record.get(
            "column-order",
            [c for c in children(name) if c != record.get("_index", "_index")],
        )

    return axes(
        *shape,
        obs=columns("obs"),
        var=columns("var"),
        layers=children("layers") if inspect_layers else (),
        obsm=children("obsm"),
    )


def _zarr_forensics(tree, dimensions):
    n, m = dimensions["observations"], dimensions["features"]
    if not n or not m:
        return unassessed()
    matrix = _safe_zarr(tree, "X")
    if matrix is None:
        return _zarr_sparse_forensics(tree, n, m)
    counts = CountInspection(CountDistribution(total_values=n * m, major_width=m))
    stride = max(1, BLOCK // matrix.dtype.itemsize)
    height = max(1, stride // m)
    for start in range(0, n, height):
        for col in range(0, m, stride):
            check_time(tree.until)
            counts.observe(matrix[start : start + height, col : col + stride])
    return counts.report(declared_transform=_transformed_zarr(tree))


def _transformed_zarr(tree):
    from devbench.core.count_forensics import declares_count_transform

    attrs = tree.metadata.get("X/.zattrs", {})
    return any(
        k.startswith("uns/log1p/") for k in tree.metadata
    ) or declares_count_transform(
        attrs.get("representation"), attrs.get("transformation")
    )


def _zarr_sparse_forensics(tree, n, m):
    from devbench.platform.plugin_mcp import (
        _canonical_sparse_indices,
        _sparse_library_blocks,
    )

    encoding = tree.metadata.get("X/.zattrs", {}).get("encoding-type")
    if encoding not in {"csr_matrix", "csc_matrix"}:
        return unassessed()
    data, indices, pointers = (
        _safe_zarr(tree, "X/" + k) for k in ("data", "indices", "indptr")
    )
    if any(node is None for node in (data, indices, pointers)):
        return unassessed()
    rows = encoding == "csr_matrix"
    major, minor = (n, m) if rows else (m, n)
    if (
        data.ndim != 1
        or indices.shape != data.shape
        or pointers.shape != (major + 1,)
        or indices.dtype.kind not in "iu"
        or pointers.dtype.kind not in "iu"
        or pointers[0] != 0
        or pointers[-1] != data.size
    ):
        raise ValueError("Invalid sparse Zarr matrix")
    for pos in range(0, major, 65536):
        check_time(tree.until)
        p = pointers[pos : pos + 65537]
        if (p[1:] < p[:-1]).any() or p.min() < 0 or p.max() > data.size:
            raise ValueError("Invalid sparse Zarr pointers")
    if not _canonical_sparse_indices(indices, pointers):
        raise ValueError("Noncanonical sparse Zarr indices")
    probe = CountInspection(
        CountDistribution(total_values=n * m, major_width=minor, libraries_in_rows=rows)
    )
    probe.seen = n * m > data.size
    for start in range(0, data.size, 65536):
        check_time(tree.until)
        values = indices[start : start + 65536]
        if values.size and (values.min() < 0 or values.max() >= minor):
            raise ValueError("Invalid sparse Zarr coordinates")
    for block, libraries in _sparse_library_blocks(data, indices, pointers, rows):
        check_time(tree.until)
        probe.observe(block, libraries)
    return probe.report(declared_transform=_transformed_zarr(tree))


def _soma_profile(tree):
    from .soma_snapshot import control_rss

    control_rss()
    # Open only locally inventoried frames, never a member URI supplied by a
    # collection. A store without a readable schema cannot be released as public.
    try:
        import tiledbsoma as soma
    except ImportError:
        raise OperationBlocked("runtime_prerequisite_missing") from None

    def frame(path):
        checked = scoped_path(tree.path, path)
        with soma.DataFrame.open(str(checked), mode="r") as data:
            return int(data.count), list(data.schema.names)

    n_obs, obs = frame("obs")
    measurements = scoped_path(tree.path, "ms")
    variables = []
    for member in measurements.iterdir():
        check_time(tree.until)
        if member.name.startswith("__") or not (member / "var").is_dir():
            continue
        variables.append(frame(member / "var"))
        if len(variables) > 128:
            raise OperationBlocked(QUOTA)
    if DirectoryInventory(tree.path, tree.until).sha256 != tree.sha256:
        raise OperationBlocked("plan_identity_mismatch")
    control_rss()
    var = list(dict.fromkeys(name for _, columns in variables for name in columns))
    n_var = variables[0][0] if len(variables) == 1 else None
    return (
        axes(n_obs, n_var, obs=obs, var=var),
        unassessed(),
        any(map(clinical, [*obs, *var])),
        True,
    )


def _spatial_table(tree, selection=None):
    tables = {
        key.split("/")[1]
        for key in tree.metadata
        if key.startswith("tables/")
        and len(key.split("/")) > 3
        and key.split("/")[2] == "X"
    }
    if selection:
        tables &= {selection["table"]}
    if len(tables) != 1:
        return None
    prefix = "tables/" + next(iter(tables)) + "/"
    layer = (selection or {}).get("counts_layer", "X")

    def project(inventory):
        result = {}
        for key, value in inventory.items():
            if not key.startswith(prefix):
                continue
            key = key[len(prefix) :]
            if layer != "X":
                if key.startswith("X/"):
                    continue
                if key.startswith("layers/" + layer + "/"):
                    key = "X/" + key[len("layers/" + layer + "/") :]
            result[key] = value
        return result

    chunks = project(tree.array_chunks)
    paths = {}
    if layer != "X":
        paths = {
            k: "layers/" + layer + "/" + k[2:] for k in chunks if k.startswith("X/")
        }
    return SimpleNamespace(
        path=tree.path / prefix,
        until=tree.until,
        sha256=tree.sha256,
        metadata=project(tree.metadata),
        array_chunks=chunks,
        chunk_paths=paths,
    )


def _directory_profile(tree, fmt, layers, hidden, selection=None):
    if tree.clinical or hidden:
        return axes(), unassessed(), True, True
    if fmt == "10x_mtx":
        if len(tree.mtx_members) != 1:
            raise ValueError("Ambiguous 10x count matrix")
        name, sha = next(iter(tree.mtx_members.items()))
        path = tree.path / name
        with pinned_file(path, tree.until, expected=sha) as (stream, _, _):
            return mtx_profile(stream, path, tree.until)
    if fmt in {"star_index", "bam_cohort"}:
        from .auxiliary_intake import extension_directory_sensitive

        return axes(), unassessed(), extension_directory_sensitive(tree, fmt), False
    if fmt == "mudata_zarr":
        return (
            axes(),
            unassessed("Select an individual modality for COUNT-1 forensics."),
            any(_sensitive_metadata(v) for v in tree.metadata.values()),
            True,
        )
    if fmt == "tiledbsoma":
        return _soma_profile(tree)
    if any(_sensitive_metadata(meta) for meta in tree.metadata.values()):
        return axes(), unassessed(), True, True
    if fmt == "spatialdata_zarr":
        tree = _spatial_table(tree, selection)
        if tree is None:
            return (
                axes(),
                unassessed("Select one SpatialData expression table."),
                False,
                True,
            )
    from .intake_zarr import inspected_store

    tree = inspected_store(tree)
    dimensions = _zarr_axes(tree, layers)
    return dimensions, _zarr_forensics(tree, dimensions), False, True


def _sensitive_metadata(value):
    if isinstance(value, str):
        return clinical(value)
    if isinstance(value, list):
        return any(map(_sensitive_metadata, value))
    if isinstance(value, dict):
        return any(clinical(k) or _sensitive_metadata(v) for k, v in value.items())
    return False


def member_custody(ctx, digests, until, *, db=None):
    """Check every member digest in one WAL snapshot using bounded batches."""
    if db is None:
        return ctx.authority.daemon_read(
            lambda conn: member_custody(ctx, digests, until, db=conn)
        )
    protected = False
    for group in batched(digests, 256):
        check_time(until)
        ctx.check_embargo(group, db=db)
        if not protected:
            protected = ctx.protected(digests=group, db=db)
    return protected


def _input_path(ctx, value):
    path = Path(value)
    if not path.is_absolute() or path.is_relative_to(ctx.input_root):
        return scoped_path(ctx.input_root, path)
    if not ctx.config.get("allow_external_input_files") or path.is_relative_to(
        ctx.workspace
    ):
        raise OperationBlocked(SCOPE)
    # The operator opt-in admits only a specifically named, supported regular
    # file. It never grants directory discovery or access to the workspace.
    from devbench.analysis.workbench_inputs import InputDiscovery

    try:
        return InputDiscovery([ctx.input_root], allow_external_files=True).source_path(
            path
        )
    except (OSError, ValueError) as error:
        raise OperationBlocked(SCOPE) from error


def _zarr_donors(tree, details):
    import zarr

    from devbench.core.donor_forensics import intake_zarr_forensics
    from devbench.core.zarr_expression_store import _check_array

    from .intake_zarr import inspected_store

    tree = inspected_store(tree)
    for key, meta in tree.metadata.items():
        if key.endswith("/.zarray") and key.split("/")[0] in {
            "X",
            "obs",
            "var",
        }:
            _check_array(meta)
            if np.dtype(meta["dtype"]).hasobject and meta.get("filters") != [
                {"id": "vlen-utf8"}
            ]:
                raise ValueError("Unsupported Zarr axis codec")
    group = zarr.open_group(zarr.storage.KVStore(_LocalArrayStore(tree)), mode="r")
    return intake_zarr_forensics(
        group,
        source_sha256=tree.sha256,
        count_forensics=details[1],
        check_time=lambda: check_time(tree.until),
    )


def _pinned_chemistry_sha():
    from devbench.analysis.nfcore_upstream import TENX_V3

    return TENX_V3["sha256"]


def _file_details(stream, sha, hidden, path, fmt, kind, layers, until):
    donor = None
    if hidden:
        details = axes(), unassessed(), True, True
    elif fmt == "txt" and sha == _pinned_chemistry_sha():
        # These exact immutable public reference bytes were fully hashed by pinned_file.
        details = axes(), unassessed(), False, False
    elif fmt in _AUXILIARY_FORMATS:
        # The public control plane retains a digest manifest only. The
        # mounted consumer validates the tool-specific binary layout.
        from .auxiliary_intake import auxiliary_sensitive

        details = axes(), unassessed(), auxiliary_sensitive(stream, fmt, until), True
    else:
        details = file_profile(stream, path, fmt, kind, layers, until)
    if fmt == "h5ad" and not hidden and not details[2]:
        from devbench.core.donor_forensics import intake_h5ad_forensics

        stream.seek(0)
        donor = intake_h5ad_forensics(
            stream,
            source_sha256=sha,
            count_forensics=details[1],
            check_time=lambda: check_time(until),
        )
    return details, donor


def _inspect(ctx, entry, layers, until, *, admit, selection=None):
    spatial = None
    donor = None
    species_scope = None
    if re.match(
        r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|//|census:)", str(entry["path"]), re.I
    ):
        raise OperationBlocked("soma_remote_egress_blocked")
    hidden = _known_private(ctx.input_root, entry)
    if hidden and not admit:
        raise OperationBlocked(PRIVATE)
    path = _input_path(ctx, entry["path"])
    members = ()
    member_tainted = False
    tree_clinical = False
    if path.is_relative_to(ctx.input_root) and path.is_dir():
        tree = DirectoryInventory(path, until)
        sha = merkle = tree.sha256
        size = tree.size
        members = tuple(sorted(tree.member_sha256s))
        tainted = member_custody(ctx, members, until)
        member_tainted = tainted
        tree_clinical = bool(tree.clinical)
        hidden = hidden or tainted or ctx.protected(digests=(sha,))
        fmt = _store_format(tree, hidden or tree.clinical)
        details = _directory_profile(tree, fmt, layers, hidden, selection)
        if fmt == "spatialdata_zarr" and not hidden and not details[2]:
            from .intake_zarr import spatial_metadata

            spatial = spatial_metadata(
                tree,
                _spatial_table(tree, selection),
                (selection or {}).get("counts_layer", "X"),
            )
        if (
            fmt == "zarr"
            and not hidden
            and not details[2]
            and (".zgroup" in tree.metadata or "zarr.json" in tree.metadata)
        ):
            donor = _zarr_donors(tree, details)
    else:
        merkle = None
        with pinned_file(path, until) as (stream, sha, size):
            hidden = hidden or ctx.protected(digests=(sha,))
            fmt = _file_format(path, hidden)
            details, donor = _file_details(
                stream, sha, hidden, path, fmt, entry["file_kind"], layers, until
            )
            if admit and fmt == "h5ad" and not hidden and not details[2]:
                from .species_scope import h5ad_scope

                stream.seek(0)
                species_scope = h5ad_scope(stream, until)
    dimensions, counts, clinical_header, expression = details
    ctx.check_embargo((sha,))
    label = entry.get("data_classification", "unclassified")
    if (
        (not hidden and clinical_header)
        or _confirmed_private(ctx.input_root, entry)
        or member_tainted
        or tree_clinical
        or ctx.protected(digests=(sha,))
    ) and label in PUBLIC | {"unclassified"}:
        label = "private"
    if label not in PUBLIC and not admit:
        raise OperationBlocked(PRIVATE)
    return (
        {
            **({"spatialdata": spatial} if spatial and label in PUBLIC else {}),
            **({"species_scope": species_scope} if admit else {}),
            "canonical_path": str(path),
            "format": fmt,
            "size_bytes": size,
            "sha256": sha,
            "merkle_root_sha256": merkle,
            "axes": dimensions,
            "count_1_forensics": counts,
            "donor_forensics": donor,
            "data_classification": label,
        },
        expression,
        members,
    )


def inspect_inputs(ctx, args):
    until = deadline()
    entries_in = args["inputs"]
    for entry in entries_in:
        if re.match(
            r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|//|census:)", str(entry["path"]), re.I
        ):
            raise OperationBlocked("soma_remote_egress_blocked")
    if any(_confirmed_private(ctx.input_root, entry) for entry in entries_in):
        raise OperationBlocked(PRIVATE)
    if any(
        entry.get("data_classification", "unclassified") == "unclassified"
        for entry in entries_in
    ):
        error = OperationBlocked(PRIVATE)
        error.unclassified_intake = True
        raise error
    inspections = [
        _inspect(ctx, entry, args.get("inspect_layers", True), until, admit=False)
        for entry in entries_in
    ]
    entries = [profile for profile, _, _ in inspections]
    for profile, _, members in inspections:
        if member_custody(ctx, (profile["sha256"], *members), until):
            raise OperationBlocked(PRIVATE)
    return {"inputs": entries}


def _manifest_ref(profile):
    # MTX has no ArtifactRef format token. Bind its native bytes via a JSON
    # manifest. Retain source_sha256 independently for taint and re-verification.
    manifest = {
        "format": "devbench.input-manifest/1",
        "source_format": profile["format"],
        "source_sha256": profile["sha256"],
        "source_size_bytes": profile["size_bytes"],
    }
    data = canonical(manifest)
    return hashlib.sha256(data).hexdigest(), len(data), manifest


def register_investigation_input(ctx, args):
    entry = args["input"]
    profile, expression, members = _inspect(
        ctx,
        entry,
        True,
        deadline(),
        admit=True,
        selection=args["provenance_declaration"].get("spatial_count_slot"),
    )
    fmt, size, sha = profile["format"], profile["size_bytes"], profile["sha256"]
    classification = profile["data_classification"]
    checked = profile["count_1_forensics"]
    representation = args["representation_class"]
    from .auxiliary_intake import splicing_measurement

    detail = {
        "species_scope": profile.get("species_scope"),
        **(
            {
                "modality_ancestry_sha256": args["provenance_declaration"].get(
                    "modality_ancestry_sha256"
                )
            }
            if fmt in {"h5mu", "mudata_zarr"}
            else {}
        ),
        **({"spatialdata": profile["spatialdata"]} if "spatialdata" in profile else {}),
        "input": entry,
        "provenance_declaration": args["provenance_declaration"],
        "axes": profile["axes"],
        "count_1_forensics": checked,
        "donor_forensics": profile["donor_forensics"],
        "raw_unfiltered_declared": representation == "raw_reads_or_droplets"
        and args["provenance_declaration"].get("raw_unfiltered_droplets") is True,
        "source_format": fmt,
        "source_sha256": sha,
        "contains_expression_matrix": expression,
        "count_1_verified": (
            representation == "count_1_raw_counts"
            and profile.get("species_scope") != "integrated"
            and raw_declared(
                args["provenance_declaration"].get("count_provenance"), checked
            )
        ),
    }
    from .registry_m4_extensions import physical_slots

    if classification in PUBLIC:
        detail["physical_assay_primitives"] = physical_slots(
            Path(profile["canonical_path"]), fmt, sha, deadline()
        )
    if primitive := splicing_measurement(profile, representation, deadline()):
        detail["splicing_measurement"] = primitive
    if members:
        detail["member_sha256s"] = members
    if fmt == "mudata_zarr":
        fmt = "zarr"
    if (
        fmt
        in {"mtx", "10x_mtx", "opaque", "star_index", "bam_cohort"} | _AUXILIARY_FORMATS
    ):
        sha, size, detail["manifest"] = _manifest_ref(profile)
        fmt = "json"
    kind = _KINDS[entry["file_kind"]]
    if (
        detail["source_format"] in {"fastq", "fq"}
        and representation == "raw_reads_or_droplets"
    ):
        kind = "raw_reads"
    artifact = {
        "artifact_id": "a-" + sha,
        "sha256": sha,
        "size_bytes": size,
        "format": fmt,
        "kind": kind,
        "representation_class": representation,
        "claim_tier": "none",
    }
    if classification in PUBLIC:
        shape = profile["axes"]
        if shape["observations"] is not None and shape["features"] is not None:
            artifact["shape"] = [shape["observations"], shape["features"]]
        artifact["schema_preview"] = {
            "obs_columns": shape["obs_columns"],
            "var_columns": shape["var_columns"],
        }
    from .server import check_deadline

    check_deadline()
    return ctx.admit(
        args.get("session_id"),
        args.get("expected_revision"),
        artifact,
        Path(profile["canonical_path"]),
        classification,
        detail,
    )


def _artifact_path(ctx, record):
    path = Path(record["path"])
    if not record.get("producer_step_id"):
        return _input_path(ctx, path)
    if path.is_relative_to(ctx.input_root):
        return scoped_path(ctx.input_root, path)
    # Numerical replay binds a produced file from the independently regenerated
    # parent receipt. Normal daemon contexts have no replay output root.
    replay_root = getattr(ctx, "replay_output_root", None)
    if replay_root is not None and path.is_relative_to(replay_root):
        return scoped_path(replay_root, path)
    if record.get("producer_step_id") and path.is_relative_to(ctx.workspace):
        return scoped_path(ctx.workspace, path)
    raise OperationBlocked(SCOPE)


def _recheck(ctx, record, roots, until, allow_private):
    protected = member_custody(ctx, roots, until)
    if protected or record["classification"] not in PUBLIC:
        if not (allow_private and ctx.offline_only):
            raise OperationBlocked(PRIVATE)


@contextmanager
def verify_artifact_file(ctx, record, *, until=None, allow_private=False):
    until = deadline() if until is None else until
    path = _artifact_path(ctx, record)
    detail = record.get("detail") or {}
    expected = detail.get("source_sha256") or record["ref"]["sha256"]
    roots = (record["ref"]["sha256"], expected)
    _recheck(ctx, record, roots, until, allow_private)
    with pinned_file(path, until, expected=expected) as (stream, _, _):
        yield stream
    _recheck(ctx, record, roots, until, allow_private)


def verify_artifact_identity(ctx, record, *, until=None, allow_private=False):
    until = deadline() if until is None else until
    path = _artifact_path(ctx, record)
    if (
        path.is_relative_to(ctx.input_root) or path.is_relative_to(ctx.workspace)
    ) and path.is_dir():
        inventory = DirectoryInventory(path, until)
        expected = (
            record.get("detail", {}).get("source_sha256") or record["ref"]["sha256"]
        )
        if inventory.sha256 != expected:
            raise OperationBlocked("plan_identity_mismatch")
        _recheck(
            ctx,
            record,
            (inventory.sha256, *inventory.member_sha256s),
            until,
            allow_private,
        )
        return
    with verify_artifact_file(ctx, record, until=until, allow_private=allow_private):
        pass
