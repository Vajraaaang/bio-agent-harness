import sqlite3
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..custody.fixtures import ACTOR, CODEC, Double


def test_domain(tmp_path: Path) -> None:
    root = tmp_path / "domain"
    auth = Double()
    s = Store.create(root, CODEC, auth)
    ns = "authority.v1"
    assert s.domain_read(ns) == (0, None)
    assert s.domain_compare_exchange(ACTOR, ns, 0, b'{"v":1}') == 1
    with pytest.raises(Refusal, match="STALE_REVISION"):
        s.domain_compare_exchange(ACTOR, ns, 0, b"{}")
    for value in (b"NaN", b"{ }", b'{"v":1,"v":2}', b"{} " * 400000):
        with pytest.raises(Refusal):
            s.domain_compare_exchange(ACTOR, ns, 1, value)
    auth.denied = "domain"
    with pytest.raises(Refusal, match="FORBIDDEN"):
        s.domain_compare_exchange(ACTOR, ns, 1, b"{}")
    with sqlite3.connect(s.database) as db:
        db.execute("DELETE FROM domain_records")
    reopened = Store.open(root, CODEC, auth, retained=s.prefix())
    assert reopened.domain_read(ns) == (1, b'{"v":1}')


def test_last_check(tmp_path: Path) -> None:
    auth = Double()

    def hook(point: str) -> None:
        if point == "before_domain_commit":
            auth.denied = "domain"

    s = Store.create(tmp_path / "domain", CODEC, auth, hook=hook)
    with pytest.raises(Refusal, match="FORBIDDEN"):
        s.domain_compare_exchange(ACTOR, "authority", 0, b"{}")
    assert s.domain_read("authority") == (0, None)
    with sqlite3.connect(s.database) as db:
        assert db.execute("SELECT code FROM refusals").fetchone() == ("FORBIDDEN",)
