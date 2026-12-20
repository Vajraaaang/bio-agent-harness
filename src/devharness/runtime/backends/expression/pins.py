"""Reproducibility pins for the installed offline fixture worker."""

import csv
import os
import platform
import sys
from base64 import urlsafe_b64encode
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.metadata import Distribution, PackageNotFoundError, distribution, version
from pathlib import Path

import numpy
import scipy
from pydeseq2 import utils

from devharness.bio.estimands.evidence import Builder, Evidence
from devharness.bio.methods.registry import Method, Registration, register
from devharness.custody.v3.codec import Codec, Refusal, canonical, require
from devharness.runtime.backends.local import executable, fingerprint

LOCK = "7972a90627a151d2b7e652cdca8136047ba50e63cfb95ad1966085d368951f8b"
UPSTREAM = "90491819baca8d0329a27f559a107277577d16cc6ae2aae0a8a33739755cde88"
GRID_SEARCH = "e916fba3e8f54e886b58f9bf3f8603197029bb198864bf4db04001d04a6f977e"
VERSIONS = {
    "h5py": "3.16.0",
    "matplotlib": "3.11.1",
    "numpy": "2.5.3",
    "pandas": "2.3.3",
    "pyarrow": "23.0.1",
    "pydantic": "2.13.5",
    "pydantic-core": "2.46.5",
    "pydeseq2": "0.5.4",
    "scikit-learn": "1.9.0",
    "scipy": "1.18.1",
    "zarr": "3.4.2",
}


@dataclass(frozen=True, slots=True)
class Pins:
    method: Method
    registration: Registration
    environment: str
    evidence: Evidence


def _record(dist: Distribution) -> Iterator[tuple[str, str]]:
    record = dist.read_text("RECORD")
    require(record, "INPUT_MISMATCH")
    assert record
    for row in csv.reader(record.splitlines(), strict=True):
        require(len(row) == 3, "INPUT_MISMATCH")
        yield row[0], row[1]


def _sha256_field(digest: str) -> str:
    value = urlsafe_b64encode(bytes.fromhex(digest)).decode().rstrip("=")
    return f"sha256={value}"


def _lock_source(runtime: Path) -> str:
    base = runtime.parents[1]
    if base.name == "src":
        require(fingerprint(base.parent / "uv.lock") == LOCK, "INPUT_MISMATCH")
        return "expression-lock"

    # Wheels carry the reviewed digest in this module, not the checkout lock file.
    dist = distribution("devharness")
    require(
        Path(str(dist.locate_file(""))).resolve() == base and dist.read_text("WHEEL"),
        "INPUT_MISMATCH",
    )
    source = Path(__file__).resolve()
    key = source.relative_to(base).as_posix()
    hashes = [digest for path, digest in _record(dist) if path == key]
    require(hashes == [_sha256_field(fingerprint(source))], "INPUT_MISMATCH")
    return "expression-wheel-lock-reference"


def _binary(path: Path) -> bool:
    return path.suffix in {".so", ".dylib", ".dll", ".pyd"} or ".so." in path.name


def _installed(directory: Path) -> Iterator[Path]:
    """Enumerate even unloaded extensions and bundled libraries. Propagate read errors."""
    require(not directory.is_symlink(), "INPUT_MISMATCH")
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.is_dir():
                yield from _installed(Path(entry.path))
            elif _binary(Path(entry.name)):
                require(entry.is_file(follow_symlinks=False), "INPUT_MISMATCH")
                yield Path(entry.path)


def _loaded(name: str) -> Iterator[Path]:
    # The import set varies by process. It constrains coverage, never the pin bytes.
    for key, module in tuple(sys.modules.items()):
        if not key.startswith(name + "."):
            continue
        filename = getattr(module, "__file__", None)
        origin = getattr(getattr(module, "__spec__", None), "origin", None)
        for location in (filename, origin):
            if location and _binary(path := Path(location)):
                yield path.resolve(strict=True)


def _native(name: str, origin: Path) -> dict[str, str]:
    """Observe numerical wheel binaries. RECORD is local metadata, not attestation."""
    dist = distribution(name)
    root = Path(str(dist.locate_file(""))).resolve()
    require(origin.resolve() == root / name / "__init__.py", "INPUT_MISMATCH")
    installed = set(_installed(root / name))
    libraries = root / f"{name}.libs"
    if libraries.exists() or libraries.is_symlink():
        installed.update(_installed(libraries))
    require(installed and installed.issuperset(_loaded(name)), "INPUT_MISMATCH")
    observed: dict[str, str] = {}
    for key, expected in _record(dist):
        path = Path(key)
        if not _binary(path):
            continue
        binary = root / path
        require(
            path.as_posix() == key and not path.is_absolute() and binary in installed,
            "INPUT_MISMATCH",
        )
        installed.remove(binary)
        digest = fingerprint(binary)
        require(expected == _sha256_field(digest), "INPUT_MISMATCH")
        observed[key] = digest
    require(not installed, "INPUT_MISMATCH")
    return observed


def pin(codec: Codec, method: Method) -> Pins:
    """Fingerprint the offline fixture installation before T06 intake."""
    try:
        return _pin(codec, method)
    except (OSError, PackageNotFoundError, csv.Error, UnicodeError) as exc:
        raise Refusal("INPUT_MISMATCH") from exc


def _pin(codec: Codec, method: Method) -> Pins:
    # PyDESeq2 imports its grid helpers from utils and vice versa. Load utils first.
    from pydeseq2 import grid_search

    wire = Builder(codec)
    runtime = Path(__file__).resolve().parents[2]
    lock_source = _lock_source(runtime)
    versions = {name: version(name) for name in VERSIONS}
    require(
        sys.version_info[:2] == (3, 13)
        and versions == VERSIONS
        and fingerprint(Path(utils.__file__)) == UPSTREAM
        and fingerprint(Path(grid_search.__file__)) == GRID_SEARCH,
        "INPUT_MISMATCH",
    )
    files = [
        runtime / "backends/local.py",
        runtime / "eligibility/service.py",
        *(runtime / "backends/expression").glob("*.py"),
        *(runtime / "storage").glob("*.py"),
    ]
    handler = wire.artifact(
        "expression-handler",
        canonical([[p.relative_to(runtime).as_posix(), fingerprint(p)] for p in sorted(files)]),
    )
    native = _native("numpy", Path(numpy.__file__)) | _native("scipy", Path(scipy.__file__))
    library = wire.artifact("expression-native", canonical(native))
    lock = wire.artifact(lock_source, canonical([LOCK, versions, UPSTREAM]))
    interpreter = wire.artifact(
        "expression-python", canonical([sys.version, fingerprint(executable("python"))])
    )
    tolerance = wire.add("Tolerance", comparison="exact", absolute=0.0, relative=0.0)
    env = wire.add(
        "Environment",
        os=platform.system(),
        architecture=platform.machine(),
        lock=lock,
        image=None,
        interpreter=interpreter,
        libraries=[library],
        numerical_policy=tolerance,
    )
    return Pins(
        method, register(codec, method, environment=env, handler=handler), env, wire.freeze()
    )
