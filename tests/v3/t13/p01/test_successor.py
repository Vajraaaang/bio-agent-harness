"""C02 public controls. Frozen assertions, original inputs and independently rehashed changes."""

import base64
import gzip
import hashlib
import json
import math
from fractions import Fraction
from typing import Any

import pytest

from devharness.bio.qualification.contracts import (
    Snapshot,
    adjust_family,
    decode_artifact,
    decode_page,
    descriptor,
    outward,
    restrict_seal,
    sentinel_index,
    validate_artifact,
    validate_judgment,
)
from devharness.bio.qualification.contracts.historical import inspect_original
from devharness.custody.v3.codec import Refusal

from ...custody.test_codec import CONTEXT, PIN
from .vectors import HERE, Row, h, page, root, text, uid

V2 = HERE / "v2"


class Packet:
    def __init__(self) -> None:
        packet = json.loads(gzip.decompress((V2 / "completed.json.gz").read_bytes()))
        self.ids: dict[str, str] = packet["ids"]
        self.raw = {k: base64.b64decode(v, validate=True) for k, v in packet["objects"].items()}
        self.policy: Row = packet["policy"]
        self.floor: Row = packet["floor"]
        self.journal = tuple((i, actor, v.encode()) for i, actor, v in packet["journal"])
        self.subjects = tuple(s.encode() for s in packet["subjects"])
        self.before = packet["pre_open"]

    def snapshot(self) -> Snapshot:
        return Snapshot(
            CONTEXT,
            PIN,
            text(self.policy),
            tuple(self.raw.items()),
            self.journal,
            (text(self.floor),),
            self.subjects,
        )

    def value(self, d: Row) -> Any:
        return json.loads(self.raw[d["content"]])

    def rows(self, role: str, d: Row) -> list[Row]:
        return list(decode_page(role, self.raw[d["content"]]))

    def body(self, kind: str) -> Row:
        x: Row = json.loads(self.raw[self.ids[kind]])["payload"]
        return x

    def put(self, role: str, x: Any) -> Row:
        raw = page(x) if type(x) is list else x if type(x) is bytes else text(x)
        self.raw[h(raw)] = raw
        return descriptor(role, raw)

    def update(self, kind: str, body: Row) -> bytes:
        return text(dict(json.loads(self.raw[self.ids[kind]]), payload=body))

    def trace_change(self, role: str, changes: Row, honest: bool = False) -> bytes:
        j = self.body("Judgment")
        index = self.rows("CheckIndex", j["checks"])
        checks = [self.rows("Checks", r["data"])[0] for r in index]
        pos = next(i for i, c in enumerate(checks[:2]) if c["detected"])
        c = checks[pos]
        if role == "trace":
            trace = self.value(c["reconstruction"])
            trace["results"][1].update(changes)
            c["reconstruction"] = self.put("Reconstruction", trace)
        elif role == "check":
            c.update(changes)
        else:
            c["comparison"] = self.put("Comparison", dict(self.value(c["comparison"]), **changes))
        if honest:
            compare = self.value(c["comparison"])
            compare["features"][1]["component"] = False
            c["comparison"] = self.put("Comparison", compare)
            discrepancies = self.rows("Discrepancies", j["discrepancies"])
            discrepancies[pos]["discrepancies"] = ["ORACLE_MISMATCH"]
            j["discrepancies"] = self.put("Discrepancies", discrepancies)
        index[pos]["data"] = self.put("Checks", [c])
        j["checks"] = self.put("CheckIndex", index)
        obs = self.body("ObservationSeal")["observations_root"]
        rows = [
            dict(
                observations_root=obs,
                opening=r["truth"]["content"],
                check=dict(
                    r, execution=h(text([self.ids["Plan"], d["cell"], 0, r["opportunity"]]))
                ),
            )
            for r, d in zip(checks, index, strict=True)
        ]
        j["adjudication_root"] = root("adjudication", rows)
        return self.update("Judgment", j)


def test_portable_all_six() -> None:
    c = Packet()
    snap = c.snapshot()
    assert len(c.journal) == 12 and len(c.subjects) == 6
    seal = c.raw[c.ids["ObservationSeal"]]
    blind = restrict_seal(seal, snap)
    assert sorted(dict(blind.objects)) == c.before

    def open_cut() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        return c.raw[c.ids["Judgment"]], tuple((k, b) for k, b in snap.objects if k not in c.before)

    j = validate_judgment(seal, blind, open_cut)
    assert [r["detected"] for r in c.rows("Totals", j.payload["totals"])] == [0, 1] * 3
    assert all(not v["pass"] for v in c.body("Assessment")["limits"])
    assert validate_artifact(c.raw[c.ids["Hold"]], snap, "Hold").payload["authority"] == "NONE"


@pytest.mark.parametrize(
    "case", json.loads((V2 / "mutations.json").read_bytes()), ids=lambda c: c["case"]
)
def test_rehashed_mutation(case: Row) -> None:
    c = Packet()
    role = case["role"]
    original = c.ids["ObservationSeal"]
    if role in ("comparison", "trace", "check"):
        kind = "Judgment"
        changed = c.trace_change(role, case["values"])
    else:
        kind = "Assessment"
        a = c.body(kind)
        if role == "planning":
            a["planning"] = c.put("Planning", dict(c.value(a["planning"]), **case["values"]))
        elif role == "limit":
            a["limits"][0].update(case["values"])
        else:
            a.update(case["values"])
        changed = c.update(kind, a)
    with pytest.raises(Refusal) as error:
        validate_artifact(changed, c.snapshot(), kind)
    assert str(error.value) == case["expected"]
    assert original == c.ids["ObservationSeal"] and c.floor["debit"] == c.ids["Debit"]


def test_dissent_retained_and_not_certified() -> None:
    c = Packet()
    changed = c.trace_change("trace", dict(statistic="8/9"), honest=True)
    j = validate_artifact(changed, c.snapshot(), "Judgment")
    assert any(
        row["discrepancies"] == ["ORACLE_MISMATCH"]
        for row in c.rows("Discrepancies", j.payload["discrepancies"])
    )


@pytest.mark.parametrize(
    "fault", ["left", "right", "miss", "denominator", "roster", "purpose", "issuer", "root"]
)
def test_audit_mutations(fault: str) -> None:
    c = Packet()
    a = c.body("Assessment")
    limit = a["limits"][0]
    exact = c.value(limit["exact_check"])
    planning = c.value(a["planning"])
    roster = c.value(a["roster"])
    if fault == "left":
        exact.update(left=planning["misses"][0], cutoff=0)
    if fault == "right":
        exact["right"] = planning["misses"][0]
    if fault == "miss":
        planning["misses"][0] = exact["right"]
    if fault == "denominator":
        exact["delta_denominator"] = c.put("Integer", b"\x01")
    if fault == "roster":
        roster["subjects"].pop()
    if fault == "purpose":
        roster["subjects"][0]["prefix"] = "0" * 64
    if fault == "issuer":
        roster["subjects"][0]["actor"] = uid(50)
    if fault == "root":
        roster["subjects"][0]["reviewed"] = c.ids["Plan"]
    limit["exact_check"] = c.put("Exact", exact)
    a["planning"] = c.put("Planning", planning)
    a["roster"] = c.put("Roster", roster)
    c.floor["review"] = a["roster"]["content"]
    with pytest.raises(
        Refusal, match="INPUT_MISMATCH|UNCERTIFIED_LIMIT|ROLE_CONFLICT|UNKNOWN_HISTORY"
    ):
        validate_artifact(c.update("Assessment", a), c.snapshot(), "Assessment")


@pytest.mark.parametrize("r", json.loads((V2 / "arithmetic.json").read_bytes()))
def test_missing_adjustment(r: Row) -> None:
    keys = {k: h(k.encode()) for k in r["ids"]}
    labels = tuple(sorted(keys.values()))
    mapping = dict(zip(r["ids"], labels, strict=True))

    def exact(x: list[int] | None) -> Fraction | None:
        return Fraction(*x) if x is not None else None

    components = tuple((mapping[k], exact(r["p"][r["ids"].index(k)])) for k in r["order"])
    matched = adjust_family(labels, components)
    assert [(m.bh, m.holm) for m in matched] == [
        (exact(r["q"][r["ids"].index(k)]), exact(r["holm"][r["ids"].index(k)])) for k in r["order"]
    ]
    assert sum(m.rejected(Fraction(*r["cut"])) for m in matched) == r["rejections"]
    with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
        adjust_family(labels, components[:-1])
    with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
        adjust_family(labels, components[:-1] + components[:1])


@pytest.mark.parametrize(
    "target", [Fraction(1, 200), Fraction(1, 100), Fraction(1, 20), Fraction(4, 5)]
)
def test_outward(target: Fraction) -> None:
    lo = outward(target, "lower")
    hi = outward(target, "upper")
    assert lo <= target <= hi and math.nextafter(lo, math.inf) == hi
    assert math.nextafter(hi, -math.inf) == lo


def test_sentinel_prefix() -> None:
    assert sentinel_index((2**32 - 1, 8), 3) == 2
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        sentinel_index((1, 8), 3)
    with pytest.raises(Refusal, match="SENTINEL_EXHAUSTED"):
        sentinel_index((2**32 - 1,), 3)


def test_historical_cross_feed() -> None:
    original = json.loads((HERE / "literal.json").read_bytes())
    table = (HERE.parents[3] / "docs/v3/tasks/T13/01/formats.json").read_bytes().strip()
    for kind, key in original["ids"].items():
        name = "Hold" if kind == "early_hold" else kind
        raw = original["objects"][key].encode()
        old = inspect_original(raw, CONTEXT, name, table)
        assert old.raw == raw and old.digest == key and old.authority == "NONE"
        with pytest.raises(Refusal, match="UNKNOWN_VERSION"):
            decode_artifact(raw, CONTEXT, name)
    c = Packet()
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"):
        inspect_original(c.raw[c.ids["Hold"]], CONTEXT, "Hold", table)
    assert hashlib.sha256((HERE / "literal.json").read_bytes()).hexdigest() == (
        "fff24a1fb3391eccbbc8ba1ddebbf11d17bc524d751292c3dc067f5db47b83c6"
    )


def test_dissent_requires_fail() -> None:
    from devharness.bio.qualification.contracts import assessment_disposition

    c = Packet()
    j = c.trace_change("trace", dict(statistic="8/9"), honest=True)
    digest = h(b"devharness.qualification.development/2/Judgment\0" + j)
    c.raw[digest] = j
    a = c.body("Assessment")
    a["judgment"] = digest
    a["roster"] = c.put(
        "Roster", dict(c.value(a["roster"]), judgment=digest, subjects=[], status="MISSING")
    )
    c.floor["review"] = a["roster"]["content"]
    a["diagnostic_evidence"] = c.put(
        "Diagnostics", dict(judgment=digest, missing=[], violations=["ORACLE_MISMATCH"])
    )
    with pytest.raises(Refusal, match="UNQUALIFIED_METHODOLOGY"):
        validate_artifact(c.update("Assessment", a), c.snapshot(), "Assessment")
    a["decision"] = "FAIL"
    d = assessment_disposition(c.update("Assessment", a), c.snapshot())
    assert d.decision == "FAIL" and "ORACLE_MISMATCH" in d.reasons and not d.enabled


def test_original_verification_after_model_revocation() -> None:
    from devharness.bio.qualification.contracts import assessment_disposition

    c = Packet()
    a = c.body("Assessment")
    roster = c.value(a["roster"])
    instant = "2030-02-01T00:00:00.000000Z"
    roster["subjects"][0]["revoked"] = instant
    a["roster"] = c.put("Roster", roster)
    c.floor["review"] = a["roster"]["content"]
    raw = c.update("Assessment", a)
    assert "REVOKED" not in assessment_disposition(raw, c.snapshot()).reasons
    assert "REVOKED" in assessment_disposition(raw, c.snapshot(), as_of=instant).reasons


@pytest.mark.parametrize("cause", ["statistic", "minimum_with_ties", "q_bh"])
def test_proposed_journal_does_not_make_a_forged_archive_true(cause: str) -> None:
    from struct import pack, unpack_from

    from devharness.bio.qualification.contracts import validate_capture

    c = Packet()
    a = c.value(c.body("ObservationSeal")["accounting"])
    key = a["winners"][0]
    e = json.loads(c.raw[key])["payload"]
    cap = c.value(e["capture"])
    raw = c.raw[e["archive"]["content"]]
    frames = []
    pos = 0
    while pos < len(raw):
        n = unpack_from("<Q", raw, pos)[0]
        pos += 8
        frames.append(raw[pos : pos + n])
        pos += n
    header = json.loads(frames[0])
    count = header["records"]
    records = [json.loads(x) for x in frames[5 : 5 + count]]
    objects = frames[5 + count :]
    replacements: dict[str, str] = {}
    if cause != "q_bh":
        index = next(i for i, x in enumerate(objects) if b'"expression.fit/1"' in x)
        value = json.loads(objects[index])
        value["details"][cause] = "1/1024" if cause == "minimum_with_ties" else "8/9"
        old = objects[index]
        objects[index] = text(value)
        replacements[h(old)] = h(objects[index])
    else:
        position = next(
            i for i, v in enumerate(records) if v["schema_version"].endswith("FeatureResult:1")
        )
        records[position]["payload"]["q_bh"] = 0.5
    # Rebind native objects and typed references in original topological order.
    for i, obj in enumerate(records):
        prefix = obj["schema_version"].encode() + b"\0"
        before = frames[5 + i]
        raw_row = text(obj)
        for src, dest in replacements.items():
            if src.encode() in raw_row:
                raw_row = raw_row.replace(src.encode(), dest.encode())
                if obj["schema_version"].endswith("ObjectReference:1"):
                    raw_obj = json.loads(raw_row)
                    raw_obj["payload"]["byte_length"] = len(objects[index])
                    raw_row = text(raw_obj)
        if raw_row != before:
            replacements[h(prefix + before)] = h(prefix + raw_row)
            frames[5 + i] = raw_row
    header["results"] = [replacements.get(k, k) for k in header["results"]]
    frames[0] = text(header)
    frames[5 + count :] = objects
    cap["archive"] = c.put("Archive", b"".join(pack("<Q", len(x)) + x for x in frames))
    end = dict(c.value(cap["journal"]["terminal"]), archive=cap["archive"]["content"])
    cap["journal"]["terminal"] = c.put("Delta", text(end))
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_capture(text(cap), c.snapshot())
    original = c.journal
    c.journal = (original[0], (2, original[1][1], text(end)), *original[2:])
    with pytest.raises(Refusal, match="INVALID_RESULT|INPUT_MISMATCH"):
        validate_capture(text(cap), c.snapshot())


@pytest.mark.parametrize("which", ["roster", "actors", "equal"])
def test_completed_review_must_follow_final_winner(which: str) -> None:
    c = Packet()
    a = c.body("Assessment")
    s = c.body("ObservationSeal")
    acc = c.value(s["accounting"])
    path = c.rows("Path", acc["path"])
    stamp = "2030-01-01T00:00:00.500000Z"
    path[-1]["won"] = stamp
    acc["path"] = c.put("Path", path)
    c.floor["path"] = acc["path"]["content"]
    s["accounting"] = c.put("Accounting", acc)
    sealed = c.update("ObservationSeal", s)
    seal = h(b"devharness.qualification.development/2/ObservationSeal\0" + sealed)
    c.raw[seal] = sealed
    c.floor.update(seal=seal, closed=None, retained=None)
    j = c.update("Judgment", dict(c.body("Judgment"), seal=seal))
    key = h(b"devharness.qualification.development/2/Judgment\0" + j)
    c.raw[key] = j
    a.update(
        judgment=key,
        diagnostic_evidence=c.put(
            "Diagnostics", dict(c.value(a["diagnostic_evidence"]), judgment=key)
        ),
    )
    roster = c.value(a["roster"])
    roster.update(judgment=key)
    if which != "roster":
        roster["instant"] = stamp
    for actor in roster["subjects"]:
        actor["reviewed"] = key
        if which == "equal":
            actor.update(issued=stamp, admitted=stamp)
        actor["prefix"] = h(
            b"devharness.qualification.review/2\0"
            + text(
                [
                    c.policy["domain"],
                    c.policy["workspace"],
                    c.policy["account"],
                    a["plan"],
                    c.ids["Debit"],
                    seal,
                    key,
                    roster["policy"],
                    roster["purpose"],
                    actor["actor"],
                    actor["key"],
                    actor["issued"],
                    actor["admitted"],
                ]
            )
        )
    a["roster"] = c.put("Roster", roster)
    c.floor["review"] = a["roster"]["content"]
    raw = c.update("Assessment", a)
    if which == "equal":
        assert validate_artifact(raw, c.snapshot(), "Assessment").raw == raw
    else:
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            validate_artifact(raw, c.snapshot(), "Assessment")
