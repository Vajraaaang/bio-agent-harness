"""Write a reproducible, local evidence bundle for the frozen synthetic challenges."""

import json
import sys
from dataclasses import replace
from hashlib import sha256
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory

from devharness.bio.methods.representations.adapter import Report, compare, freeze
from devharness.bio.methods.representations.split import split
from devharness.custody.v3.codec import canonical

from ..custody.fixtures import CODEC
from .fixtures import Fixture, study
from .test_influence import leaked


def record(out: Path, fixture: Fixture, *, thinning: bool = False) -> Report:
    out.mkdir()
    (out / "study.json").write_bytes(fixture.current())
    for i, live in enumerate(fixture.sources):
        snapshot = live.snapshot
        a = snapshot.admission
        for name, raw in (
            ("receipt", a.receipt),
            ("manifest", a.manifest),
            ("proof", a.proof),
            ("method", snapshot.method),
            ("controls", snapshot.controls.encode()),
            ("cohort", canonical(a.cohort.wire())),
        ):
            (out / f"{i}-{name}.json").write_bytes(raw)
    for key, raw in fixture.objects.items():
        assert sha256(raw).hexdigest() == key
        (out / (key + ".u64")).write_bytes(raw)
    pinned = freeze(CODEC, fixture)
    (out / "retained.txt").write_text(pinned.digest + "\n")
    result = compare(CODEC, fixture, pinned.digest)
    report = result.report
    assert report == Report.read(report.encode())
    (out / "result.json").write_bytes(report.encode())
    with (out / "records.jsonl").open("wb") as handle:
        for r in result.evidence.records:
            assert CODEC.decode(r.raw) == r
            handle.write(r.raw + b"\n")
    with (out / "objects.jsonl").open("wb") as handle:
        for raw in result.evidence.objects:
            handle.write(raw + b"\n")
    if thinning:
        with (out / "split.jsonl").open("wb") as handle:
            for page in split(CODEC, fixture, pinned.digest, page_size=5):
                assert not page.split_exemption and not page.independent
                handle.write(page.encode() + b"\n")
    print(
        json.dumps(
            dict(
                case=out.name,
                request=fixture.pins.digest(),
                frozen=pinned.digest,
                report=report.digest(),
                output_bytes=len(report.encode()),
                winner=report.winner,
                reason=report.reason,
                scores=[r.error for r in report.candidates],
                reasons=[r.reasons for r in report.candidates],
                qualification=report.qualification,
                clinical_release_allowed=False,
            ),
            sort_keys=True,
            allow_nan=False,
        ),
        flush=True,
    )
    return report


def trial(out: Path) -> None:
    assert out.is_absolute()
    out.mkdir()
    with TemporaryDirectory(dir=out) as scratch:
        root = Path(scratch)
        base = study(root / "base")
        balanced = record(out / "balanced", base, thinning=True)
        assert balanced.winner == "batch_center"
        baseline, centered, pooled = balanced.candidates
        assert baseline.error is not None and abs(baseline.error - log(4) / log(8)) < 1e-10
        assert centered.error is not None and centered.error < 1e-10
        assert pooled.error == 0 and "conservation" in pooled.reasons
        assert record(out / "replay", base) == balanced
        assert record(out / "tie", study(root / "tie", batch=False)).reason == "tie"
        assert record(out / "copied", leaked(base), thinning=True).reason == "EXPOSURE_UNSAFE"
        for i, changes in enumerate((("", ""), ("perturb", ""), ("", "perturb"))):
            panel = study(root / str(i), changes=changes)
            joint = replace(panel, pins=panel.pins.model_copy(update=dict(fit="joint")))
            report = record(out / f"joint-{i}", joint)
            assert report.reason == "EXPOSURE_UNSAFE" and report.winner is None
            for result in report.candidates[1].panels:
                expected = -(log(8) + (log(2) if i else 0)) / 2
                assert abs(result.points[0].coordinates[0] - expected) < 1e-10
        depth = study(root / "depth", changes=("", "depth"))
        total = replace(depth, pins=depth.pins.model_copy(update=dict(normalization="library")))
        fixed = record(out / "fixed", depth)
        normalized = record(out / "depth", total)
        assert abs(fixed.candidates[1].panels[1].points[0].normalized[-1] - log(8)) < 1e-10
        observed = normalized.candidates[1].panels[1].points[0].normalized[-1]
        assert abs(observed - log(1 + 70000 / 4167)) < 1e-10


if __name__ == "__main__":
    trial(Path(sys.argv[1]))
