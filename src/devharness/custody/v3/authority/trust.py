"""Original-domain, host-pinned registrations. No incoming key enrollment."""

from collections.abc import Callable
from dataclasses import dataclass

from ..codec import Codec, Record, require, timestamp


@dataclass(frozen=True, slots=True)
class Signer:
    actor: str
    role: str
    key: bytes
    start: str
    end: str


class Trust:
    def __init__(self, codec: Codec, pins: tuple[Signer, ...], active: Callable[[str], bool]):
        self.codec = codec
        self.active = active
        self.pins: dict[str, Signer] = {}
        for pin in pins:
            codec.validate("I", pin.actor)
            codec.validate("Role", pin.role)
            key = codec.decode(pin.key)
            require(key.name == "PublicKey" and timestamp(pin.start) < timestamp(pin.end))
            require(
                key.digest not in self.pins
                and all(p.actor != pin.actor and p.role != pin.role for p in self.pins.values()),
                "KEY_MISMATCH",
            )
            self.pins[key.digest] = pin

    def accepts(self, role: str, key: str, actor: str | None, now: str) -> bool:
        pin = self.pins.get(key)
        return (
            pin is not None
            and pin.role == role
            and (actor is None or pin.actor == actor)
            and pin.start <= timestamp(now) < pin.end
            and self.active(key) is True
        )

    def verify(self, raw: bytes, kind: str, role: str, now: str) -> Record:
        signed = self.codec.decode(raw)
        require(signed.name == kind, "WRONG_DOMAIN")
        fields = signed.payload
        key = fields["public_key_id"]
        require(self.accepts(role, key, fields.get("actor_id"), now), "REVOKED")
        self.codec.verify_signature(signed, self.codec.decode(self.pins[key].key))
        return signed

    def approvals(
        self,
        intent: Record,
        pair: tuple[bytes, bytes],
        revision: int,
        ancestors: list[str],
        now: str,
    ) -> None:
        body = intent.payload
        prefixes = set()
        verified = []
        nonces = set()
        for raw, role in zip(pair, ("author", "independent_reviewer"), strict=True):
            approval = self.verify(raw, "Approval", role, now)
            a = approval.payload
            require(
                a["role"] == role
                and a["plan"] == body["plan"]
                and a["dependency_versions"] == body["dependency_versions"]
                and a["authorized_intent_id"] == body["id"]
                and a["witnessed_prefix"] in ancestors
                and a["expires_at"] > now
                and a["scoped_revision"] == revision,
                "AUTHORIZATION_REQUIRED",
            )
            prefixes.add(a["witnessed_prefix"])
            nonces.add(a["nonce"])
            verified.append(approval.digest)
        require(
            len(prefixes) == 1 and len(nonces) == 2 and sorted(verified) == body["approvals"],
            "AUTHORIZATION_REQUIRED",
        )
