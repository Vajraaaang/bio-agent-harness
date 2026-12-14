"""Blind finite-support arithmetic. No assignment draw, protected access or estimation."""

from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from struct import pack
from typing import Literal

from devharness.bio.measurement_v3.model import Frozen
from devharness.custody.v3.codec import SAFE, canonical, require

from .evidence import AuditTrail, Builder, DesignRefusal, distinct

# At most 64K assignments, 128 KiB packed masks and 1 MiB rational masses.
MAX_PAIRS = 16


class Pair(Frozen):
    unit: str
    block: str
    first: str
    second: str


class PairedLaw(Frozen):
    pairs: tuple[Pair, ...]
    kind: Literal["paired_flip"] = "paired_flip"
    arms: tuple[Literal["control"], Literal["active"]] = ("control", "active")
    mass: Literal["uniform"] = "uniform"

    def roster(self, wire: Builder) -> str:
        return wire.add(
            "PairingMap",
            pairs=[dict(unit=p.unit, first=p.first, second=p.second) for p in self.pairs],
        )


@dataclass(frozen=True, slots=True)
class Resolution:
    pairs: int
    allocation_ppb: int
    family_size: int

    @property
    def minimum(self) -> Fraction:
        return Fraction(1, 1 << self.pairs)

    @property
    def cutoff(self) -> Fraction:
        return Fraction(4 * self.allocation_ppb, 5 * 10**9 * self.family_size)

    def assignments(self) -> Iterator[tuple[bytes, Fraction]]:
        """Ordered legal masks. The actual draw never enters this calculation."""
        require(2 <= self.pairs <= MAX_PAIRS, "UNSUPPORTED_DESIGN")
        weight = self.minimum
        for i in range(weight.denominator):
            yield i.to_bytes((self.pairs + 7) // 8, "little"), weight

    def record(self, wire: Builder) -> str:
        mass = dict(numerator=1, denominator=self.minimum.denominator)
        return wire.add(
            "Attainability",
            support_size=self.minimum.denominator,
            minimum_mass=mass,
            minimum_tail=mass,
            margin=dict(numerator=4, denominator=5),
            allocation_ppb=self.allocation_ppb,
            family_size=self.family_size,
        )


def check_roster(law: PairedLaw) -> None:
    with AuditTrail(law.digest()).checking("distinct blind pairs, units and independent blocks"):
        law = PairedLaw.read(law.encode())
        require(2 <= len(law.pairs) <= MAX_PAIRS, "UNSUPPORTED_DESIGN")
        distinct([p.unit for p in law.pairs], "UNIT_UNVERIFIED")
        distinct([p.block for p in law.pairs], "UNIT_UNVERIFIED")
        distinct([k for p in law.pairs for k in (p.first, p.second)], "PAIR_INCOMPLETE")


def screen(law: PairedLaw, allocation_ppb: int, family_size: int) -> Resolution:
    """Best possible exact upper tail under paired differences, before outcomes.

    A unique largest statistic is possible if every difference is nonzero.
    Actual ties can only increase this bound. No power or rejection decision.
    """
    root = law.digest()
    audit = AuditTrail(root)
    check_roster(law)
    with audit.checking("positive integer allocation and full family size"):
        require(
            type(allocation_ppb) is int and 0 < allocation_ppb <= 50_000_000, "ALLOCATION_DENIED"
        )
        require(type(family_size) is int and 0 < family_size <= SAFE, "FAMILY_MISMATCH")
    result = Resolution(len(law.pairs), allocation_ppb, family_size)
    if result.minimum > result.cutoff:
        raise DesignRefusal(
            "RESOLUTION_UNATTAINABLE",
            f"optimistic tail {result.minimum} exceeds first Holm cutoff {result.cutoff}",
            sha256(canonical([root, allocation_ppb, family_size])).hexdigest(),
            narrower="Revise the family while blind or abstain.",
        )
    return result


def assignment_law(
    wire: Builder, law: PairedLaw, *, blocks: str, mechanism: str, randomization: str
) -> str:
    """Build the exact T00 law to compare with an independent mechanism commitment."""
    check_roster(law)
    n = len(law.pairs)
    size = 1 << n
    support = pack("<Q", size) + b"".join(i.to_bytes((n + 7) // 8, "little") for i in range(size))
    masses = pack("<Q", size) + pack("<QQ", 1, size) * size
    return wire.add(
        "AssignmentLaw",
        kind=law.kind,
        units=wire.axis([p.unit for p in law.pairs]),
        blocks=blocks,
        support=wire.artifact(f"paired-flips-lsb-{n}", support, "binary"),
        masses=wire.artifact(
            "assignment-mass",
            masses,
            "table",
            (("numerator", "uint64_le"), ("denominator", "uint64_le")),
        ),
        mechanism=mechanism,
        randomization=randomization,
        arms=list(law.arms),
        pairing_map=law.roster(wire),
    )
