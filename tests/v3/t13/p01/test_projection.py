"""No full plan, original corpus, evaluation code or constructor is loaded here."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.qualification.contracts import Snapshot, validate_judgment, validate_seal
from devharness.custody.v3.codec import Refusal, canonical

from ...custody.test_codec import CONTEXT, PIN


def test_standalone_pre_open_packet() -> None:
    packet = json.loads(Path(__file__).with_name("v2").joinpath("pre_open.json").read_bytes())
    entries = {
        k: bytes.fromhex(v[4:]) if v.startswith("hex:") else v.encode()
        for k, v in packet["objects"].items()
    }
    snap = Snapshot(
        CONTEXT,
        PIN,
        canonical(packet["policy"]),
        tuple(entries.items()),
        view=canonical(packet["view"]),
        floors=(canonical(packet["floor"]),),
    )
    seal = entries[packet["seal"]]
    assert validate_seal(seal, snap).digest == packet["seal"]
    view = packet["view"]
    assert view["plan"] not in entries and view["projected"]["scope"] not in entries
    forbidden = (
        b'"seed":',
        b'"draws":',
        b'"potential":',
        b'"effects":',
        b'"changes":',
        b'"sentinel":',
        b'"sentinel_rule":',
        b'"nulls":',
        b'"alternative":',
        b'"truth_rule":',
    )
    assert not any(k in blob for blob in [canonical(view), *entries.values()] for k in forbidden)

    def opening() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        raise AssertionError("no access before verification")

    from hashlib import sha256

    # A rehashed local floor still cannot replace the independent policy mandate.
    altered = canonical(dict(view, scope=dict(view["scope"], generator_version="2")))
    floor = canonical(dict(packet["floor"], freeze=sha256(altered).hexdigest()))
    for invalid in (
        replace(snap, view=altered, floors=(floor,)),
        replace(snap, view=None),
        replace(snap, view=canonical(dict(view, plan="a" * 64))),
        replace(snap, objects=(*snap.objects, ("b" * 64, b'{"seed":"leak"}'))),
        replace(snap, journal=((1, CONTEXT.workspace_id, b"undeclared"),)),
    ):
        with pytest.raises(Refusal):
            validate_judgment(seal, invalid, opening)
