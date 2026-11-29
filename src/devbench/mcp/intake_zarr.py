"""Project checked Zarr v3 metadata into the pinned v2 array reader."""

import math
from copy import deepcopy
from dataclasses import dataclass
from itertools import product
from pathlib import PurePosixPath
from types import SimpleNamespace

import numpy as np

from devbench.core.zarr_expression_store import _array_metadata
from devbench.engine.workflow_operations import OperationBlocked

from ._sources import BLOCK, MAX_MEMBERS, QUOTA, pinned_file, scoped_path


def _chunk_name(array, tail):
    encoding = array["chunk_key_encoding"]
    name = encoding["name"]
    separator = encoding.get("configuration", {}).get(
        "separator", "/" if name == "default" else "."
    )
    if name not in {"default", "v2"} or separator not in {".", "/"}:
        raise ValueError("Unsupported Zarr chunk key encoding")
    coords = tail.split(separator)
    if name == "default" and coords.pop(0) != "c":
        return None
    if len(coords) != len(array["shape"]) or not all(c.isdecimal() for c in coords):
        return None
    return ".".join(coords) or "0"


def _crc32c_byte(value):
    # Reflected Castagnoli polynomial, as specified by the Zarr CRC32C codec.
    for _ in range(8):
        value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
    return value


_CRC32C_TABLE = tuple(_crc32c_byte(i) for i in range(256))


def _crc32c(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc = _CRC32C_TABLE[(crc ^ byte) & 255] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


@dataclass(frozen=True)
class _Shard:
    grid: tuple[int, ...]  # Number of inner chunks along each shard axis.
    endian: str
    checksum: bool
    location: str


def _index_format(codecs):
    names = [codec["name"] for codec in codecs]
    if names not in (["bytes"], ["bytes", "crc32c"]):
        raise ValueError("Unsupported Zarr shard index codecs")
    config = codecs[0].get("configuration", {})
    endian = config.get("endian", "little")
    if (
        set(config) - {"endian"}
        or endian not in {"big", "little"}
        or (len(codecs) == 2 and codecs[1].get("configuration"))
    ):
        raise ValueError("Invalid Zarr shard index codec configuration")
    return ("<" if endian == "little" else ">"), len(codecs) == 2


def _project_array(item):
    meta = deepcopy(item)
    codecs = meta["codecs"]
    if [codec["name"] for codec in codecs] != ["sharding_indexed"]:
        return _array_metadata(meta), None
    config = codecs[0]["configuration"]
    outer = meta["chunk_grid"]["configuration"]["chunk_shape"]
    inner = config["chunk_shape"]
    if (
        not 1 <= len(outer) == len(inner) == len(meta["shape"]) <= 32
        or any(type(n) is not int or n < 1 for n in [*inner, *outer])
        or any(a % b for a, b in zip(outer, inner, strict=True))
    ):
        raise ValueError("Invalid Zarr shard grid")
    grid = tuple(a // b for a, b in zip(outer, inner, strict=True))
    if math.prod(grid) > MAX_MEMBERS:
        raise OperationBlocked(QUOTA)
    location = config.get("index_location", "end")
    if location not in {"start", "end"}:
        raise ValueError("Invalid Zarr shard index location")
    endian, checksum = _index_format(config["index_codecs"])
    meta["codecs"] = config["codecs"]
    meta["chunk_grid"]["configuration"]["chunk_shape"] = inner
    return _array_metadata(meta), _Shard(grid, endian, checksum, location)


def _index_entries(tree, physical, digest, shard):
    entries = math.prod(shard.grid)
    index_bytes = entries * 16
    index_length = index_bytes + (4 if shard.checksum else 0)
    path = scoped_path(tree.path, physical)
    with pinned_file(path, tree.until, expected=digest) as (stream, _, size):
        if size < index_length:
            raise ValueError("Truncated Zarr shard index")
        offset = size - index_length if shard.location == "end" else 0
        stream.seek(offset)
        data = stream.read(index_bytes)
        if shard.checksum and _crc32c(data) != int.from_bytes(stream.read(4), "little"):
            raise ValueError("Zarr shard index CRC32C mismatch")
    data_start, data_end = (
        (0, offset) if shard.location == "end" else (index_length, size)
    )
    bounds = np.frombuffer(data, dtype=shard.endian + "u8").reshape(entries, 2)
    missing = (1 << 64) - 1
    members = []
    for coord, (pos, length) in zip(
        product(*(range(n) for n in shard.grid)), bounds, strict=True
    ):
        begin, count = int(pos), int(length)
        if begin == count == missing:
            continue
        if begin < data_start or begin + count > data_end:
            raise ValueError("Zarr inner chunk exceeds shard data bounds")
        if count > 32 * BLOCK:
            raise OperationBlocked(QUOTA)
        members.append((coord, begin, count))
    intervals = sorted((begin, begin + count) for _, begin, count in members)
    if any(a[1] > b[0] for a, b in zip(intervals, intervals[1:], strict=False)):
        raise ValueError("Overlapping Zarr inner chunk ranges")
    return members


def _inspected_arrays(tree):
    metadata, arrays = {}, {}
    for key, item in tree.metadata.items():
        if PurePosixPath(key).name != "zarr.json":
            continue
        prefix = key.removesuffix("zarr.json")
        metadata[prefix + ".zattrs"] = item.get("attributes", {})
        if item.get("node_type") == "group":
            metadata[prefix + ".zgroup"] = {"zarr_format": 2}
        elif prefix.split("/")[0] in {"obs", "var", "X"}:
            projected, shard = _project_array(item)
            metadata[prefix + ".zarray"] = projected
            arrays[prefix.rstrip("/")] = (item, shard)
    return metadata, arrays


def _physical_chunks(tree, arrays):
    for key, digest in tree.array_chunks.items():
        for parent in PurePosixPath(key).parents:
            axis = str(parent)
            if axis not in arrays:
                continue
            item, shard = arrays[axis]
            suffix = _chunk_name(item, key[len(axis) + 1 :])
            if suffix is not None:
                physical = getattr(tree, "chunk_paths", {}).get(key, key)
                yield axis, suffix, digest, physical, shard
            break


def inspected_store(tree):
    if "zarr.json" not in tree.metadata:
        return tree
    metadata, arrays = _inspected_arrays(tree)
    chunks, paths, slices = {}, {}, {}
    slots = 0
    for axis, suffix, digest, physical, shard in _physical_chunks(tree, arrays):
        if shard is None:
            virtual = axis + "/" + suffix
            paths[virtual], chunks[virtual] = physical, digest
            continue
        slots += math.prod(shard.grid)
        if slots > MAX_MEMBERS:
            raise OperationBlocked(QUOTA)
        origin = [
            n * int(s) for n, s in zip(shard.grid, suffix.split("."), strict=True)
        ]
        for coord, begin, count in _index_entries(tree, physical, digest, shard):
            inner = ".".join(str(s + i) for s, i in zip(origin, coord, strict=True))
            virtual = axis + "/" + inner
            paths[virtual], chunks[virtual], slices[virtual] = (
                physical,
                digest,
                (begin, count),
            )
    return SimpleNamespace(
        path=tree.path,
        until=tree.until,
        sha256=tree.sha256,
        metadata=metadata,
        array_chunks=chunks,
        chunk_paths=paths,
        chunk_slices=slices,
    )


def spatial_metadata(tree, selected, count_slot):
    """Expose only bounded layout metadata and counts of independently named units."""
    import zarr

    from devbench.core.zarr_expression_store import _check_array
    from rna_kernels.spatial_io import _column, inspect_spatialdata

    from .intake import _LocalArrayStore

    root = tree.metadata.get("zarr.json", {}).get(
        "attributes", tree.metadata.get(".zattrs", {})
    )
    if "spatialdata_attrs" not in root:
        return None  # Legacy store.
    info = inspect_spatialdata(tree.path)
    info.update(
        count_table=None, counts_layer=count_slot, group_comparison_eligible=False
    )
    if selected is None:
        return info
    info["count_table"] = selected.path.name
    view = inspected_store(selected)
    for k, meta in view.metadata.items():
        if k.startswith("obs/") and k.endswith("/.zarray"):
            _check_array(meta)
            if meta.get("dtype") == "|O" and meta.get("filters") != [
                {"id": "vlen-utf8"}
            ]:
                raise ValueError("Unsupported spatial observation codec")
    obs = zarr.open_group(zarr.storage.KVStore(_LocalArrayStore(view)), mode="r")["obs"]
    if not {"donor_id", "section_id"} <= set(obs.keys()):
        return info
    from collections import Counter

    donors = _column(obs["donor_id"], 250000)
    sections = _column(obs["section_id"], 250000)
    arms = _column(obs["arm"], 250000) if "arm" in obs else [None] * len(donors)
    owners = {}
    by_donor = {}
    for donor, section, arm in zip(donors, sections, arms, strict=True):
        if not all(isinstance(v, str) and v.strip() for v in (donor, section)):
            return info
        if (
            owners.setdefault(section, donor) != donor
            or by_donor.setdefault(donor, arm) != arm
        ):
            return info
    counts = Counter(by_donor.values())
    info.update(
        n_sections=len(owners),
        arms=sorted(k for k in counts if isinstance(k, str)),
        n_donors=len(by_donor),
        group_comparison_eligible=None not in counts
        and len(counts) == 2
        and min(counts.values()) >= 3,
    )
    return info


def mudata_modalities(tree):
    """Identify MuData modality subgroups without opening matrix contents."""
    metadata = tree.metadata
    root = metadata.get(".zattrs", metadata.get("zarr.json", {}).get("attributes", {}))
    if str(root.get("encoding-type", "")).casefold() != "mudata":
        return ()
    names = {
        key.split("/")[1]
        for key in metadata
        if key.startswith("mod/") and len(key.split("/")) >= 3
    }
    if not 0 < len(names) <= 128:
        raise ValueError("MuData requires a bounded modality inventory")
    return tuple(sorted(names))
