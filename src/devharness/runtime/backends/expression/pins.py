"""Reproducibility pins for the installed offline fixture worker."""

import csv
import platform
import sys
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution, version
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


def _native(name: str, origin: Path) -> dict[str, str]:
    """Observe numerical wheel binaries. RECORD is local metadata, not attestation."""
    dist = distribution(name)
    record = dist.read_text("RECORD")
    require(record, "INPUT_MISMATCH")
    assert record
    root = Path(str(dist.locate_file(""))).resolve()
    require(origin.resolve() == root / name / "__init__.py", "INPUT_MISMATCH")
    observed: dict[str, str] = {}
    for row in csv.reader(record.splitlines()):
        require(len(row) == 3, "INPUT_MISMATCH")
        key, expected, _ = row
        path = Path(key)
        if path.suffix not in {".so", ".dylib", ".dll", ".pyd"} and ".so." not in path.name:
            continue
        require(
            key not in observed
            and path.as_posix() == key
            and path.parts[0] in {name, f"{name}.libs"}
            and ".." not in path.parts,
            "INPUT_MISMATCH",
        )
        binary = (root / path).resolve(strict=True)
        require(binary.is_relative_to(root / path.parts[0]), "INPUT_MISMATCH")
        digest = fingerprint(binary)
        value = urlsafe_b64encode(bytes.fromhex(digest)).decode().rstrip("=")
        require(expected == f"sha256={value}", "INPUT_MISMATCH")
        observed[key] = digest
    require(observed, "INPUT_MISMATCH")
    return observed


def pin(codec: Codec, method: Method) -> Pins:
    """Fingerprint this offline source checkout before T06 intake, for fixtures only."""
    try:
        return _pin(codec, method)
    except (OSError, PackageNotFoundError, csv.Error, UnicodeError) as exc:
        raise Refusal("INPUT_MISMATCH") from exc


def _pin(codec: Codec, method: Method) -> Pins:
    # PyDESeq2 imports its grid helpers from utils and vice versa. Load utils first.
    from pydeseq2 import grid_search

    wire = Builder(codec)
    runtime = Path(__file__).resolve().parents[2]
    checkout = runtime.parents[2]
    versions = {name: version(name) for name in VERSIONS}
    require(
        sys.version_info[:2] == (3, 13)
        and versions == VERSIONS
        and fingerprint(checkout / "uv.lock") == LOCK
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
    lock = wire.artifact("expression-lock", canonical([LOCK, versions, UPSTREAM]))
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
