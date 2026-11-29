"""Governed differential junction usage and local splicing variation adapters."""

from __future__ import annotations

import csv
import gzip
import hashlib
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

import h5py
import numpy as np
import pandas as pd

from devbench.core._files import hash_bounded_file
from devbench.core._hashing import canonical_sha256
from devbench.core.population_data import bound_query_file
from rna_kernels.bulk_dtu_mounted import THREADS, pinned_image


def _receipt(status, reason, **fields):
    data = {
        "format": "devbench.bulk-splicing/1",
        "status": status,
        "reason": reason,
        "calibration_status": "uncalibrated",
        "clinical_release_allowed": False,
        **fields,
    }
    return {**data, "receipt_sha256": canonical_sha256(data)}


def _copy_bound(path, expected, destination):
    with bound_query_file(path, expected, path.stat().st_size) as source:
        with destination.open("xb") as out:
            shutil.copyfileobj(source, out, length=1024**2)


def _project_junction_counts(path, expected, destination):
    """Normalize text or gzip transport into identical native gzip bytes."""
    with bound_query_file(path, expected, path.stat().st_size) as source:
        magic = source.read(2)
        source.seek(0)
        with (
            destination.open("xb") as out,
            gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as canonical,
        ):
            if magic == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=source, mode="rb") as uncompressed:
                    shutil.copyfileobj(uncompressed, canonical, length=1024**2)
            else:
                shutil.copyfileobj(source, canonical, length=1024**2)
    return hash_bounded_file(destination, destination.stat().st_size)


def _metadata(path, minimum):
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["sample_id", "donor_id", "condition"]:
            raise ValueError("splicing_metadata_requires_sample_donor_condition")
        rows = list(reader)
    for row in rows:
        if set(row) != {"sample_id", "donor_id", "condition"} or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", x or "")
            for x in row.values()
        ):
            raise ValueError("invalid_splicing_metadata_label")
    for field in ("sample_id", "donor_id"):
        if len({r[field] for r in rows}) != len(rows):
            raise ValueError("one_measurement_per_independent_donor_required")
    conditions = sorted({r["condition"] for r in rows})
    if (
        len(conditions) != 2
        or min(sum(r["condition"] == c for r in rows) for c in conditions) < minimum
    ):
        raise ValueError("insufficient_independent_donors_in_splicing_contrast")
    return sorted(rows, key=lambda r: (r["condition"], r["sample_id"])), conditions


def _junctions(path, samples):
    clusters, introns = set(), set()
    with gzip.open(path, "rt") as f:
        header = f.readline().split()
        if len(header) == len(samples) + 1:
            header = header[1:]
        if len(header) != len(samples) or set(header) != samples:
            raise ValueError("junction_sample_axis_mismatch")
        for line in f:
            parts = line.split()
            if len(parts) != len(header) + 1:
                raise ValueError("invalid_junction_count_axis")
            match = re.fullmatch(
                r"([^:\s]+):(\d+):(\d+):([^:\s]+)(?::[^:\s]+)?", parts[0]
            )
            if not match or int(match[2]) >= int(match[3]) or parts[0] in introns:
                raise ValueError("missing_splicing_measurements")
            if any(not re.fullmatch(r"\d{1,15}", x) for x in parts[1:]):
                raise ValueError("junctions_require_nonnegative_integer_reads")
            introns.add(parts[0])
            clusters.add(f"{match[1]}:{match[4]}")
    if not clusters:
        raise ValueError("missing_splicing_measurements")
    return clusters, introns


def _leaf_outputs(out, clusters, introns):
    names = ["leaf_cluster_significance.txt", "leaf_effect_sizes.txt"]
    parent = pd.read_csv(out / names[0], sep="\t")
    child = pd.read_csv(out / names[1], sep="\t")
    if (
        not {"cluster", "status", "p", "p.adjust"} <= set(parent)
        or "intron" not in child
    ):
        raise ValueError("invalid_leafcutter_result_schema")
    if (
        parent.empty
        or parent.cluster.duplicated().any()
        or child.intron.duplicated().any()
        or set(parent.cluster) - clusters
        or set(child.intron) - introns
    ):
        raise ValueError("leafcutter_output_axis_mismatch")
    good = parent.status == "Success"
    p, q = parent.loc[good, "p"], parent.loc[good, "p.adjust"]
    if not ((0 <= p) & (p <= q) & (q <= 1)).all():
        raise ValueError("invalid_leafcutter_probabilities")
    delta = [key for key in child if key.startswith("deltapsi_")]
    if len(delta) != 1 or not np.all(child[delta[0]].between(-1.0, 1.0)):
        raise ValueError("invalid_leafcutter_deltapsi")
    return names, {
        "tested_clusters": int(good.sum()),
        "reported_clusters": len(parent),
        "failed_clusters": int((~good).sum()),
        "junction_effects": len(child),
    }


_ARRAY_BLOCK = 1 << 20


def _array_header(stream):
    version = np.lib.format.read_magic(stream)
    readers = {
        (1, 0): np.lib.format.read_array_header_1_0,
        (2, 0): np.lib.format.read_array_header_2_0,
    }
    if version not in readers:
        raise ValueError("unknown_majiq_array_version")
    shape, _, dtype = readers[version](stream)
    if dtype.hasobject or not 0 < dtype.itemsize <= _ARRAY_BLOCK:
        raise ValueError("unsupported_majiq_array_dtype")
    return shape, dtype


def _array_blocks(stream, shape, dtype):
    remaining = math.prod(shape)
    while remaining:
        n = min(remaining, _ARRAY_BLOCK // dtype.itemsize)
        raw = stream.read(n * dtype.itemsize)
        if len(raw) != n * dtype.itemsize:
            raise ValueError("truncated_majiq_array")
        yield np.frombuffer(raw, dtype=dtype)
        remaining -= n
    if stream.read(1):
        raise ValueError("trailing_majiq_array_data")


def _majiq_junctions(archive):
    with archive.open("junc_info.npy") as stream:
        shape, dtype = _array_header(stream)
        # Native v2 MOCCASIN example indexes LSV, start, end, read support
        # and number of observed start positions as f0, f1, f2, f3 and f4.
        if (
            len(shape) != 1
            or shape[0] < 1
            or dtype.names != ("f0", "f1", "f2", "f3", "f4")
            or dtype["f0"].kind not in "SU"
            or any(dtype[k].kind not in "iu" for k in ("f1", "f2"))
            or any(dtype[k].kind not in "iuf" for k in ("f3", "f4"))
        ):
            raise ValueError("invalid_majiq_junction_fields")
        events = set()
        for block in _array_blocks(stream, shape, dtype):
            for key in ("f3", "f4"):
                if not np.isfinite(block[key]).all() or (block[key] < 0).any():
                    raise ValueError("invalid_majiq_junction_support")
            for name, start, end, _, _ in block:
                lsv = name.decode("utf-8") if isinstance(name, bytes) else str(name)
                key = (lsv, int(start), int(end))
                if not lsv.strip() or start < 0 or end <= start or key in events:
                    raise ValueError("invalid_majiq_junction_identity")
                events.add(key)
        return events


def _validate_majiq_build(path):
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(set(names)) != len(names) or not {
                "lsv_types.npy",
                "meta.npy",
                "junc_info.npy",
                "coverage.npy",
            } <= set(names):
                raise ValueError("incomplete_majiq_build")
            junctions = _majiq_junctions(archive)
            with archive.open("coverage.npy") as stream:
                shape, dtype = _array_header(stream)
                if (
                    len(shape) != 2
                    or min(shape) < 1
                    or len(junctions) != shape[0]
                    or dtype.kind not in "iuf"
                ):
                    raise ValueError("majiq_measurement_axes_required")
                for block in _array_blocks(stream, shape, dtype):
                    if not np.isfinite(block).all() or (block < 0).any():
                        raise ValueError("invalid_majiq_coverage")
            return junctions
    except (ValueError, KeyError, OSError, EOFError, zipfile.BadZipFile) as error:
        raise ValueError("missing_splicing_measurements") from error


def _majiq_summary(row, support):
    keys = (
        "junctions_coords",
        "group0_mean_psi",
        "group1_mean_psi",
        "mean_dpsi_per_lsv_junction",
    )
    coords = row[keys[0]].split(";")
    baseline, comparison, delta = [
        np.asarray([float(v) for v in row[key].split(";")]) for key in keys[1:]
    ]
    if len(coords) < 2 or any(
        len(arr) != len(coords) for arr in (baseline, comparison, delta)
    ):
        raise ValueError("invalid_majiq_reported_junction_axis")
    if (
        not all(np.isfinite(x).all() for x in (baseline, comparison, delta))
        or np.any((baseline < 0) | (baseline > 1))
        or np.any((comparison < 0) | (comparison > 1))
        or np.any(abs(delta) > 1)
        or not np.allclose(comparison - baseline, delta, atol=0.002, rtol=0)
    ):
        raise ValueError("invalid_majiq_delta_psi")
    lsv = row["lsv_id"]
    events = {(lsv, *map(int, c.split("-"))) for c in coords}
    if len(events) != len(coords) or not events <= support:
        raise ValueError("majiq_delta_psi_junctions_mismatch")
    return events


def _voila_header(stream):
    aliases = {"e_dpsi_per_lsv_junction": "mean_dpsi_per_lsv_junction"}
    for group in ("group0", "group1"):
        for role in ("e_psi", "mean_psi", "expected_psi"):
            for suffix in ("", "_per_lsv_junction"):
                aliases[f"{group}_{role}{suffix}"] = f"{group}_mean_psi"
    for line in stream:
        labels = [
            re.sub(r"[^a-z0-9]+", "_", col.lower()).strip("_")
            for col in line.rstrip("\r\n").split("\t")
        ]
        if "lsv_id" in labels:
            return [aliases.get(k, k) for k in labels]
        if not line.startswith("#"):
            break
    raise ValueError("verified_majiq_deltapsi_schema_required")


def _majiq_outputs(output, support):
    # Admit only interpretable native v2 tabular output. HDF5 container/group
    # existence alone cannot establish the contrast, event identities or values.
    table = output / "verified.deltapsi.tsv"
    if not table.is_file() or table.is_symlink():
        raise ValueError("verified_majiq_deltapsi_tsv_required")
    seen, events = set(), set()
    with table.open(newline="") as stream:
        headers = _voila_header(stream)
        reader = csv.DictReader(stream, delimiter="\t", fieldnames=headers)
        required = {
            "lsv_id",
            "junctions_coords",
            "mean_dpsi_per_lsv_junction",
            "group0_mean_psi",
            "group1_mean_psi",
        }
        if len(set(headers)) != len(headers) or not required <= set(headers):
            raise ValueError("verified_majiq_deltapsi_schema_required")
        for row in reader:
            if row["lsv_id"] in seen:
                raise ValueError("duplicate_majiq_lsv")
            events.update(_majiq_summary(row, support))
            seen.add(row["lsv_id"])
    if not seen:
        raise ValueError("empty_majiq_deltapsi_output")
    return [table.name], {
        "reported_lsvs": len(seen),
        "verified_junction_effects": len(events),
        "delta_psi_direction": "group1_minus_group0",
    }


def _stage_splicegraph(path, expected, inputs):
    graph = inputs / "splicegraph.sql"
    _copy_bound(path, expected, graph)
    try:
        with closing(
            sqlite3.connect(graph.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            tables = db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' LIMIT 1"
            ).fetchone()
        if not tables:
            raise ValueError("empty_splicegraph_database")
    except (sqlite3.DatabaseError, ValueError) as error:
        raise ValueError("verified_majiq_splicegraph_required") from error


def _prepare(method, rows, conditions, inputs, output, paths, expected_sha256, mounted):
    samples = {row["sample_id"] for row in rows}
    in_arg, out_arg = (inputs, output) if mounted else (Path("/input"), Path("/output"))
    clusters, introns = set(), set()
    if method == "leafcutter":
        if set(paths) != {"junction_counts", "metadata"}:
            raise ValueError("missing_splicing_measurements")
        count_file = inputs / "junctions.counts.gz"
        projection = _project_junction_counts(
            paths["junction_counts"], expected_sha256["junction_counts"], count_file
        )
        clusters, introns = _junctions(count_file, samples)
        (inputs / "groups.txt").write_text(
            "".join(
                f"{r['sample_id']}\tgroup{conditions.index(r['condition'])}\n"
                for r in rows
            )
        )
        cmd = [
            "python3.13",
            "-m",
            "leafcutter.differential_splicing.leafcutter_ds",
            str(in_arg / count_file.name),
            str(in_arg / "groups.txt"),
            "-0",
            "group0",
            "-p",
            "1",
            "-o",
            str(out_arg / "leaf"),
        ]
    else:
        if "splicegraph" not in paths:
            raise ValueError("verified_majiq_splicegraph_required")
        if set(paths) != {"metadata", "splicegraph", *("build_" + s for s in samples)}:
            raise ValueError("missing_splicing_measurements")
        projection = None
        _stage_splicegraph(paths["splicegraph"], expected_sha256["splicegraph"], inputs)
        group_events: list[set] = [set(), set()]
        build_groups: list[list[str]] = [[], []]
        seen = set()
        for i, r in enumerate(rows):
            role = "build_" + r["sample_id"]
            if expected_sha256[role] in seen:
                raise ValueError("duplicate_majiq_build_across_donors")
            seen.add(expected_sha256[role])
            name = f"u{i}.majiq"
            _copy_bound(paths[role], expected_sha256[role], inputs / name)
            arm = conditions.index(r["condition"])
            group_events[arm].update(_validate_majiq_build(inputs / name))
            build_groups[arm].append(str(in_arg / name))
        introns = group_events[0] & group_events[1]
        cmd = [
            "majiq",
            "deltapsi",
            "-j",
            "1",
            "-o",
            str(out_arg),
            "-n",
            "group0",
            "group1",
            "-grp1",
            *build_groups[0],
            "-grp2",
            *build_groups[1],
        ]

    return cmd, clusters, introns, projection


def _command_record(cmd, process, workspace, inputs):
    return {
        "argv": [item.replace(str(workspace), "<staged>") for item in cmd],
        "exit_code": process.returncode,
        "input_sha256s": dict(inputs),
        "stderr_sha256": hashlib.sha256(process.stderr).hexdigest(),
        "stdout_sha256": hashlib.sha256(process.stdout).hexdigest(),
        "output_sha256s": {},
    }


def _export_majiq(output, inputs, workspace, mounted, execute, details):
    """Bind native ΔPSI output, then decode using the matching staged splice graph."""
    candidates = [
        p
        for p in output.glob("*.deltapsi.voila")
        if p.name in {"group0-group1.deltapsi.voila", "group0_group1.deltapsi.voila"}
    ]
    if (
        len(candidates) != 1
        or candidates[0].is_symlink()
        or not h5py.is_hdf5(candidates[0])
    ):
        raise ValueError("native_majiq_deltapsi_output_required")
    delta = candidates[0]
    native_hash = hash_bounded_file(delta, delta.stat().st_size)
    details["command_records"][0]["output_sha256s"] = {delta.name: native_hash}
    in_arg, out_arg = (inputs, output) if mounted else (Path("/input"), Path("/output"))
    target = "verified.deltapsi.tsv"
    if (output / target).exists():
        raise ValueError("voila_export_destination_must_be_fresh")
    cmd = [
        "voila",
        "tsv",
        str(in_arg / "splicegraph.sql"),
        str(out_arg / delta.name),
        "--show-all",
        "-j",
        "1",
        "-f",
        str(out_arg / target),
    ]
    try:
        proc = execute(cmd)
    except FileNotFoundError as error:
        raise ValueError("voila_executable_unavailable") from error
    bound = {
        "splicegraph": details["input_sha256s"]["splicegraph"],
        delta.name: native_hash,
    }
    record = _command_record(cmd, proc, workspace, bound)
    details["command_records"].append(record)
    if proc.returncode:
        raise ValueError("voila_tsv_command_failed")
    table = output / target
    if not table.is_file() or table.is_symlink() or not table.stat().st_size:
        raise ValueError("missing_voila_projection")
    if hash_bounded_file(delta, delta.stat().st_size) != native_hash:
        raise ValueError("quantification_changed_during_voila_export")
    record["output_sha256s"] = {target: hash_bounded_file(table, table.stat().st_size)}
    return delta.name


def _collect(method, output, clusters, introns, workspace, output_dir, native):
    if method == "leafcutter":
        names, metrics = _leaf_outputs(output, clusters, introns)
    else:
        names, metrics = _majiq_outputs(output, introns)
        names.append(native)
    digests = {
        n: hash_bounded_file(output / n, (output / n).stat().st_size) for n in names
    }
    # Publish just the validated result set as a single directory.
    publish = workspace / "publish"
    publish.mkdir()
    for name in names:
        (output / name).rename(publish / name)
    destination = output_dir / ("splicing-" + canonical_sha256(digests))
    if destination.exists():
        if any(
            hash_bounded_file(destination / n, (destination / n).stat().st_size) != v
            for n, v in digests.items()
        ):
            raise ValueError("splicing_output_collision")
    else:
        publish.rename(destination)
    return metrics, destination, digests


def run_splicing(
    method, measurement, paths, expected_sha256, *, image_id, output_dir, mounted=False
):
    """Run from native clustered junction numerators or one MAJIQ build per donor."""
    identity = {"method": method, "measurement": measurement}
    required = {"leafcutter": "junction_counts", "majiq_v2": "majiq_build"}
    if method not in required:
        raise ValueError("unsupported_splicing_method")
    if measurement != required[method]:
        return _receipt("refused", "missing_splicing_measurements", **identity)
    pinned_image(image_id)
    if set(paths) != set(expected_sha256) or "metadata" not in paths:
        raise ValueError("splicing_input_digest_roles_must_match")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir) as tmp:
        workspace = Path(tmp)
        inputs = workspace / "inputs"
        output = workspace / "outputs"
        inputs.mkdir()
        output.mkdir()
        _copy_bound(
            paths["metadata"], expected_sha256["metadata"], inputs / "metadata.csv"
        )
        rows, conditions = _metadata(
            inputs / "metadata.csv", 5 if method == "leafcutter" else 2
        )
        cmd, clusters, introns, projection = _prepare(
            method, rows, conditions, inputs, output, paths, expected_sha256, mounted
        )

        def execute(argv):
            docker = [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--cap-drop=ALL",
                "--read-only",
                "--security-opt=no-new-privileges",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--tmpfs",
                "/tmp:rw,size=1g",
                "--workdir",
                "/tmp",
                "--mount",
                f"type=bind,source={inputs.resolve()},target=/input,readonly",
                "--mount",
                f"type=bind,source={output.resolve()},target=/output",
                *[item for key in THREADS for item in ("-e", f"{key}=1")],
                "--entrypoint",
                argv[0],
                image_id,
                *argv[1:],
            ]
            return subprocess.run(
                argv if mounted else docker,
                capture_output=True,
                timeout=900,
                env={**os.environ, **THREADS},
                check=False,
            )

        details = {
            **identity,
            "image_id": image_id,
            "input_sha256s": dict(expected_sha256),
            "biological_units": len(rows),
            "junction_projection_sha256": projection,
            "condition_order": conditions,
        }
        version_cmd = (
            ["majiq", "--version"]
            if method == "majiq_v2"
            else [
                "python3.13",
                "-c",
                "from importlib.metadata import version; print(version('leafcutter'))",
            ]
        )
        try:
            probe = execute(version_cmd)
        except FileNotFoundError:
            return _receipt("unavailable", "splicing_runtime_unavailable", **details)
        # Docker reports cross-platform emulation warnings on stderr.
        version = (probe.stdout or probe.stderr).decode(errors="replace").strip()
        if (
            probe.returncode
            or (
                method == "majiq_v2"
                and not re.fullmatch(
                    r"(?:majiq[ :]+(?:version[ :]+)?)?v?2\.\d+[\w.+-]*",
                    version,
                    flags=re.I,
                )
            )
            or (method == "leafcutter" and version != "2.0.3")
        ):
            return _receipt(
                "unavailable", "splicing_package_version_unavailable", **details
            )
        completed = execute(cmd)
        details["command_records"] = [
            _command_record(cmd, completed, workspace, expected_sha256)
        ]
        if completed.returncode:
            return _receipt(
                "failed",
                "splicing_command_failed",
                **details,
                version=version,
                exit_code=completed.returncode,
                stderr_sha256=hashlib.sha256(completed.stderr).hexdigest(),
            )
        try:
            native = (
                _export_majiq(output, inputs, workspace, mounted, execute, details)
                if method == "majiq_v2"
                else None
            )
            metrics, destination, digests = _collect(
                method, output, clusters, introns, workspace, output_dir, native
            )
            details["command_records"][-1]["output_sha256s"] = {
                name: digest for name, digest in digests.items() if name != native
            }
        except (ValueError, TypeError, KeyError, UnicodeError, csv.Error) as error:
            if method != "majiq_v2":
                raise
            return _receipt(
                "unverified",
                "majiq_deltapsi_output_unverified",
                **details,
                version=version,
                verification_error=str(error),
            )

        return _receipt(
            "completed",
            None,
            **details,
            version=version,
            metrics=metrics,
            command=[x.replace(str(workspace), "<staged>") for x in cmd],
            output_directory=destination.name,
            output_sha256s=digests,
        )
