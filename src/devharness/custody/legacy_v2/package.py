"""Metadata-only V2 ZIP view. Never extract, execute or render active content."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from devharness.custody.canonical import parse_strict_json
from devharness.custody.fs import FILE_FLAGS
from devharness.custody.v3.codec import Fields, Refusal, digest_key, require

from .snapshot import MAX_ENTRIES, stamp, transfer


@dataclass(frozen=True)
class Package:
    bundled: int
    references: tuple[str, ...]
    missing: tuple[str, ...]
    tier: str
    replayable: bool = False


def document(z: ZipFile, name: str) -> Fields:
    require(z.getinfo(name).file_size <= 1 << 20)
    body: Fields = parse_strict_json(z.read(name))
    require(type(body) is dict and body.get("clinical_release_allowed") is False)
    return body


def verify(z: ZipFile) -> Package:
    names = set(z.namelist())
    require(
        len(names) == len(z.filelist) <= MAX_ENTRIES
        and sum(i.file_size for i in z.filelist) <= 256 << 20
    )
    for info in z.filelist:
        name = info.filename
        require(
            name == info.orig_filename
            and name == Path(name).as_posix()
            and not name.startswith("/")
            and ".." not in Path(name).parts
            and "\\" not in name
            and not stat.S_ISLNK(info.external_attr >> 16)
            and not info.flag_bits & 1
        )
    manifest = document(z, "MANIFEST.json")
    require(manifest["schema_version"] == "devharness.package/2", "UNKNOWN_VERSION")
    report = document(z, "report.json")
    require(
        report["workspace_mode"] == report["session"]["workspace_mode"] == "public_only",
        "FORBIDDEN",
    )
    require(report["session"]["session_id"] == manifest["session_id"])
    tier = report["kpis"]["evidence_tier"]
    require(tier in ("none", "L1", "L2", "L3"))
    inventory = report["data_and_design"]["artifact_inventory"]
    items = {item["artifact_id"]: digest_key(item["sha256"]) for item in inventory}
    require(
        len(items) == len(inventory)
        and all(i.get("privacy_class", "public") == "public" for i in inventory),
        "FORBIDDEN",
    )
    files = document(z, "SHA256SUMS.json")["files"]
    require(set(files) == names - {"SHA256SUMS.json"})
    for key, digest in files.items():
        with z.open(key) as stream:
            require(transfer(stream, z.getinfo(key).file_size, None) == digest, "INPUT_MISMATCH")
    used = set()
    for bundle in manifest["bundled_files"]:
        key = bundle["path"]
        require(
            key not in used
            and files[key] == items.pop(bundle["artifact_id"]) == bundle["sha256"]
            and z.getinfo(key).file_size == bundle["size_bytes"]
        )
        used.add(key)
    refs = []
    for ref in manifest["referenced_inputs"]:
        require(
            ref["reason"] in ("intake_reference_only", "exceeds_package_size_cap")
            and items.pop(ref["artifact_id"]) == ref["sha256"]
        )
        refs.append(ref["sha256"])
    return Package(len(used), tuple(refs), tuple(items.values()), tier)


def inspect_package(path: Path) -> Package:
    require(path == path.resolve() and path.is_absolute(), "FORBIDDEN")
    try:
        with os.fdopen(os.open(path, FILE_FLAGS | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            require(stat.S_ISREG(meta.st_mode) and meta.st_size <= 256 << 20 and meta.st_nlink == 1)
            with ZipFile(stream) as z:
                package = verify(z)
            require(stamp(meta) == stamp(path.lstat()))
            return package
    except Refusal:
        raise
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        BadZipFile,
        CompressionError,
        EOFError,
        RuntimeError,
        AttributeError,
    ) as exc:
        raise Refusal("UNKNOWN_HISTORY") from exc
