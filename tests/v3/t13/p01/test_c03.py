"""Current use cannot silently accept a withdrawn assessment."""

import json
from pathlib import Path

import pytest

from devharness.bio.qualification.contracts import decode_artifact
from devharness.custody.v3.codec import Refusal

from ...custody.test_codec import CONTEXT


def test_withdrawn_legacy_assessment() -> None:
    data = json.loads(Path(__file__).with_name("literal.json").read_bytes())
    raw = data["objects"][data["ids"]["Assessment"]].encode()
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"):
        decode_artifact(raw, CONTEXT, "Assessment")
