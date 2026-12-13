"""Strict comparison of small, typed evaluator records, including rational fields."""

from dataclasses import fields, is_dataclass
from fractions import Fraction
from typing import TypeGuard


def valid_identity(value: object) -> TypeGuard[str]:
    """Keep exact, printable identifiers. Permit single interior spaces in names."""
    return (
        type(value) is str
        and bool(value)
        and value.isprintable()
        and value == value.strip()
        and "  " not in value
    )


def natural(value: object, *, positive: bool = False) -> TypeGuard[int]:
    """Native safe integer for small-case IDs and summary counts, never bool."""
    return type(positive) is bool and type(value) is int and int(positive) <= value < 2**53


def native_fraction(value: object) -> TypeGuard[Fraction]:
    """Fraction may retain NumPy integers whose products wrap before reduction."""
    return (
        type(value) is Fraction
        and type(value.numerator) is int
        and type(value.denominator) is int
        and value.denominator > 0
    )


def require_tuples(*values: object) -> None:
    """Only immutable built-in tuples guarantee stable repeated traversal here."""
    if any(type(value) is not tuple for value in values):
        raise ValueError("INVALID_SCHEMA")


def identical(expected: object, observed: object) -> bool:
    """Python equality alone accepts True for one and floats for some exact ratios."""
    if type(expected) is not type(observed):
        return False
    if isinstance(expected, Fraction):
        return native_fraction(expected) and native_fraction(observed) and expected == observed
    if isinstance(expected, tuple) and isinstance(observed, tuple):
        return len(expected) == len(observed) and all(
            identical(a, b) for a, b in zip(expected, observed, strict=True)
        )
    if is_dataclass(expected) and not isinstance(expected, type):
        return all(
            identical(getattr(expected, f.name), getattr(observed, f.name))
            for f in fields(expected)
        )
    return expected == observed
