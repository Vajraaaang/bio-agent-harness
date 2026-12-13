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


def test_pair_mask_has_single_interpretation(gold: Record) -> None:
    rows = gold["records"]
    law = rows["law"]["envelope"]
    roster = rows["roster"]["envelope"]
    units = rows["unit_axis"]["envelope"]
    opening = rows["opening"]["envelope"]
    expected = ["K11", "K03", "K02", "K04", "K14", "K06", "K08", "K10"]
    assert codec.fixture_active_keys(opening, law, units, roster, b"\x02") == expected
    for target, field in [(law, "arms"), (roster, "pairs"), (units, "keys")]:
        target["payload"][field].reverse()
        with pytest.raises(ValueError, match="assignment"):
            codec.fixture_active_keys(opening, law, units, roster, b"\x02")
        target["payload"][field].reverse()
    for raw in [b"", b"\x00", b"\x02\x00"]:
        with pytest.raises(ValueError, match="assignment"):
            codec.fixture_active_keys(opening, law, units, roster, raw)


def test_cursor_scope(gold: Record) -> None:
    records = gold["records"]
    query = records["cursor_query"]["envelope"]
    scope = records["cursor_scope"]["envelope"]
    codec.verify_cursor(records, query, scope)
    for change in ("artifact", "filter", "order", "limit", "branch_id"):
        other = copy.deepcopy(query)
        other["payload"][change] = 1 if change == "limit" else "changed"
        with pytest.raises(ValueError, match="cursor"):
            codec.verify_cursor(records, other, scope)
    for change in ("verb", "study_id", "branch_id"):
        altered = copy.deepcopy(scope)
        altered["payload"][change] = "changed"
        with pytest.raises(ValueError, match="cursor"):
            codec.verify_cursor(records, query, altered)


def test_required_source_attestation(gold: Record) -> None:
    records = gold["records"]
    key = records["curator_key"]["envelope"]
    codec.verify_source(records, key)
    for name, field in [
        ("source", "object"),
        ("source", "source"),
        ("source_proof", "attestation"),
        ("source_proof", "statement"),
        ("raw_measurement", "source_attestation"),
    ]:
        changed = copy.deepcopy(records)
        changed[name]["envelope"]["payload"][field] = "0" * 64
        with pytest.raises(ValueError, match="source"):
            codec.verify_source(changed, key)
    with pytest.raises(ValueError, match="key"):
        codec.verify_source(records, records["author_key"]["envelope"])


def test_visible_plan_is_assignment_blind(gold: Record) -> None:
    rows = gold["records"]
    # A signer can enumerate every arm label and every observation-map hash.
    # Its visible metadata path is blind, while the commitment stays fixed.
    codec.verify_blind_path(rows)
    design = rows["design"]["envelope"]
    plan = rows["plan"]["envelope"]
    blind = rows["blind"]["envelope"]["payload"]
    guesses: list[str] = []
    for mask in range(256):
        observations = [
            {
                **rows[f"blind{i}"]["envelope"]["payload"],
                "treatment_group": "active" if (mask >> (i // 2)) & 1 == i % 2 else "control",
                "assignment_evidence": "a" * 64,
            }
            for i in range(16)
        ]
        realized = [
            codec.digest("Observation", codec.envelope("Observation", o)) for o in observations
        ]
        selected = codec.digest(
            "ObservationMap", codec.envelope("ObservationMap", blind | {"observations": realized})
        )
        cohort = rows["cohort"]["envelope"]
        leaked = cohort | {"payload": cohort["payload"] | {"observations": selected}}
        compromised = design | {
            "payload": design["payload"]
            | {"observation_mapping": selected, "cohort": codec.digest("Cohort", leaked)}
        }
        guess = plan | {
            "payload": plan["payload"] | {"design": codec.digest("DesignTemplate", compromised)}
        }
        guesses.append(codec.digest("FrozenPlan", guess))
    # The deliberately leaky graph admits a unique mask. No such guess hits the signed plan.
    assert [i for i, h in enumerate(guesses) if h == guesses[2]] == [2]
    assert rows["plan"]["digest"] not in guesses
    for field in ("observation_mapping", "cohort"):
        changed = copy.deepcopy(rows)
        changed["design"]["envelope"]["payload"][field] = selected
        with pytest.raises(ValueError, match="blind"):
            codec.verify_blind_path(changed)


@pytest.mark.parametrize(
    ("origin", "view", "changes"),
    [
        ("study_open", "overview", []),
        ("study_state", "design", ["a" * 64]),
        ("study_state", "design", []),
    ],
)
def test_study_watermark(origin: str, view: str, changes: list[str]) -> None:
    from .make_vectors import Corpus, stub, uid
    from .schema import example, validate, validate_envelope

    c = Corpus()
    request = dict(study_id=uid(52), branch_id=uid(50), view=view, cursor=None)
    query = c.add("cursor_query", "StudyStateRequest", request)
    scope = c.add(
        "cursor_scope",
        "QueryScope",
        dict(study_id=uid(52), branch_id=uid(50), verb="study_state", query=query),
    )
    body = c.add(
        "cursor_body",
        "CursorBody",
        dict(
            principal_id=uid(20),
            revision=9,
            scope=scope,
            filter=stub("fixed filter"),
            order="ascending",
            tie_key="9",
            event_prefix=stub("prefix"),
            expires_at="2031-01-01T00:00:00.000000Z",
        ),
    )
    grant = c.sign(
        "cursor_grant", "Attestation", dict(actor_id=uid(90), purpose="cursor", subject=body)
    )
    cursor = c.add("cursor", "Cursor", dict(body=body, signature=grant))
    projection = example("StudyProjection") | dict(
        study_id=uid(52), branch_id=uid(50), revision=9, cursor=cursor, changes=changes
    )
    for record in c.records.values():
        validate_envelope(record["envelope"])
    validate("StudyProjection", projection)
    with pytest.raises(ValueError):
        validate("StudyProjection", projection | {"cursor": None})
    follow = request | {"cursor": cursor}
    validate("StudyStateRequest", follow)
    codec.verify_study_cursor(c.records, projection, follow, origin, view, uid(20))
    for field, other in (
        ("study_id", uid(55)),
        ("branch_id", uid(51)),
        ("view", "claims"),
        ("cursor", None),
    ):
        with pytest.raises(ValueError, match="cursor"):
            codec.verify_study_cursor(
                c.records, projection, follow | {field: other}, origin, view, uid(20)
            )
    with pytest.raises(ValueError, match="cursor"):
        codec.verify_study_cursor(
            c.records, projection | {"revision": 10}, follow, origin, view, uid(20)
        )
    with pytest.raises(ValueError, match="cursor"):
        codec.verify_study_cursor(c.records, projection, follow, origin, view, uid(21))
    if view != "overview":
        with pytest.raises(ValueError, match="cursor"):
            codec.verify_study_cursor(c.records, projection, follow, "study_open", view, uid(20))
