"""Independent R2.1 shape inventory and minimal counterexamples before any execution."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from .schema import CATALOG, ROOT, SCHEMA, example, validate, validate_envelope

DOCS = ROOT / "docs" / "v3"
HERE = Path(__file__).resolve().parent


def test_reviewed_inventory() -> None:
    source = (DOCS / "CONTRACTS.md").read_text()
    reviewed = re.findall(r"^(\w+)\((.*?)\)$", source, re.M | re.S)
    assert len(reviewed) == 39
    counts = [0, 0, 0, 0]
    for name, spec in reviewed:
        fields = dict(field.strip().split(":") for field in spec.split(","))
        actual = CATALOG["records"][name]["fields"]
        assert actual.keys() == fields.keys(), name
        for key, spelling in fields.items():
            field = actual[key]
            counts[0] += 1
            counts[1] += spelling.endswith("?")
            assert field.endswith("?") == spelling.endswith("?"), (name, key)
            base = spelling.strip("[]?")
            if base == "D":
                counts[2] += 1
                assert field.strip("+[]{}?").startswith(("@", "!")), (name, key)
            if base.startswith("@"):
                counts[3] += 1
                assert field.strip("+[]{}?") == base
            assert spelling.startswith("[") == field.startswith(("[", "{", "+[", "+{"))
            if "|" in base:
                assert set(CATALOG["enums"][field]) == set(base.split("|"))
    assert counts == [433, 63, 217, 18]


def test_catalog_closed_and_linked() -> None:
    types = SCHEMA["$defs"]
    for name, info in CATALOG["records"].items():
        assert info["owner"] in ("custody", "bio", "runtime", "interfaces")
        assert info["invariants"] and set(info["invariants"]) <= CATALOG["invariants"].keys()
        shape = types[name]
        assert shape["additionalProperties"] is False
        assert set(shape["required"]) == set(shape["properties"]) == set(info["fields"])
        for code in info["fields"].values():
            target = code.strip("+[]{}?")
            if target.startswith("@"):
                assert set(target[1:].split("|")) <= CATALOG["records"].keys(), (name, code)
            elif target.startswith("!"):
                assert target[1:] in CATALOG["raw"], (name, code)
            else:
                assert target in types, (name, code)
    for ref in re.findall(r'"#/\$defs/(\w+)"', json.dumps(SCHEMA)):
        assert ref in types
    assert "L4" not in json.dumps(SCHEMA)


@pytest.mark.parametrize("name", sorted(CATALOG["records"].keys() - {"Envelope"}))
def test_required_closed_payload(name: str) -> None:
    payload = example(name)
    validate(name, payload)
    with pytest.raises(ValueError):
        validate(name, {**payload, "caller_override": True})
    for field in payload:
        with pytest.raises(ValueError):
            validate(name, {k: v for k, v in payload.items() if k != field})


@pytest.mark.parametrize("case", json.loads((HERE / "wire_cases.json").read_text()))
def test_wire(case: dict[str, Any]) -> None:
    name = case["type"]
    good = {**example(name), **case["positive"]}
    validate(name, good)
    for attack in case["negative"]:
        with pytest.raises(ValueError):
            validate(name, {**good, **attack})


def test_envelope_confusion_and_privilege() -> None:
    good = {
        "schema_version": "urn:devharness:v3:Genesis:1",
        "workspace_mode": "public_only",
        "workspace_id": "11111111-1111-4111-8111-111111111111",
        "privacy_domain_id": "22222222-2222-4222-8222-222222222222",
        "clinical_release_allowed": False,
        "payload": {"kind": "events"},
    }
    validate_envelope(good)
    patches: list[dict[str, Any]] = [
        {"schema_version": "urn:devharness:v3:Genesis:2"},
        {"schema_version": "urn:devharness:v3:Task:1"},
        {"workspace_id": "ffffffff-ffff-ffff-ffff-ffffffffffff"},
        {"payload": {"kind": "events", "override": True}},
        {"clinical_release_allowed": True},
        {"clinical_release_allowed": 0},
        {"clinical_release_allowed": None},
        {"tier": "L4"},
    ]
    for patch in patches:
        with pytest.raises(ValueError):
            validate_envelope({**good, **patch})


def test_finite_construction_order() -> None:
    # At least one finite construction without forward digest placeholders.
    records = CATALOG["records"]
    ready: set[str] = set()

    def available(code: str) -> bool:
        if code.endswith("?") or code.startswith(("[", "{")):
            return True
        choices = code.strip("+[]{}@").split("|")
        return any(name in ready or name not in records for name in choices)

    while True:
        added = {
            n
            for n, meta in records.items()
            if all(available(code) for code in meta["fields"].values())
        } - ready
        if not added:
            break
        ready.update(added)
    assert records.keys() - ready == set()


def test_golden_envelopes() -> None:
    from .schema import BASE

    BASE.check_schema(SCHEMA)
    vectors = json.loads((ROOT / "contracts/v3/vectors.json").read_text())
    for row in vectors["records"].values():
        validate_envelope(row["envelope"])


def test_inline_set_order() -> None:
    related = example("Relatedness")
    related["blocks"][0]["members"] = ["a", "z"]
    validate("Relatedness", related)
    related["blocks"][0]["members"].reverse()
    with pytest.raises(ValueError, match="unsorted"):
        validate("Relatedness", related)


def test_review_limits() -> None:
    review = example("Review")
    for tier in ("L2", "L3"):
        promoted = review | {"maximum_tier": tier}
        with pytest.raises(ValueError):
            validate("Review", promoted)
        promoted.update(qualification_proof="1" * 64, diagnostic_results=["2" * 64])
        if tier == "L3":
            with pytest.raises(ValueError):
                validate("Review", promoted)
            promoted.update(replication_evidence=["3" * 64, "4" * 64])
        validate("Review", promoted)
    with pytest.raises(ValueError):
        validate(
            "SupportedStatement",
            example("SupportedStatement") | {"observed_direction": "two_sided"},
        )
