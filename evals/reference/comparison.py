"""Strict comparison of small, typed evaluator records, including rational fields."""

from dataclasses import fields, is_dataclass


def require_tuples(*values: object) -> None:
    """Only immutable built-in tuples guarantee stable repeated traversal here."""
    if any(type(value) is not tuple for value in values):
        raise ValueError("INVALID_SCHEMA")


def identical(expected: object, observed: object) -> bool:
    """Python equality alone accepts True for one and floats for some exact ratios."""
    if type(expected) is not type(observed):
        return False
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
