"""A14d/e authority assumptions, T00 record reconstruction and absence of side effects."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import unpack
from typing import BinaryIO

import pytest

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.methods.spatial import Report, Snapshot, analyze
from devharness.custody.v3.checkpoints.model import Barrier
from devharness.custody.v3.codec import Codec, Refusal

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from ..custody.test_codec import PIN
from ..t03.fixtures import make
from .fixtures import experiment


def test_current_authority_and_exact_wire(tmp_path: Path) -> None:
    live = experiment(tmp_path, layer="X", sections=2)
    before = live.host.store.prefix()
    analysis = analyze(CODEC, live, live.key)
    assert analyze(CODEC, live, live.key) == analysis
    assert live.host.store.prefix() == before
    report = analysis.report
    assert Report.read(report.encode()) == report
    assert report.design == live.key
    records = {r.digest: CODEC.decode(r.raw) for r in analysis.evidence.records}
    blobs = {sha256(b).hexdigest(): b for b in analysis.evidence.objects}
    params = records[report.parameters]
    assert params.name == "ParameterManifest" and params.payload["adjustment_family"] is None
    options = records[params.payload["options"]]
    assert options.name == "SpatialOptions"
    payload = options.payload
    assert (payload["layer"], payload["scale"], payload["normalization"]) == (
        "X",
        "log_normalized",
        "none",
    )
    mask = json.loads(blobs[records[payload["mask"]].payload["content_sha256"]])
    for f, key, polygon in zip(live.design.frames, payload["frames"], mask, strict=True):
        frame = records[key]
        assert frame.name == "Frame"
        assert polygon == {"frame": key, "regions": f.model_dump(mode="json")["regions"]}
        matrix = records[frame.payload["transform"]]
        assert matrix.name == "Matrix"
        values = records[matrix.payload["values"]]
        assert unpack("<Q6d", blobs[values.payload["content_sha256"]]) == (2, 1, 0, 0, 0, 1, 0)
    null = records[payload["reference_null"]]
    body = records[null.payload["body"]]
    assert json.loads(blobs[body.payload["content_sha256"]])["inference"] is False
    observations = records[report.observation_map].payload
    assert observations["permutation"] == list(reversed(range(8)))
    for i, key in enumerate(observations["observations"]):
        item = records[key].payload
        assert item["observation_id"] == f"L{i // 4}:{i % 4}"
        assert item["biological_unit_id"] == uid(1000)
        assert item["section_id"] == f"section{i // 4}"
        assert item["coordinate_frame_id"] == "local"
    with pytest.raises(Refusal):
        Report.read(
            report.encode().replace(
                b'"clinical_release_allowed":false', b'"clinical_release_allowed":true'
            )
        )


@pytest.mark.parametrize(
    "field", ["method", "artifact", "admission", "features", "repeat", "altered"]
)
def test_design_substitution(tmp_path: Path, field: str) -> None:
    live = experiment(tmp_path)
    original = live.key
    if field == "altered":
        live.method = make("MethodIdentity", method_version="different").raw
        code = "INVALID_PROCEDURE"
    elif field in ("features", "repeat"):
        live.change(features=("a", "a" if field == "repeat" else "alien"))
        code = "KEY_MISMATCH"
    else:
        live.change(**{field: "0" * 64})
        code = "INVALID_PROCEDURE" if field == "method" else "INPUT_MISMATCH"
    with pytest.raises(DesignRefusal, match=code) as err:
        analyze(CODEC, live, live.key)
    assert err.value.condition and err.value.evidence == live.key
    if live.key != original:
        with pytest.raises(Refusal, match="SOURCE_INELIGIBLE"):
            analyze(CODEC, live, original)
    assert live.reads == 0


@pytest.mark.parametrize("trap", ["revoke", "expire", "receipt", "proof", "cohort", "barrier"])
def test_ineligible_source(tmp_path: Path, trap: str) -> None:
    live = experiment(tmp_path)
    original = live.key
    if trap == "revoke":
        live.host.active = False
    elif trap == "expire":
        live.expire = True
    elif trap == "barrier":
        c = live.access.c
        c.execute(ACTOR, uid(5001), c.revision, Barrier(correction="1" * 64, reason="3" * 64))
    elif trap == "cohort":
        live.admission = replace(
            live.admission, cohort=replace(live.admission.cohort, units=(uid(2001),))
        )
    elif trap == "receipt":
        live.admission = replace(live.admission, receipt=b"{}")
    else:
        live.admission = replace(live.admission, proof=b"{}")
    before = live.host.store.prefix()
    with pytest.raises(DesignRefusal) as err:
        analyze(CODEC, live, original)
    assert err.value.evidence == original
    assert live.reads == int(trap == "expire")
    assert live.host.store.prefix() == before


def test_do_not_consume_swapped_bytes(tmp_path: Path) -> None:
    live = experiment(tmp_path)

    class Swapped:
        def resolve(self, key: str) -> Snapshot | None:
            return live.resolve(key)

        @contextmanager
        def open(self, snapshot: Snapshot) -> Iterator[BinaryIO]:
            with live.open(snapshot) as file:
                yield BytesIO(bytes(len(file.read())))

    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        analyze(CODEC, Swapped(), live.key)


def test_private_offline_denied_before_lookup(tmp_path: Path) -> None:
    live = experiment(tmp_path)
    codec = Codec(replace(CODEC.context, workspace_mode="private_offline"), PIN)
    with pytest.raises(DesignRefusal, match="PRIVATE_DENIED"):
        analyze(codec, live, live.key)
    assert live.reads == 0
