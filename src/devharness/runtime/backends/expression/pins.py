"""Reproducibility pins for the installed offline fixture worker."""

import platform
import sys
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from pydeseq2 import utils

from devharness.bio.estimands.evidence import Builder, Evidence
from devharness.bio.methods.registry import Method, Registration, register
from devharness.custody.v3.codec import Codec, canonical, require
from devharness.runtime.backends.local import executable, fingerprint

LOCK = "7972a90627a151d2b7e652cdca8136047ba50e63cfb95ad1966085d368951f8b"
UPSTREAM = "90491819baca8d0329a27f559a107277577d16cc6ae2aae0a8a33739755cde88"
VERSIONS = {
    "numpy": "2.5.3",
    "pandas": "2.3.3",
    "scipy": "1.18.1",
    "pydeseq2": "0.5.4",
    "scikit-learn": "1.9.0",
}


@dataclass(frozen=True, slots=True)
class Pins:
    method: Method
    registration: Registration
    environment: str
    evidence: Evidence


def pin(codec: Codec, method: Method) -> Pins:
    """Compute this host's exact fixture identity before T06 intake. No downloaded assets."""
    wire = Builder(codec)
    versions = {name: version(name) for name in VERSIONS}
    require(
        sys.version_info[:2] == (3, 13)
        and versions == VERSIONS
        and fingerprint(Path(utils.__file__)) == UPSTREAM,
        "INPUT_MISMATCH",
    )
    root = Path(__file__).resolve().parent
    handler = wire.artifact(
        "expression-handler",
        canonical([[p.name, fingerprint(p)] for p in sorted(root.glob("*.py"))]),
    )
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
        libraries=[],
        numerical_policy=tolerance,
    )
    return Pins(
        method, register(codec, method, environment=env, handler=handler), env, wire.freeze()
    )
