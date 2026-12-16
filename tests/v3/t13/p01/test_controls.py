"""Adversarial controls on public entry points, with original targets retained."""

import ast
import json
from dataclasses import replace
from fractions import Fraction

import pytest

from devharness.bio.qualification.contracts import (
    Refused,
    Snapshot,
    decode_artifact,
    decode_page,
    descriptor,
    encode_page,
    resolve_scope,
    restrict_seal,
    row_root,
    validate_artifact,
    validate_plan,
)
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.domain import validate

from ...custody.test_codec import CONTEXT, PIN
from .test_literal import LITERAL, snapshot
from .test_wire import STUB
from .vectors import FORMAT, HERE, Corpus, h, page, payload, root, text, uid


def cut(c: Corpus) -> Snapshot:
    floors = (text(c.floor()),) if "EnrollmentReservation" in c.ids else ()
    return Snapshot(CONTEXT, PIN, text(c.policy), tuple(c.objects.items()), floors=floors)


def test_reproduce() -> None:
    from .adverse import render
    from .vectors import restricted

    assert (HERE / "v2/pre_open.json").read_bytes() == restricted()

    assert (HERE / "v2/adverse.json").read_bytes() == render()
    assert (HERE / "v2/literal.json").read_bytes() == Corpus().render()
    assert (
        h((HERE.parents[3] / "docs/v3/tasks/T13/01/v2/formats.json").read_bytes().rstrip())
        == FORMAT
    )


def test_scope_missing_and_promotion() -> None:
    c = Corpus()
    with pytest.raises(Refusal, match="REFERENCE_MISSING"):
        validate_artifact(STUB, cut(c), "Hold")
    hold = resolve_scope(None, cut(c))
    assert isinstance(hold, Refused) and hold.evidence == (c.ids["Scope"],)
    raw = c.objects[c.ids["Scope"]]
    assert resolve_scope(raw, cut(c)) == decode_artifact(raw, CONTEXT, "Scope")
    incomplete = replace(cut(c), objects=())
    assert resolve_scope(raw, incomplete) == hold
    assert (
        hold.enabled,
        hold.authority,
        hold.estimator_qualification,
        hold.clinical_release_allowed,
    ) == (False, "NONE", "NOT_EVALUATED", False)
    with pytest.raises(Refusal, match="WRONG_DOMAIN"):
        decode_artifact(STUB, replace(CONTEXT, workspace_id=uid(10)), "Hold")
    with pytest.raises(Refusal, match="FORBIDDEN"):
        decode_artifact(STUB, replace(CONTEXT, workspace_mode="private"), "Hold")


@pytest.mark.parametrize(
    "attack",
    [
        "omit",
        "target",
        "order",
        "slot",
        "side",
        "duplicate",
        "extra",
        "alternative",
        "amount",
        "n",
        "attempt",
        "rate",
        "omit_cell",
    ],
)
def test_a32_q09_q24_q34_mandatory_family(attack: str) -> None:
    c = Corpus()
    before = c.objects[c.ids["Plan"]]
    assert validate_plan(before, cut(c)).delta == Fraction(1, 840)
    p = payload(c.objects, c.ids["Plan"])
    gates = p["gates"]
    changes = {
        "target": dict(target=[1, 20]),
        "slot": dict(slot=uid(99)),
        "side": dict(side="lower"),
        "alternative": dict(alternative=c.cells[1]["alternative"]),
        "rate": dict(planning_rate=[1, 8]),
    }
    if attack in changes:
        gates[1].update(changes[attack])
    elif attack == "amount":
        p["attempt_budget"] = [1, 20]
    elif attack in ("attempt", "n"):
        p[attack] = 49
    elif attack == "omit_cell":
        cell = p["cells"].pop(1)
        gates[:] = [g for g in gates if g["challenge"] != cell["id"]]
    elif attack == "omit":
        gates.pop()
    elif attack == "extra":
        gates.append(dict(gates[0], id=uid(500)))
    elif attack == "duplicate":
        gates[1] = dict(gates[0], id=uid(500))
    else:
        gates.reverse()
    p["k"] = len(gates)
    with pytest.raises(Refusal, match="FAMILY_MISMATCH|UNKNOWN_HISTORY|SCOPE_CHANGED"):
        validate_plan(c.objects[c.add("Plan", p)], cut(c))
    assert validate_plan(before, cut(c)).plan.raw == before


@pytest.mark.parametrize(
    "field",
    [
        "environment",
        "implementation",
        "predicate",
        "claims",
        "assumptions",
        "diagnostics",
        "tolerance",
        "generator",
        "closure",
    ],
)
def test_a08_q24_substitute_target(field: str) -> None:
    c = Corpus()
    replacement = c.scope["oracle"] if field in ("generator", "closure") else c.scope["method"]
    key = c.add("Scope", dict(c.scope, **{field: replacement}))
    with pytest.raises(Refusal, match="WRONG_DOMAIN"):
        validate_artifact(c.objects[key], cut(c), "Scope")


def test_a08_q24_rebind_generator() -> None:
    c = Corpus()
    old = json.loads(c.objects[c.scope["generator"]["content"]])
    new = c.put("Generator", dict(old, version="2"))
    key = c.add("Scope", dict(c.scope, generator=new))
    plan = c.add("Plan", dict(c.plan, scope=key))
    with pytest.raises(Refusal, match="SCOPE_CHANGED"):
        validate_plan(c.objects[plan], cut(c))


@pytest.mark.parametrize("attack", ["alias", "latent"])
def test_a36_q03_cross_page(attack: str) -> None:
    c = Corpus()
    c.cases(attack)
    with pytest.raises(Refusal, match="DUPLICATE_ID"):
        validate_artifact(c.objects[c.ids["CaseInventory"]], cut(c), "CaseInventory")


@pytest.mark.parametrize(
    "attack", ["short", "duplicate", "overlap", "wrong", "extra", "count", "missing"]
)
def test_q03_q21_rehash_broken_ranges(attack: str) -> None:
    c = Corpus()
    c.cases()
    rows = c.index[:]
    if attack == "short":
        rows.pop()
    elif attack == "duplicate":
        rows[1] = rows[0]
    elif attack == "wrong":
        rows[0]["data"] = rows[1]["data"]
    elif attack == "extra":
        rows.append(rows[-1])
    elif attack == "overlap":
        rows[0]["start"] = 1
    elif attack == "count":
        rows[0]["count"] = 2**53 - 1
    else:
        del c.objects[rows[0]["data"]["content"]]
    inv = payload(c.objects, c.ids["CaseInventory"])
    inv["page_index"] = c.put("InventoryIndex", rows)
    raw = c.objects[c.add("CaseInventory", inv)]
    with pytest.raises(Refusal, match="REFERENCE_MISSING|INPUT_MISMATCH"):
        validate_artifact(raw, cut(c), "CaseInventory")


def test_q05_q31_pending_and_alias() -> None:
    c = Corpus()
    c.reserve()
    key = c.ids["EnrollmentReservation"]
    first = cut(c)
    validate_artifact(c.objects[key], first, "EnrollmentReservation")
    for change in (
        dict(account=uid(999)),
        dict(id=uid(999)),
        dict(amount=[1, 80]),
        dict(attempt=2),
    ):
        alt = c.add("EnrollmentReservation", dict(payload(c.objects, key), **change))
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            validate_artifact(c.objects[alt], first, "EnrollmentReservation")
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_artifact(c.objects[key], replace(first, floors=()), "EnrollmentReservation")
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_artifact(
            c.objects[key],
            replace(first, floors=(text(dict(json.loads(first.floors[0]), pending=True)),)),
            "EnrollmentReservation",
        )


@pytest.mark.parametrize("zero", [False, True])
def test_q31_abort_preserves_spend(zero: bool) -> None:
    c = Corpus()
    if zero:
        c.reserve()
    else:
        c.cases("abort")
    c.abort(zero)
    next_plan = c.objects[c.ids["Plan"]]
    approved = cut(c)
    assert validate_plan(next_plan, approved).delta == Fraction(1, 1680)
    closure = payload(c.objects, c.ids["Closure"])
    assert closure["debit"] is closure["intent"] is closure["assessment"] is None
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_plan(
            next_plan, replace(approved, floors=(text(dict(c.floor(), retained="0" * 64)),))
        )
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_plan(c.objects[c.add("Plan", c.plan)], approved)
    charge = json.loads(c.objects[closure["charges"]["content"]])
    bad = c.put("Charges", dict(charge, amount=[0, 1]))
    c.add("Closure", dict(closure, charges=bad))
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_artifact(
            c.objects[c.ids["Closure"]],
            replace(cut(c), policy=text(dict(c.policy, attempts=c.policy["attempts"][:1]))),
            "Closure",
        )


def test_q30_observations_ignore_worker_but_preserve_history() -> None:
    values = []
    for worker in (50, 52):
        c = Corpus()
        c.cases()
        c.seal(worker)
        seal = validate_artifact(
            c.objects[c.ids["ObservationSeal"]],
            restrict_seal(c.objects[c.ids["ObservationSeal"]], cut(c)),
            "ObservationSeal",
        )
        c.judge()
        judgment = validate_artifact(c.objects[c.ids["Judgment"]], cut(c), "Judgment")
        values.append(
            (
                seal.payload["observations_root"],
                seal.payload["history_root"],
                judgment.payload["adjudication_root"],
            )
        )
    assert values[0][0] == values[1][0] and values[0][1] != values[1][1]
    assert values[0][2] == values[1][2]


def test_q30_opening_rebound_after_seal() -> None:
    c = Corpus()
    c.cases()
    c.seal()
    seal = c.objects[c.ids["ObservationSeal"]]
    c.truth[1]["nonce"] = "5" * 64
    c.judge()
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_artifact(c.objects[c.ids["Judgment"]], cut(c), "Judgment")
    assert validate_artifact(seal, restrict_seal(seal, cut(c)), "ObservationSeal").raw == seal


def test_q21_byte_caps_and_offsets() -> None:
    c = Corpus()
    c.cases()
    body = page(c.rows)
    assert encode_page("Opportunities", iter(c.rows)) == body
    assert decode_page("Opportunities", body) == tuple(c.rows)
    big = b"\xff" * 8
    for bad in (
        body[:-1],
        body + b"\0",
        b"",
        big + body[8:],
        body[:8] + big + body[16:],
        body[:8] + b"\0" * 8 + body[16:],
        body[:7],
        b"\0" * (2**20 + 1),
    ):
        with pytest.raises(Refusal):
            decode_page("Opportunities", bad)
    assert descriptor("Blind", bytes(2**20))["bytes"] == 2**20
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        descriptor("Blind", bytes(2**20 + 1))
    assert len(validate(b'"' + b"x" * (384 * 1024 - 2) + b'"')) == 384 * 1024
    with pytest.raises(Refusal):
        validate(b'"' + b"x" * (384 * 1024 - 1) + b'"')
    rows = c.roots["inventory"]
    assert row_root("inventory", 6, iter(rows)) == root("inventory", rows)
    with pytest.raises(Refusal):
        row_root("inventory", 6, iter(rows[:-1]))


def test_q21_limits_and_cycle() -> None:
    c = Corpus()
    snap = cut(c)
    raw = c.objects[c.ids["Plan"]]
    for entries in (
        snap.objects + (("1" * 64, b""),) * 4097,
        snap.objects + (("1" * 64, bytes(16 << 20)),),
    ):
        with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
            validate_plan(raw, replace(snap, objects=entries))
    with pytest.raises(Refusal, match="DUPLICATE_ID"):
        validate_plan(raw, replace(snap, objects=snap.objects + snap.objects[:1]))
    key = c.scope["method"]
    forged = json.loads(c.objects[key])
    forged["payload"]["implementation_digest"] = key
    c.objects[key] = text(forged)
    with pytest.raises(Refusal, match="CYCLE"):
        validate_plan(raw, cut(c))


@pytest.mark.parametrize(
    "bad",
    [
        "import evals.qualification.reference",
        "import tests.v3",
        "from devharness.runtime import storage",
        "import devharness.bio._private",
        "__import__('evals.qualification')",
        "import importlib\nimportlib.import_module('evals')",
    ],
)
def test_q19_architecture(bad: str) -> None:
    def check(source: str) -> None:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                for n in node.names:
                    assert n.name.split(".")[0] not in ("evals", "tests", "importlib")
                    assert not any(part.startswith("_") for part in n.name.split("."))
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(
                    ("evals", "tests", "devharness.runtime", "devharness.interfaces")
                )
            if isinstance(node, ast.Call):
                assert not isinstance(node.func, ast.Name) or node.func.id != "__import__"
                assert not isinstance(node.func, ast.Attribute) or node.func.attr != "import_module"

    for f in (HERE.parents[3] / "src/devharness/bio/qualification/contracts").glob("*.py"):
        check(f.read_text())
    with pytest.raises(AssertionError):
        check(bad)


def test_q19_markers_reference_imports() -> None:
    repo = HERE.parents[3]
    for path in ("src/devharness/bio/qualification", "evals/qualification", "tests/v3/t13"):
        tree = ast.parse((repo / path / "__init__.py").read_bytes())
        assert not any(isinstance(x, (ast.Import, ast.ImportFrom)) for x in ast.walk(tree))
    tree = ast.parse((HERE / "vectors.py").read_bytes())
    for x in ast.walk(tree):
        if isinstance(x, ast.ImportFrom):
            assert x.module in {"typing", "pathlib"}
        if isinstance(x, ast.Import):
            assert all(i.name in {"hashlib", "json", "uuid", "struct", "sys"} for i in x.names)


def test_a36_no_false_conformance() -> None:
    snap = snapshot(LITERAL)
    raw = dict(snap.objects)[LITERAL["ids"]["Assessment"]]
    assert validate_artifact(raw, snap, "Assessment").payload["decision"] == "HOLD"
    with pytest.raises(Refusal, match="UNQUALIFIED_METHODOLOGY"):
        validate_artifact(raw.replace(b'"HOLD"', b'"FAIL"'), snap, "Assessment")
    with pytest.raises(Refusal, match="UNQUALIFIED_METHODOLOGY"):
        validate_artifact(raw.replace(b'"HOLD"', b'"CONFORMANT"'), snap, "Assessment")


def test_q21_graph_boundaries() -> None:
    c = Corpus()
    fixed = cut(c)
    raw = c.objects[c.ids["Plan"]]
    objects = fixed.objects
    keys = [(f"{i:064x}", b"") for i in range(4096 - len(objects) - 1)]
    remaining = (16 << 20) - sum(len(raw) for _, raw in objects)
    exact = replace(fixed, objects=(*objects, *keys, ("f" * 64, bytes(remaining))))
    assert validate_plan(raw, exact).delta == Fraction(1, 840)
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        validate_plan(raw, replace(exact, objects=(*exact.objects, ("b" * 64, b""))))
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        validate_plan(
            raw, replace(exact, objects=(*exact.objects[:-1], ("f" * 64, bytes(remaining + 1))))
        )


def test_q21_declared_pages() -> None:
    c = Corpus()
    c.cases()
    for field, value in (("schema", "a" * 64), ("media", "application/json"), ("bytes", 1)):
        inv = payload(c.objects, c.ids["CaseInventory"])
        inv["page_index"][field] = value
        raw = c.objects[c.add("CaseInventory", inv)]
        with pytest.raises(Refusal, match="WRONG_DOMAIN|INPUT_MISMATCH"):
            validate_artifact(raw, cut(c), "CaseInventory")


def test_q34_early_shorter_policy() -> None:
    c = Corpus()
    support = json.loads(c.objects[c.scope["support_matrix"]["content"]])
    support["regimes"][0]["programs"].pop(0)
    change = c.put("Matrix", support)
    key = c.add("Scope", dict(c.scope, support_matrix=change))
    plan = c.add("Plan", dict(c.plan, scope=key, cells=c.cells[2:], gates=c.gates[7:], k=14))
    with pytest.raises(Refusal, match="SCOPE_CHANGED"):
        validate_plan(c.objects[plan], cut(c))
    c.policy["attempts"][0].update(scope=key, matrix=change["content"])
    with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
        validate_plan(c.objects[plan], cut(c))


def test_q30_tampered_shard_calls_no_opening_reader() -> None:
    from devharness.bio.qualification.contracts import validate_judgment

    c = Corpus()
    c.cases()
    c.seal()
    view = restrict_seal(c.objects[c.ids["ObservationSeal"]], cut(c))
    view = replace(
        view, objects=tuple((k, b"{}" if k == c.ids["Shard"] else v) for k, v in view.objects)
    )

    def forbidden() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        raise AssertionError("unexpected opening")

    with pytest.raises(Refusal):
        validate_judgment(c.objects[c.ids["ObservationSeal"]], view, forbidden)
