"""Read the transport files directly. The oracle constructor is deliberately absent."""

import json
from fractions import Fraction
from pathlib import Path

import pytest

from devharness.bio.qualification.contracts import (
    Snapshot,
    freeze_view,
    restrict_seal,
    specification,
    validate_artifact,
    validate_judgment,
    validate_plan,
    validate_seal,
)
from devharness.custody.v3.codec import Fields, Refusal, canonical

from ...custody.test_codec import CONTEXT, PIN

HERE = Path(__file__).parent
LITERAL = json.loads((HERE / "v2/literal.json").read_bytes())


def entries(values: dict[str, str]) -> dict[str, bytes]:
    return {
        k: bytes.fromhex(v[4:]) if v.startswith("hex:") else v.encode() for k, v in values.items()
    }


def original() -> dict[str, bytes]:
    return entries(json.loads((HERE / "t00.json").read_bytes()))


def snapshot(data: Fields) -> Snapshot:
    objects = original() | entries(data["objects"])
    return Snapshot(
        CONTEXT,
        PIN,
        canonical(data["policy"]),
        tuple(objects.items()),
        floors=(canonical(data["floor"]),),
    )


def test_machine_table() -> None:
    path = HERE.parents[3] / "docs/v3/tasks/T13/01/v2/formats.json"
    assert path.read_bytes() == specification() + b"\n"


def test_closed_literal() -> None:
    snap = snapshot(LITERAL)
    objects = dict(snap.objects)
    assert len(set(LITERAL["ids"])) >= 14
    for kind, key in LITERAL["ids"].items():
        expected = "Hold" if kind == "early_hold" else kind
        view = restrict_seal(objects[key], snap) if expected == "ObservationSeal" else snap
        assert validate_artifact(objects[key], view, expected).digest == key
    plan = validate_plan(objects[LITERAL["ids"]["Plan"]], snap)
    assert plan.delta == Fraction(1, 840) and plan.enabled is False
    assert freeze_view(plan.plan.raw, snap) == canonical(LITERAL["view"])


def test_abort_literal() -> None:
    aborted = LITERAL["aborted"]
    ids = aborted["ids"]
    assert not set(ids).intersection({"CaseInventory", "Intent", "Debit", "Assessment", "Judgment"})
    snap = snapshot(aborted)
    objects = dict(snap.objects)
    second = validate_plan(objects[ids["Plan"]], snap)
    assert second.plan.payload["previous"] == ids["Closure"] and second.delta == Fraction(1, 1680)


def test_q30_no_early_opening() -> None:
    data = LITERAL
    objects = entries(data["objects"])
    before = {k: objects[k] for k in data["pre_open"]}
    assert not (set(before) & set(data["openings"]))
    assert set(before) | set(data["openings"]) | set(data["final"]) == objects.keys()
    assert not {data["roles"].get(k) for k in before} & {"Truth", "Reconstruction", "Comparison"}
    snap = Snapshot(
        CONTEXT,
        PIN,
        canonical(data["policy"]),
        tuple(
            ({k: v for k, v in original().items() if k in data["t00_pre_open"]} | before).items()
        ),
        view=canonical(data["view"]),
        floors=(canonical(data["seal_floor"]),),
    )
    seal = before[data["ids"]["ObservationSeal"]]
    assert validate_seal(seal, snap).digest == data["ids"]["ObservationSeal"]
    called = []

    def reader() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        called.append(1)
        return objects[data["ids"]["Judgment"]], tuple((k, objects[k]) for k in data["openings"])

    for name in ("observations_root", "history_root", "inventory"):
        bad = json.loads(seal)
        bad["payload"][name] = "1" * 64
        with pytest.raises(Refusal):
            validate_judgment(canonical(bad), snap, reader)
        assert called == []
    assert validate_judgment(seal, snap, reader).digest == data["ids"]["Judgment"]
    assert called == [1]
    key = next(k for k in data["openings"] if data["roles"].get(k) == "Truth")
    objects[key] = canonical(dict(json.loads(objects[key]), mask=512))
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_judgment(seal, snap, reader)
    assert called == [1, 1] and seal == before[data["ids"]["ObservationSeal"]]


@pytest.mark.parametrize(
    "case", json.loads((HERE / "v2/adverse.json").read_bytes()), ids=lambda v: v["case"]
)
def test_adverse(case: Fields) -> None:
    from hashlib import sha256

    snap = snapshot(LITERAL)
    if case["kind"] == "ObservationSeal":
        snap = restrict_seal(dict(snap.objects)[case["control"]], snap)
    obj = json.loads(dict(snap.objects)[case["control"]])
    obj["payload"].update(case["replace"])
    raw = canonical(obj)
    assert sha256(raw).hexdigest() == case["raw_sha256"]
    with pytest.raises(Refusal) as failure:
        validate_artifact(raw, snap, case["kind"])
    assert str(failure.value) == case["reason"]


@pytest.mark.parametrize("old", json.loads((HERE / "superseded.json").read_bytes()))
def test_superseded_role_tables_rejected(old: Fields) -> None:
    from devharness.bio.qualification.contracts.historical import inspect_original

    raw = old["raw"].encode()
    table = (HERE.parents[3] / "docs/v3/tasks/T13/01/formats.json").read_bytes().rstrip()
    assert inspect_original(raw, CONTEXT, "Scope", table).digest == old["digest"]
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"):
        validate_artifact(raw, snapshot(LITERAL), "Scope")


def test_recheck_private_plan_against_retained_view() -> None:
    data = LITERAL
    full = snapshot(data)
    seal = dict(full.objects)[data["ids"]["ObservationSeal"]]
    exposed = restrict_seal(seal, full)
    assert dict(exposed.objects) == entries(
        json.loads((HERE / "v2/pre_open.json").read_bytes())["objects"]
    )
    private = {k: v for k, v in full.objects if k not in dict(exposed.objects)}

    def opening() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        return private[data["ids"]["Judgment"]], tuple(private.items())

    key = data["ids"]["Plan"]
    private[key] = private[key].replace(b'"k":21', b'"k":20')
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_judgment(seal, exposed, opening)
    del private[key]
    with pytest.raises(Refusal, match="REFERENCE_MISSING"):
        validate_judgment(seal, exposed, opening)
