"""Witness and independent recovery floor. No local fallback or default implementation."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Protocol

from ..codec import Codec, Fields, Record, Refusal, canonical, parse, require
from ..ledger import Prefix
from .trust import Trust

NAMESPACE = "authority"


class DomainPort(Protocol):
    def domain_read(self, namespace: str) -> tuple[int, bytes | None]: ...
    def domain_compare_exchange(
        self, actor: str, namespace: str, expected_revision: int, payload: bytes
    ) -> int: ...
    def prefix(self) -> Prefix: ...


@dataclass(frozen=True, slots=True)
class Floor:
    revision: int
    digest: str
    prefix: Prefix


class Witness(Protocol):
    """Authenticated operations on one independently enrolled domain.

    Missing lookup means authoritative absence. Outage must raise, never return absence.
    A floor is retained separately from the signed append chain, including local tails.
    """

    def retained(self, domain: str) -> Floor | None: ...
    def retain(self, domain: str, previous: Floor | None, current: Floor) -> None: ...
    def head(self, domain: str) -> tuple[int, str]: ...
    def lookup(self, domain: str, intent_id: str) -> bytes | None: ...
    def append(self, domain: str, request: bytes) -> bytes: ...


def receipt(trust: Trust, append: Record, raw: bytes, now: str) -> Record:
    signed = trust.verify(raw, "WitnessReceipt", "witness", now)
    require(signed.payload["append_digest"] == append.digest, "PREFIX_DIVERGENCE")
    return signed


@dataclass(frozen=True, slots=True)
class Journal:
    port: DomainPort
    codec: Codec
    witness: Witness
    actor: str
    verify_prefix: Callable[[Prefix], Prefix]

    @property
    def domain(self) -> str:
        return self.codec.context.privacy_domain_id

    def load(self) -> tuple[Floor, Fields]:
        floor = self.witness.retained(self.domain)
        revision, raw = self.port.domain_read(NAMESPACE)
        if floor is None or raw is None:
            raise Refusal("UNKNOWN_HISTORY")
        require(
            floor.revision == revision and floor.digest == sha256(raw).hexdigest(),
            "UNKNOWN_HISTORY",
        )
        live = self.port.prefix()
        if live != floor.prefix:
            require(
                self.verify_prefix(floor.prefix) == live
                and (live.exposure, live.witness) == (floor.prefix.exposure, floor.prefix.witness),
                "UNKNOWN_HISTORY",
            )
        state = parse(raw)
        require(
            state["schema"] == "authority.fixture/1"
            and state["domain"] == self.domain
            and state["clinical_release_allowed"] is False
            and state["actor"] == self.actor
            and state["context"] == asdict(self.codec.context),
            "WRONG_DOMAIN",
        )
        return floor, state

    def save(self, old: Floor | None, state: Fields) -> Floor:
        raw = canonical(state)
        require(len(raw) <= 384 * 1024, "INVALID_SCHEMA")
        expected = old.revision if old else 0
        n = self.port.domain_compare_exchange(self.actor, NAMESPACE, expected, raw)
        require(n == expected + 1, "STALE_REVISION")
        current = Floor(n, sha256(raw).hexdigest(), self.port.prefix())
        self.witness.retain(self.domain, old, current)
        require(self.witness.retained(self.domain) == current, "UNKNOWN_HISTORY")
        return current
