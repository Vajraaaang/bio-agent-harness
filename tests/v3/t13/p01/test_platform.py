"""T07 archive replay across LAPACK backends, confined to public paired controls."""

import json
from math import nextafter, ulp
from typing import Any

import pytest

from devharness.bio.design import design_matrix_diagnostics
from devharness.bio.estimands.design import matrix
from devharness.bio.qualification.contracts import validate_artifact, validate_capture
from devharness.bio.qualification.contracts.wire import chunks
from devharness.custody.v3.codec import Refusal

from .test_successor import Packet
from .vectors import Row, text

# Recorded Linux arm64 NumPy results for these exact matrices, in ulps above one.
LINUX = {375: 1, 397: 1, 216: 2, 116: 2, 30: 2, 47: 2}


def backend(monkeypatch: pytest.MonkeyPatch, override: float | None = None) -> set[int]:
    observed: set[int] = set()

    def replay(x: matrix.Matrix, *, condition_number_limit: float) -> dict[str, Any]:
        diagnostics = design_matrix_diagnostics(x, condition_number_limit=condition_number_limit)
        mask = sum(1 << i for i, row in enumerate(x[::2]) if row[-1] == -0.5)
        if mask in LINUX:
            observed.add(mask)
            diagnostics["standardized_condition_number"] = (
                1 + LINUX[mask] * ulp(1.0) if override is None else override
            )
        return diagnostics

    monkeypatch.setattr(matrix, "design_matrix_diagnostics", replay)
    return observed


def first(c: Packet) -> Row:
    key = c.value(c.body("ObservationSeal")["accounting"])["winners"][0]
    cap: Row = c.value(json.loads(c.raw[key])["payload"]["capture"])
    return cap


def test_original_archive_across_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Packet()
    seen = backend(monkeypatch)
    snap = c.snapshot()
    record = validate_artifact(c.raw[c.ids["Hold"]], snap, "Hold")
    assert record.digest == c.ids["Hold"] and record.payload["authority"] == "NONE"
    assert seen == set(LINUX)
    assert c.snapshot() == snap


@pytest.mark.parametrize("value", [nextafter(1, 0), 1 + 2e-10, 1.5])
def test_replay_must_match_analytic_condition(
    monkeypatch: pytest.MonkeyPatch, value: float
) -> None:
    c = Packet()
    seen = backend(monkeypatch, value)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_capture(text(first(c)), c.snapshot())
    assert seen == {375}


@pytest.mark.parametrize("cause", ["condition", "realization", "rank", "x", "c", "order"])
def test_no_other_drift(monkeypatch: pytest.MonkeyPatch, cause: str) -> None:
    c = Packet()
    cap = first(c)
    backend(monkeypatch)
    d = c.value(cap["actual"])
    if cause == "condition":
        d["condition"] = nextafter(d["condition"], 2)
    elif cause == "realization":
        d["realization"] = "0" * 64
    elif cause == "rank":
        d["rank"] -= 1
    elif cause == "x":
        d["x"][0][-1] = nextafter(-0.5, 0)
    elif cause == "c":
        d["c"][-1] = nextafter(1, 0)
    else:
        d["observations"][:2] = reversed(d["observations"][:2])
    cap["actual"] = c.put("Design", d)
    cap["facts"] = c.put("Eligibility", dict(c.value(cap["facts"]), design=cap["actual"]))
    with pytest.raises(Refusal, match="INPUT_MISMATCH|UNKNOWN_HISTORY"):
        validate_capture(text(cap), c.snapshot())
    # Rebind the matching subject, archive input and terminal. The independently
    # rebuilt realization and actual design must still agree with the original records.
    frames = list(chunks(c.raw[cap["archive"]["content"]]))
    frames[2] = text(d)
    cap["archive"] = c.put("Archive", b"".join(len(b).to_bytes(8, "little") + b for b in frames))
    end = text(dict(c.value(cap["journal"]["terminal"]), archive=cap["archive"]["content"]))
    cap["journal"]["terminal"] = c.put("Delta", end)
    c.journal = (c.journal[0], (2, c.journal[1][1], end), *c.journal[2:])
    cut = dict(json.loads(c.subjects[0]), design=cap["actual"]["content"])
    c.subjects = (text(cut), *c.subjects[1:])
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_capture(text(cap), c.snapshot())


def test_unarchived_refusal_retains_exact_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Packet()
    cap = first(c)
    start = c.value(cap["journal"]["start"])
    refusal = text(dict(start, state="refused", reason="INVALID_RESULT"))
    cap["archive"] = None
    cap["journal"]["terminal"] = c.put("Delta", refusal)
    c.journal = (c.journal[0], (2, c.journal[1][1], refusal), *c.journal[2:])
    backend(monkeypatch)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_capture(text(cap), c.snapshot())
