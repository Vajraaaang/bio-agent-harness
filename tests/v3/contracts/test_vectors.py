"""Adversarial checks on the wire format, independent of any production V3 reader."""

from __future__ import annotations

import copy
import json
import math
import random
import struct
import subprocess
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from . import codec
from .make_vectors import PATH, build

type Record = dict[str, Any]


@pytest.fixture
def gold() -> Record:
    value: Record = codec.parse(PATH.read_text(encoding="utf-8"))
    return value


@pytest.mark.parametrize(
    "raw",
    [
        '{"a":1,"a":2}',
        '{"a":[{"x":0,"\\u0078":1}]}',
        "NaN",
        "Infinity",
        "-Infinity",
        "1e999",
        "1e-999",
        "9007199254740991.3",
        "0.99999999999999999",
        "1.00000000000000000000001",
        "9007199254740990.9",
        "9007199254740992",
        "-9007199254740992",
        "9.007199254740992e15",
        '"\\ud800"',
        '{"\\udfff":true}',
        '"\n"',
        "\ufeff{}",
    ],
)
def test_reject_ambiguous_bytes(raw: str) -> None:
    with pytest.raises(ValueError):
        codec.parse(raw)


def test_canonical_bytes() -> None:
    assert codec.canonical(codec.parse('{"b":1.0,"a":-0.0}')) == b'{"a":0,"b":1}'
    assert codec.canonical([1e-6, 1e-7, 5e-324]) == b"[0.000001,1e-7,5e-324]"
    assert codec.canonical({"\ufffd": True, "😀": False}) == '{"😀":false,"�":true}'.encode()
    assert codec.canonical("é") != codec.canonical("e\u0301")
    assert codec.canonical({"x": None}) != codec.canonical({})
    assert codec.canonical([1, 2]) != codec.canonical([2, 1])
    for bad in (float("inf"), float("nan"), 2**53, "\udfff", {1: 0}):
        with pytest.raises(ValueError):
            codec.canonical(bad)


def test_golden_bytes_in_two_runtimes(gold: Record) -> None:
    assert gold == build()
    assert sha256(bytes.fromhex(gold["raw"]["hex"])).hexdigest() == gold["raw"]["sha256"]
    for row in gold["jcs"]:
        assert codec.jcs(json.loads(row["json"])).decode() == row["canonical"]
    for row in gold["records"].values():
        wire = row["envelope"]
        assert codec.canonical(wire).decode() == row["canonical"]
        assert codec.digest(wire["schema_version"].split(":")[-2], wire) == row["digest"]
    script = Path(__file__).resolve().with_name("vectors.mjs")
    subprocess.run(["node", str(script), str(PATH)], check=True)


def test_domain_and_context(gold: Record) -> None:
    row = gold["records"]["plan"]
    wire = row["envelope"]
    with pytest.raises(ValueError, match="domain"):
        codec.digest("MethodIdentity", wire)
    assert codec.digest("FrozenPlan", wire | {"workspace_mode": "private_offline"}) != row["digest"]
    assert sha256(codec.canonical(wire)).hexdigest() != row["digest"]


def test_binary64_spelling_parity() -> None:
    """Independent ECMAScript spelling of a fixed broad finite sample, including subnormals."""
    rng = random.Random(271828)
    samples = (struct.unpack(">d", rng.randbytes(8))[0] for _ in range(20_000))
    values = [x for x in samples if math.isfinite(x)]
    assert len(values) == 19_987
    script = (
        "process.stdout.write(JSON.stringify(JSON.parse(require('fs').readFileSync(0,'utf8'))))"
    )
    expected = subprocess.check_output(["node", "-e", script], input=json.dumps(values).encode())
    assert codec.jcs(values) == expected


def test_cursor_attestation(gold: Record) -> None:
    rows = gold["records"]
    codec.verify_cursor(rows)
    for field in (
        "principal_id",
        "revision",
        "filter",
        "order",
        "tie_key",
        "event_prefix",
        "expires_at",
    ):
        changed = copy.deepcopy(rows)
        changed["cursor_body"]["envelope"]["payload"][field] = "swapped"
        with pytest.raises(ValueError, match="cursor"):
            codec.verify_cursor(changed)
    changed = copy.deepcopy(rows)
    changed["cursor_grant"]["envelope"]["payload"]["purpose"] = "seal"
    with pytest.raises(ValueError, match="signature"):
        codec.verify_cursor(changed)


def test_signature_binding(gold: Record) -> None:
    records = gold["records"]
    for signed, entry in gold["signatures"].items():
        wire = records[signed]["envelope"]
        key = records[entry["key"]]["envelope"]
        codec.verify(wire, key)
        changed = copy.deepcopy(wire)
        changed["payload"]["signature"] = "00" * 64
        with pytest.raises(ValueError, match="signature"):
            codec.verify(changed, key)
        with pytest.raises(ValueError, match="signature"):
            codec.verify(wire | {"payload": wire["payload"] | {"extra": True}}, key)
        with pytest.raises(ValueError, match="key"):
            codec.verify(
                wire, records["reviewer_key" if signed == "author" else "author_key"]["envelope"]
            )


@pytest.mark.parametrize(
    "field",
    [
        "plan",
        "scoped_revision",
        "dependency_versions",
        "authorized_intent_id",
        "witnessed_prefix",
        "actor_id",
        "role",
        "nonce",
        "expires_at",
    ],
)
def test_no_unsigned_scope(gold: Record, field: str) -> None:
    records = gold["records"]
    grant = records["author"]["envelope"]
    grant["payload"][field] = "tampered"
    with pytest.raises(ValueError, match="signature"):
        codec.verify(grant, records["author_key"]["envelope"])


def test_no_missing_or_substituted_assessors(gold: Record) -> None:
    records = gold["records"]
    trusted = {n: records[n + "_key"]["envelope"] for n in ("assessor1", "assessor2")}
    codec.verify_catalog(records, trusted)
    signatures = records["qualification"]["envelope"]["payload"]["assessor_signatures"]
    for invalid in (
        [],
        signatures[:1],
        signatures[:1] * 2,
        [records["author"]["digest"], signatures[0]],
    ):
        changed = copy.deepcopy(records)
        changed["qualification"]["envelope"]["payload"]["assessor_signatures"] = invalid
        with pytest.raises(ValueError, match="assessors"):
            codec.verify_catalog(changed, trusted)
    for name, field in [
        ("qualification", "method_digest"),
        ("qualification", "environment_digest"),
        ("method", "implementation_digest"),
    ]:
        changed = copy.deepcopy(records)
        changed[name]["envelope"]["payload"][field] = "0" * 64
        with pytest.raises(ValueError, match="method"):
            codec.verify_catalog(changed, trusted)
    changed = copy.deepcopy(records)
    changed["qualification"]["envelope"]["payload"]["heldout_evaluation_digest"] = "0" * 64
    with pytest.raises(ValueError, match="assessors"):
        codec.verify_catalog(changed, trusted)
    with pytest.raises(ValueError, match="key"):
        codec.verify_catalog(records, trusted | {"assessor1": records["author_key"]["envelope"]})


def test_family_plan_links(gold: Record) -> None:
    records = gold["records"]
    codec.verify_family(records)
    for name, field, replacement in [
        ("plan", "testing_family", None),
        ("plan", "testing_family", records["family"]["digest"]),
        ("family", "slot_id", records["plan"]["envelope"]["workspace_id"]),
        ("family", "plan_digest", records["family"]["digest"]),
        ("family", "hypothesis_count", 999),
    ]:
        changed = copy.deepcopy(records)
        changed[name]["envelope"]["payload"][field] = replacement
        with pytest.raises(ValueError, match="family"):
            codec.verify_family(changed)


def test_idempotency_and_witness_ancestry(gold: Record) -> None:
    records = gold["records"]
    command = records["command"]["envelope"]
    assert codec.replay(command, copy.deepcopy(command)) == "replay"
    assert codec.replay(command, records["conflict"]["envelope"]) == "conflict"
    assert codec.replay(command, records["command2"]["envelope"]) == "new"
    codec.verify_prefixes(records)
    for name, field in [
        ("event2", "previous_event_sha256"),
        ("event", "command_sha256"),
        ("event2", "domain_sequence"),
        ("command", "payload"),
        ("intent", "family"),
        ("append", "expected_previous_digest"),
        ("append", "intent_digest"),
        ("append", "intent_id"),
        ("append", "event_history_digest"),
        ("prefix", "event_count"),
        ("migration", "destination_root"),
    ]:
        changed = copy.deepcopy(records)
        changed[name]["envelope"]["payload"][field] = "0" * 64
        with pytest.raises(ValueError, match="prefix"):
            codec.verify_prefixes(changed)


def test_hiding_and_controlled_opening(gold: Record) -> None:
    """A37. Enumerate every legal assignment against the allowed view."""
    records = gold["records"]
    opening = records["opening"]["envelope"]
    visible = records["commitment"]["envelope"]
    assert set(visible["payload"]) == {"commitment"}
    assert opening["payload"]["secret"].encode() not in codec.canonical(visible)
    support = [sha256(bytes([i])).hexdigest() for i in range(256)]
    assert opening["payload"]["assignment"] in support
    for assignment in support:
        assert assignment.encode() not in codec.canonical(visible)
        guess = copy.deepcopy(opening)
        guess["payload"]["assignment"] = assignment
        guess["payload"]["secret"] = "0" * 64
        with pytest.raises(ValueError, match="commitment"):
            codec.open_assignment(visible, guess, authorized=True)
    codec.open_assignment(visible, opening, authorized=True)
    assert (
        records["design"]["envelope"]["payload"]["assignment_commitment"]
        == records["commitment"]["digest"]
    )
    with pytest.raises(ValueError, match="denied"):
        codec.open_assignment(visible, opening, authorized=False)
    for name in ("intent_id", "partition_id", "assignment_law", "assignment"):
        changed = copy.deepcopy(opening)
        changed["payload"][name] = "tampered"
        with pytest.raises(ValueError, match="commitment"):
            codec.open_assignment(visible, changed, authorized=True)
