"""Challenge the public composition ports and the shared T10 fixture data plane."""

from dataclasses import replace
from hashlib import sha256
from math import asin, sqrt
from pathlib import Path
from struct import pack

import pytest

from devharness.bio.estimands.design.inputs import Snapshot
from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.measurement_v3.model import Plan
from devharness.bio.methods.composition import compile_composition, fit_composition
from devharness.bio.methods.composition.model import Gap, Reference
from devharness.custody.v3.checkpoints.model import Barrier
from devharness.custody.v3.codec import canonical, parse
from devharness.runtime.storage import Cache, Counts, Source
from devharness.runtime.storage.access import Access

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from ..t02.test_paths import key
from ..t03.fixtures import make
from ..t10.test_storage import current, semantics
from .fixtures import COUNTS, TOTALS, experiment, refuse


def test_table_bytes_and_t00_contracts(tmp_path: Path) -> None:
    host = experiment(tmp_path, paired=True)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    d = frozen.inputs
    records = {r.digest: CODEC.decode(r.raw).payload for r in frozen.evidence.records}
    params = records[d.parameters]
    assert params["adjustment_family"] == d.family
    assert records[params["options"]] == dict(
        populations=["alpha", "beta", "delta", "gamma"],
        denominator="cells",
        unit_field="mouse_tag",
        paired=True,
    )
    assert records[records[d.aim]["estimand"]]["target_parameter"] == "mean within-donor difference"
    assert records[d.realization]["offsets"] is None
    assert records[d.aim]["requirements"] == list(host.reference.protocol.requirements)
    assert (
        records[records[d.realization]["model_matrix"]]["rows"]
        == records[d.realization]["ordered_observations"]
    )
    membership = next(
        r.payload
        for r in frozen.evidence.records
        if r.name == "Membership" and len(r.payload["rows"]) == 44
    )
    cells = {r["observation"]: r["population"] for r in membership["rows"]}
    assert cells["s0:0"] == "beta" and cells["s0:3"] == "gamma"
    assert cells["s4:0"] == "alpha"
    expected = pack("<Q", 8)
    for i in (0, 4, 1, 5, 2, 6, 3, 7):
        a, b, c = COUNTS[i]
        expected += pack("<BQBQBBQQ", 1, a, 1, b, 0, 1, c, TOTALS[i])
    assert expected in frozen.evidence.objects
    assert sha256(expected).hexdigest() == d.response
    assert d.source_rows == tuple(range(8)) and d.source_columns == tuple(range(4))


def test_mixed_pair_orientation(tmp_path: Path) -> None:
    host = experiment(tmp_path, paired=True, reverse_pairs=True)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    out = fit_composition(CODEC, host, raw, frozen.digest, frozen.inputs.encode())
    result = next(r for r in out.evidence.records if r.digest == out.report.results[0])
    angles = [asin(sqrt(count[0] / n)) for count, n in zip(COUNTS, TOTALS, strict=True)]
    expected = sum(angles[i] for i in (4, 1, 6, 3)) - sum(angles[i] for i in (0, 5, 2, 7))
    assert result.payload["effect"] == pytest.approx(expected / 4, rel=0, abs=1e-12)


def test_technical_libraries_within_one_sum(tmp_path: Path) -> None:
    host = experiment(tmp_path, split_library=True)
    refuse(host, host.submit(), "UNIT_UNVERIFIED")


def test_closed_input_and_unavailable_evidence(tmp_path: Path) -> None:
    host = experiment(tmp_path)
    raw = host.submit()
    for invalid in (
        raw + b" ",
        raw.replace(b'"rows":', b'"rows":[],"rows":'),
        raw.replace(b"901", b"9007199254740992"),
        canonical(parse(raw) | {"clinical_release_allowed": True}),
        canonical(parse(raw) | {"mode": "confirmatory"}),
    ):
        refuse(host, invalid, "INVALID_SCHEMA")
    original = host.reference
    for changes, code in (
        (dict(unit="run_id"), "DESIGN_MISMATCH"),
        (dict(paired=True), "DESIGN_MISMATCH"),
        (dict(denominator=""), "DESIGN_MISMATCH"),
        (dict(sampling_evidence=""), "INVALID_SCHEMA"),
        (dict(gaps=()), "COUNT_ANCESTRY"),
        (dict(gaps=original.protocol.gaps * 2), "KEY_MISMATCH"),
        (
            dict(gaps=(Gap(observation="alien", population="beta", reason="MISSING_MEASUREMENT"),)),
            "KEY_MISMATCH",
        ),
    ):
        host.reference = original
        host.change(**changes)
        refuse(host, host.submit(), code)
    wrong = make(
        "MethodIdentity",
        method_id="other_method",
        method_version="1",
        environment_digest=host.live.snapshot.controls.profile.environment,
        supported_assays=["rna"],
    )
    host.reference = replace(original, method=wrong.raw)
    refuse(host, host.submit(), "INVALID_PROCEDURE")
    host.reference = replace(original, table="1" * 64)
    refuse(host, host.submit(), "INPUT_MISMATCH")


def test_t10_same_admission_and_correction(tmp_path: Path) -> None:
    trial = experiment(tmp_path, paired=True)
    h = trial.live.host
    admission = trial.live.snapshot.admission
    plan = Plan.read(admission.manifest)
    matrix = plan.nodes[-1].matrix
    source = Source(
        id=uid(11),
        content=matrix.content,
        size=matrix.size,
        counts=Counts(
            revision=admission.revision,
            manifest=plan.digest(),
            proof=sha256(admission.proof).hexdigest(),
        ),
    )
    coordinator, scope = current(h, source)

    class Checked:
        def composition(self, k: str) -> Reference | None:
            Access(coordinator, scope, source)
            return trial.composition(k)

        def resolve(self, k: str) -> Snapshot | None:
            return trial.resolve(k)

    host = Checked()
    raw = trial.submit()
    frozen = compile_composition(CODEC, host, raw)
    d = frozen.inputs
    settings = semantics().model_copy(
        update=dict(
            membership=d.realization,
            training=trial.reference.protocol.annotation.lineage,
            parameters=d.parameters,
        )
    )
    cache = Cache(coordinator, h.api)
    first = cache.reduce(scope, source, settings, uid(81))
    # One invariant count per unique cell, separately read by T10 and aligned by T06.
    assert not first.hit and first.sums == (44,)
    fit = fit_composition(CODEC, host, raw, frozen.digest, d.encode())
    assert first.sums[0] == sum(row.denominator for row in fit.report.rows)
    hit = cache.reduce(scope, source, settings, uid(82))
    assert hit.hit and hit.sums == first.sums
    coordinator.execute(
        ACTOR, uid(663), coordinator.revision, Barrier(correction=key("c"), reason=key("why"))
    )
    with pytest.raises(DesignRefusal, match="^SCOPE_FENCED$"):
        fit_composition(CODEC, host, raw, frozen.digest, d.encode())
    assert h.api.historical(1)[0] == plan


def test_private_mode_and_late_revocation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from devharness.custody.v3.codec import Codec

    from ..custody.test_codec import CONTEXT, PIN

    host = experiment(tmp_path)
    raw = host.submit()
    calls = host.live.calls
    private = Codec(replace(CONTEXT, workspace_mode="private_offline"), PIN)
    with pytest.raises(DesignRefusal, match="PRIVATE_DENIED"):
        compile_composition(private, host, raw)
    assert host.live.calls == calls
    frozen = compile_composition(CODEC, host, raw)

    def revoked(df: float, stat: float) -> float:
        host.live.host.active = False
        return 0.5

    monkeypatch.setattr("devharness.bio.methods.composition.estimate.stdtr", revoked)
    with pytest.raises(DesignRefusal, match="STALE_REVISION"):
        fit_composition(CODEC, host, raw, frozen.digest, frozen.inputs.encode())


def test_refusal_before_any_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = experiment(tmp_path)
    frozen = compile_composition(CODEC, host, host.submit())

    def forbidden() -> None:
        pytest.fail("statistical test reached after a conflicting membership")

    monkeypatch.setattr("devharness.bio.methods.composition.fit.estimate", forbidden)
    data = parse(host.submit())
    # Preserve the grand total while moving a cell to another category.
    row = data["table"]["rows"][0]
    row[6], row[8] = row[8], row[6]
    with pytest.raises(DesignRefusal, match="COUNT_ANCESTRY"):
        fit_composition(CODEC, host, canonical(data), frozen.digest, frozen.inputs.encode())
