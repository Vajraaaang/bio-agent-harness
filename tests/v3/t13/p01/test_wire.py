"""Frozen acceptance controls for the non-authorizing envelope."""

import hashlib

import pytest

from devharness.custody.v3.codec import Context, Refusal

WORKSPACE = "00000000-0000-4000-8000-000000000001"
DOMAIN = "00000000-0000-4000-8000-000000000002"
CONTEXT = Context(WORKSPACE, DOMAIN, "public_only")
# Deliberate opaque references. Only a shape control, never evidence of closure.
STUB = (
    b'{"clinical_release_allowed":false,"domain":"00000000-0000-4000-8000-000000000002",'
    b'"format":"qualification.development/1","kind":"Hold","payload":{"authority":"NONE",'
    b'"closure":null,"enabled":false,"estimator_qualification":"NOT_EVALUATED","evidence":['
    b'{"bytes":9,"content":"'
    + b"1" * 64
    + b'","media":"application/json","schema":"'
    + b"2" * 64
    + b'"}],"reasons":["REFERENCE_MISSING"],"scope":"'
    + b"3" * 64
    + b'"},"workspace":"00000000-0000-4000-8000-000000000001"}'
)


def test_independent_control() -> None:
    assert (
        hashlib.sha256(b"devharness.qualification.development/1/Hold\0" + ORIGINAL_STUB).hexdigest()
        == "14f127eaf9bcbcb03f34f77518db8efb2af79464e9fa91755a4ef032bf34273b"
    )


ORIGINAL_STUB = STUB
STUB = STUB.replace(b"development/1", b"development/2")


def test_disabled_wire() -> None:
    from devharness.bio.qualification.contracts import decode_artifact

    assert (
        decode_artifact(STUB, CONTEXT, "Hold").digest
        == hashlib.sha256(b"devharness.qualification.development/2/Hold\0" + STUB).hexdigest()
    )
    for bad in (
        STUB + b"\n",
        STUB.replace(b"false", b"true"),
        ORIGINAL_STUB,
        STUB.replace(b'"domain"', b'"extra":null,"domain"'),
        STUB.replace(b'"enabled"', b'"enabled":false,"enabled"'),
        STUB.replace(b"NONE", b"GRANTED"),
        STUB.replace(b":9,", b":9007199254740992,"),
        STUB.replace(b":9,", b":1e-400,"),
        STUB.replace(b":9,", b":NaN,"),
    ):
        with pytest.raises(Refusal):
            decode_artifact(bad, CONTEXT, "Hold")
