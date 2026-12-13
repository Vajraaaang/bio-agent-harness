"""The reviewed corpus, not a production codec round trip, defines the oracle."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from devharness.custody.v3.codec import Codec, Context, Refusal, canonical, jcs, parse
from tests.v3.contracts.make_vectors import uid
from tests.v3.contracts.schema import SCHEMA, example

from devharness.custody.canonical import canonical_json_bytes
from devharness.custody.dag import EMPTY_ROOT
from devharness.custody.ledger import GENESIS_SHA256

SOURCE = Path(__file__).resolve().parents[3] / "contracts/v3"
VECTORS = json.loads((SOURCE / "vectors.json").read_bytes())
PIN = (json.dumps(SCHEMA, ensure_ascii=False, indent=2) + "\n").encode()
CONTEXT = Context(uid(1), uid(2), "public_only")


@pytest.fixture(scope="module")
def codec() -> Codec:
    return Codec(CONTEXT, PIN)


def test_reviewed_corpus(codec: Codec) -> None:
    for case in VECTORS["jcs"]:
        assert jcs(json.loads(case["json"])) == case["canonical"].encode()
    records = VECTORS["records"]
    assert len(records) == 77
    for row in records.values():
        wire = row["envelope"]
        raw = row["canonical"].encode()
        obj = codec.decode(json.dumps(wire).encode())
        assert obj.raw == raw
        independent = sha256(wire["schema_version"].encode() + b"\0" + raw).hexdigest()
        assert obj.digest == independent == row["digest"]
        assert obj.payload == wire["payload"]
    for name, data in VECTORS["signatures"].items():
        obj = codec.decode(records[name]["canonical"].encode())
        assert codec.message(obj).hex() == data["preimage_hex"]


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a": [ {"a": 0, "\\u0061": 1} ]}',
        b"1 0",
        b"NaN",
        b"Infinity",
        b"-Infinity",
        b"1e999",
        b"1e-999",
        b"-0.99999999999999999",
        b"9007199254740991.1",
        b"9.007199254740992e15",
        b"9007199254740992",
        b'{"\\udfff":0}',
        b'"\\ud800"',
        b'"\xff"',
        b"\xef\xbb\xbf{}",
        b"1.0000000000000000000000000000001",
        b"[" * 1024 + b"]" * 1024,
    ],
)
def test_lexical_profile(raw: bytes) -> None:
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        parse(raw)


def test_version_context_and_immutability(codec: Codec) -> None:
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"):
        Codec(CONTEXT, PIN + b" ")
    original = codec.make("Genesis", {"kind": "budget"})
    original.payload["kind"] = "events"
    assert original.payload["kind"] == "budget"
    assert codec.make("Genesis", {"kind": "events"}).digest != original.digest
    wire = json.loads(original.raw)
    for field, value in [
        ("workspace_id", uid(4)),
        ("privacy_domain_id", uid(4)),
        ("workspace_mode", "private_offline"),
        ("clinical_release_allowed", True),
        ("clinical_release_allowed", 0),
        ("schema_version", "urn:devharness:v3:Genesis:2"),
        ("extra", None),
    ]:
        with pytest.raises(Refusal):
            codec.decode(json.dumps(wire | {field: value}).encode())
    with pytest.raises(Refusal):
        codec.make("Task", example("Task") | {"reasons": ["STALE_LEASE", "REVOKED"]})
    with pytest.raises(Refusal):
        codec.make("Task", example("Task") | {"reasons": ["REVOKED", "REVOKED"]})
    task = example("Task")
    del task["publication_id"]
    with pytest.raises(Refusal):
        codec.make("Task", task)
    with pytest.raises(Refusal):
        codec.make("Approval", example("Approval") | {"expires_at": "2025-02-29T00:00:00.000000Z"})


def test_legacy_codec_stays_distinct(codec: Codec) -> None:
    sample = {"\ufffd": 1.0, "😀": -0.0}
    assert canonical_json_bytes(sample) == '{"�":1.0,"😀":-0.0}'.encode()
    assert canonical(sample) == '{"😀":0,"�":1}'.encode()
    assert GENESIS_SHA256 == sha256(b"devharness.ledger.v2.genesis").hexdigest()
    assert EMPTY_ROOT == sha256(b"").hexdigest()
    assert not {GENESIS_SHA256, EMPTY_ROOT} & {
        codec.make("Genesis", {"kind": k}).digest for k in ("events", "execution")
    }
