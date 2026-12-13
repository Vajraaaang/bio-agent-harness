"""Host-only domain streams, wire revision 1. Each immutable delta shares the WAL writer."""

import re
from collections.abc import Callable
from typing import Protocol

from .codec import SAFE, Fields, canonical, parse, require
from .graph import Publication
from .ledger import DB

ELIGIBILITY = "eligibility.v1"


class PublicationPort(Protocol):
    def prepare(self, actor: str, publication: Publication) -> tuple[int, Callable[[], bool]]:
        """Capture verified inputs outside the lock. Return stream revision and live check."""
        ...


def namespace_id(namespace: str) -> str:
    require(type(namespace) is str and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", namespace))
    return namespace


def read(db: DB, namespace: str) -> tuple[int, bytes | None]:
    row = db.execute(
        """SELECT revision,payload FROM domain_records WHERE namespace=?
        ORDER BY revision DESC LIMIT 1""",
        (namespace_id(namespace),),
    ).fetchone()
    return (int(row[0]), bytes(row[1])) if row else (0, None)


def validate(payload: bytes) -> str:
    require(type(payload) is bytes and len(payload) <= 384 * 1024)
    require(canonical(parse(payload)) == payload)
    return payload.decode()


def apply(db: DB, data: Fields, actor: str, position: int) -> None:
    require(data["version"] == 1 and type(data["revision"]) is int and 0 <= data["revision"] < SAFE)
    ns = namespace_id(data["namespace"])
    raw = data["payload"].encode()
    validate(raw)
    current, _ = read(db, ns)
    require(data["revision"] == current, "STALE_REVISION")
    db.execute(
        "INSERT INTO domain_records VALUES(?,?,?,?,?)", (ns, current + 1, actor, position, raw)
    )
