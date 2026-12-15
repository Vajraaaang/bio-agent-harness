"""Independent known effects, asymmetric missing studies and deliberate grader mutations."""

import json
from pathlib import Path

import pytest

from devharness.bio.methods.cohorts.adapter import synthesize
from devharness.bio.methods.cohorts.alignment import prepare

from .fixtures import panel
from .oracle import AXIS, POINTS, verify
from .tables import batch


@pytest.mark.parametrize(
    "model,fallback",
    [
        ("fixed", "none"),
        ("random", "none"),
        ("random", "exploratory_declared"),
    ],
)
def test_all_study_subsets(tmp_path: Path, model: str, fallback: str) -> None:
    host = panel(tmp_path, (AXIS,) * 4)
    host.register(estimator=model, fallback=fallback)
    pre = prepare(host.trust, host)
    ids = [s.study for s in host.plan.studies]
    tables = batch(
        host,
        pre,
        tuple(
            tuple(point if (mask >> i) & 1 else "MISSING_MEASUREMENT" for mask in range(16))
            for i, point in enumerate(POINTS)
        ),
    )
    raw = synthesize(host.trust, host, pre.freeze.digest(), tables.encode()).encode()
    report = json.loads(raw)
    error = verify(report, ids, model, fallback)
    print(f"16 masks, 64 folds {model} {fallback} maximum absolute error {error:.12g}")
    report["meta"][3]["fit"]["k"] = 4
    with pytest.raises(AssertionError):
        verify(report, ids, model, fallback)
    swapped = json.loads(raw)
    swapped["meta"][6]["missing"].reverse()
    with pytest.raises(AssertionError):
        verify(swapped, ids, model, fallback)
