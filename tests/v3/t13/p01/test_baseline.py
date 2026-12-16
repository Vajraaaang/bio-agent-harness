"""Supply original public T00 records, never development answers."""

import json
from hashlib import sha256
from pathlib import Path

from devharness.bio.estimands.evidence import Builder, Evidence
from devharness.bio.methods.registry import Method, register
from devharness.custody.v3.codec import canonical

from ...custody.fixtures import CODEC


def records(*bundles: Evidence) -> dict[str, str]:
    obj = {r.digest: r.raw.decode() for b in bundles for r in b.records}
    obj.update({sha256(x).hexdigest(): x.decode() for b in bundles for x in b.objects})
    return obj


def original_fixture() -> bytes:
    wire = Builder(CODEC)
    lock = wire.artifact("expression-lock", canonical(["public development", "offline"]))
    python = wire.artifact("expression-python", canonical(["3.13", "engineering"]))
    handler = wire.artifact("expression-handler", canonical(["software_fixture"]))
    tol = wire.add("Tolerance", comparison="exact", absolute=0, relative=0)
    env = wire.add(
        "Environment",
        os="fixture",
        architecture="fixture",
        lock=lock,
        image=None,
        interpreter=python,
        libraries=[],
        numerical_policy=tol,
    )
    wire.add("ClaimClasses", permitted=["fisher_sharp_null"])
    reg = register(CODEC, Method.FISHER, environment=env, handler=handler)
    return (
        json.dumps(records(wire.freeze(), reg.evidence), sort_keys=True, indent=2).encode() + b"\n"
    )


def test_original_bytes() -> None:
    assert original_fixture() == Path(__file__).with_name("t00.json").read_bytes()
