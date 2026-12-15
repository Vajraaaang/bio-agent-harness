"""Retain complete public synthetic controls for external review in a new directory."""

import json
import sys
from math import isclose
from pathlib import Path
from statistics import NormalDist

from devharness.bio.methods.cohorts.adapter import synthesize
from devharness.bio.methods.cohorts.alignment import prepare
from devharness.custody.v3.codec import Refusal

from .fixtures import Panel, panel
from .oracle import AXIS, POINTS, verify
from .tables import batch


def retain(host: Panel, path: Path) -> None:
    assert host.signed
    (path / "mapping.json").write_bytes(host.signed.body)
    (path / "attestation.json").write_bytes(host.signed.attestation)
    (path / "curator-public.json").write_bytes(host.key.public.raw)
    for i, item in enumerate(host.designs.values()):
        (path / f"request-{i}.json").write_bytes(item.request)
        (path / f"design-{i}.json").write_bytes(item.consumed)


def subsets(path: Path) -> None:
    path.mkdir()
    host = panel(path, (AXIS,) * 4)
    host.register(estimator="random", fallback="exploratory_declared")
    pre = prepare(host.trust, host)
    retain(host, path)
    (path / "freeze.json").write_bytes(pre.freeze.encode())
    tables = batch(
        host,
        pre,
        tuple(
            tuple(point if (mask >> i) & 1 else "MISSING_MEASUREMENT" for mask in range(16))
            for i, point in enumerate(POINTS)
        ),
    )
    (path / "results.json").write_bytes(tables.encode())
    report = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    (path / "report.json").write_bytes(report.encode())
    error = verify(
        json.loads(report.encode()),
        [s.study for s in host.plan.studies],
        "random",
        "exploratory_declared",
    )
    print("A14g", tables.digest(), report.digest(), "16 masks, maximum absolute error", error)


def five(path: Path) -> None:
    path.mkdir()
    host = panel(path, (tuple("abcde"),) * 2, direction="positive")
    pre = prepare(host.trust, host)
    retain(host, path)
    (path / "freeze.json").write_bytes(pre.freeze.encode())
    effects = tuple((NormalDist().inv_cdf(1 - p), 1.0) for p in (0.04, 0.04, 0.4, 0.4, 0.4))
    tables = batch(host, pre, (((3.0, 1.0),) * 5, effects))
    (path / "results.json").write_bytes(tables.encode())
    report = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    (path / "report.json").write_bytes(report.encode())
    assert report.correspondence.matching == 5 and len(report.external) == 5
    for i, row in enumerate(report.external):
        assert not row.replication_allowed and row.holm is not None
        assert isclose(row.holm, 0.2 if i < 2 else 1.0, abs_tol=1e-10)
    print("A10", tables.digest(), report.digest(), "five matching directions, replication withheld")


def reversed_contrast(path: Path) -> None:
    path.mkdir()
    host = panel(path, change="reverse")
    retain(host, path)
    try:
        prepare(host.trust, host)
    except Refusal as exc:
        assert str(exc) == "DESIGN_MISMATCH" and host.results_read == 0
        (path / "refusal.txt").write_text(str(exc) + "\n")
        print("A14f", host.plan.digest(), str(exc), "no results read")
    else:
        raise AssertionError("reversed study accepted")


if __name__ == "__main__":
    destination = Path(sys.argv[1])
    assert destination.is_absolute()
    destination.mkdir()
    five(destination / "A10")
    reversed_contrast(destination / "A14f")
    subsets(destination / "A14g")
