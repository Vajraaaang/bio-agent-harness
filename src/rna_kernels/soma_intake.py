"""Read-only, network-isolated TileDB-SOMA query against an immutable local mount."""

from __future__ import annotations

import json
import resource
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from devharness_core.provenance import hash_artifact

CONTROL_RSS = 2 << 30
WORKER_RSS = 4 << 30
MAX_OBS = 100_000
MAX_VARS = 50_000
MAX_ENTRIES = 12_500_000


def _rss():
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak *= 1 if sys.platform == "darwin" else 1024
    if peak > WORKER_RSS:
        raise ValueError("SOMA worker exceeded 4 GiB peak RSS")
    return peak


def _local_uri(value):
    """Reject non-local schemes, network file authorities and filesystem escapes."""
    uri = str(value)
    parsed = urlsplit(uri)
    if (
        parsed.scheme not in ("", "file")
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or uri.startswith("//")
        or "\\" in uri
    ):
        raise ValueError("soma_remote_egress_blocked")
    path = Path(unquote(parsed.path) if parsed.scheme else parsed.path)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or str(path).startswith("//")
        or any(p.is_symlink() for p in (*reversed(path.parents), path))
    ):
        raise ValueError("soma_remote_egress_blocked")
    return path


def _check_groups(tiledb, root, timestamp):
    # Group iteration lists stored member URIs and types, without opening members.
    # Validate the URI before recursing/opening any member. A network-isolated
    # read-only mount prevents concurrent modification after inventory.
    config = tiledb.Config({"sm.group.timestamp_end": str(timestamp)})
    ctx = tiledb.Ctx(
        {"sm.compute_concurrency_level": "2", "sm.io_concurrency_level": "2"}
    )
    pending, seen = [root], set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        if len(seen) > 10_000:
            raise ValueError("SOMA group inventory limit exceeded")
        with tiledb.Group(str(path), mode="r", ctx=ctx, config=config) as group:
            for member in group:
                child = _local_uri(member.uri)
                if not child.is_relative_to(root):
                    raise ValueError("soma_remote_egress_blocked")
                if member.type == tiledb.Group:
                    pending.append(child)


def _bound(value, cap, field):
    if type(value) is not int or not 0 < value <= cap:
        raise ValueError(f"{field} must be an integer in [1, {cap}]")
    return value


def _axis(params, axis, cap):
    predicate = params.get(f"{axis}_value_filter")
    if predicate is not None and (
        not isinstance(predicate, str) or not predicate.strip() or len(predicate) > 4096
    ):
        raise ValueError("invalid SOMA value_filter")
    coords = params.get(f"{axis}_coords")
    if coords is not None and (
        not isinstance(coords, list)
        or not 0 < len(coords) <= cap
        or any(type(x) is not int or not 0 <= x < 2**63 for x in coords)
        or len(coords) != len(set(coords))
    ):
        raise ValueError("invalid or oversized SOMA joinid coordinates")
    return {"value_filter": predicate, "coords": coords}


def _source_uri(value):
    """Validate the host's provenance label lexically; only the mount is readable."""
    if not isinstance(value, str) or len(value.encode()) > 16 << 10:
        raise ValueError("invalid source_soma_uri size or type")
    if not value.startswith("file:///"):
        raise ValueError("soma_remote_egress_blocked")
    parsed = urlsplit(value)
    decoded = unquote(parsed.path, errors="strict")
    path = Path(decoded)
    if (
        parsed.netloc
        or parsed.query
        or parsed.fragment
        or not path.is_absolute()
        or decoded.startswith("//")
        or ".." in path.parts
        or "\\" in decoded
        or any(ord(c) < 32 for c in decoded)
        or value != path.as_uri()
    ):
        raise ValueError("soma_remote_egress_blocked")
    return value


def _options(params):
    allowed = {
        "offline_only",
        "classification",
        "control_peak_rss_bytes",
        "source_soma_uri",
        "format",
        "max_obs",
        "max_vars",
        "max_entries",
        "measurement",
        "X_name",
        "obs_value_filter",
        "var_value_filter",
        "obs_coords",
        "var_coords",
    }
    if len(json.dumps(params).encode()) > (512 << 10) - 4096:
        raise ValueError("SOMA query exceeds the compact receipt budget")
    if set(params) - allowed:
        raise ValueError("unexpected SOMA parameter or indirect reference")
    if params.get("offline_only", True) is not True:
        raise ValueError("SOMA execution requires the offline worker")
    if params.get("classification", "unclassified") not in (
        "public",
        "synthetic",
        "private",
        "clinical",
        "unclassified",
    ):
        raise ValueError("unknown data classification")
    if "control_peak_rss_bytes" in params:
        _bound(params["control_peak_rss_bytes"], CONTROL_RSS, "control_peak_rss_bytes")
    limits = {
        k: _bound(params.get(k, cap), cap, k)
        for k, cap in (
            ("max_obs", MAX_OBS),
            ("max_vars", MAX_VARS),
            ("max_entries", MAX_ENTRIES),
        )
    }
    axes = {
        a: _axis(params, a, limits["max_obs" if a == "obs" else "max_vars"])
        for a in ("obs", "var")
    }
    if not any(v for axis in axes.values() for v in axis.values()):
        raise ValueError("an explicit SOMA predicate or coordinate slice is required")
    fmt = params.get("format", "h5ad")
    if fmt not in ("h5ad", "zarr"):
        raise ValueError("output format must be h5ad or zarr")
    measurement, layer = params.get("measurement", "RNA"), params.get("X_name", "data")
    for key in (measurement, layer):
        if (
            not isinstance(key, str)
            or not key
            or len(key) > 255
            or "/" in key
            or ":" in key
            or "\\" in key
            or key in (".", "..")
        ):
            raise ValueError(
                "measurement and X_name must be local SOMA collection keys"
            )
    return limits, axes, fmt, measurement, layer


def _count(tables, limit):
    n, size = 0, 0
    for table in tables:
        n += table.num_rows
        size += table.nbytes
        if size > 64 << 20:
            raise ValueError("SOMA selected axis metadata exceeds 64 MiB")
        if n > limit:
            raise ValueError("SOMA axis exceeds requested dimension bound")
        _rss()
    if not n:
        raise ValueError("SOMA slice selected an empty axis")
    return n


def _read_slice(root, axes, limits, measurement, layer):
    import tiledb
    import tiledbsoma as soma

    timestamp = time.time_ns() // 1_000_000
    _check_groups(tiledb, root, timestamp)
    config = {
        "soma.init_buffer_bytes": str(1 << 20),
        "sm.mem.total_budget": str(256 << 20),
        "sm.compute_concurrency_level": "2",
        "sm.io_concurrency_level": "2",
    }
    context = soma.SOMATileDBContext(tiledb_config=config)
    queries = {
        k: soma.AxisQuery(
            value_filter=v["value_filter"], coords=(v["coords"],) if v["coords"] else ()
        )
        for k, v in axes.items()
    }
    with soma.Experiment.open(
        str(root), mode="r", context=context, tiledb_timestamp=timestamp
    ) as exp:
        with exp.axis_query(
            measurement, obs_query=queries["obs"], var_query=queries["var"]
        ) as query:
            # Query.n_obs/var themselves can materialize all join IDs. Count Arrow
            # chunks first and do not request the matrix until the dimensions pass.
            obs = _count(query.obs(), limits["max_obs"])
            var = _count(query.var(), limits["max_vars"])
            if obs * var > limits["max_entries"]:
                raise ValueError("SOMA slice exceeds the matrix entry bound")
            data = query.to_anndata(layer)
            if data.shape != (obs, var):
                raise ValueError("SOMA matrix shape disagrees with selected axes")
            _rss()
            return data, {
                "experiment_version": f"tiledb-timestamp-ms:{exp.tiledb_timestamp_ms}",
                "soma_package_version": soma.__version__,
                "soma_encoding_version": str(exp.metadata["soma_encoding_version"]),
                "soma_timestamp_ms": int(exp.tiledb_timestamp_ms),
            }


def execute(
    operation: str, inputs: dict[str, Path], parameters: dict, outputs: Path
) -> dict:
    if operation != "soma_slice" or set(inputs) != {"experiment"}:
        raise ValueError("soma_slice requires one bound local experiment")
    root = _local_uri(inputs["experiment"])
    source_uri = _source_uri(parameters.get("source_soma_uri", root.as_uri()))
    limits, axes, fmt, measurement, layer = _options(
        dict(parameters, source_soma_uri=source_uri)
    )
    dest = _local_uri(outputs) / f"slice.{fmt}"
    if dest.is_relative_to(root) or dest.exists() or not root.is_dir():
        raise ValueError("SOMA requires a local input directory and fresh output")
    _rss()
    data, version = _read_slice(root, axes, limits, measurement, layer)
    with TemporaryDirectory(dir=outputs) as scratch:
        stage = Path(scratch) / dest.name
        if fmt == "h5ad":
            data.write_h5ad(stage)
        else:
            data.write_zarr(stage)
        digest = hash_artifact(stage, max_entries=100_000, max_bytes=512 << 20)
        peak = _rss()
        stage.rename(dest)
    return {
        "status": "completed",
        "schema_version": "devbench.soma-slice/1",
        "soma_uri": source_uri,
        "uri": source_uri,
        **version,
        "predicate": axes,
        "query": axes,
        "measurement": measurement,
        "X_name": layer,
        "n_obs": data.n_obs,
        "n_vars": data.n_vars,
        "bounds": limits,
        "artifact": dest.name,
        "slice_sha256": digest["sha256"],
        "sha256": digest["sha256"],
        "size_bytes": digest["size_bytes"],
        "rss_peak_bytes": peak,
        "worker_peak_rss_bytes": peak,
        "worker_rss_limit_bytes": WORKER_RSS,
        "control_rss_limit_bytes": CONTROL_RSS,
        "control_peak_rss_bytes": parameters.get("control_peak_rss_bytes"),
        "offline_only": True,
        "classification": parameters.get("classification", "unclassified"),
        "clinical_release_allowed": False,
    }
