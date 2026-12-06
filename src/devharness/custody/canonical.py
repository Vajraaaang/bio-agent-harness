"""Canonical strict finite JSON, SHA-256 digests, and frozen contract models."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

MAX_JSON_BYTES = 16_000_000
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
NonemptyText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r".*\S.*")]


class FrozenContract(BaseModel):
    """Immutable, strictly validated contract model rejecting unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(UTC)


def utc_now_iso() -> str:
    """Return a canonical UTC ISO-8601 timestamp with microsecond precision."""
    return utc_now().isoformat(timespec="microseconds").replace("+00:00", "Z")


def check_finite_json_value(item: Any) -> None:
    """Reject non-finite floats, non-string keys, and unsupported Python objects."""
    if type(item) is float:
        if not math.isfinite(item):
            raise ValueError("Nonfinite JSON numbers are not permitted")
        return
    if item is None or type(item) in (str, int, bool):
        return
    if type(item) is list:
        for child in item:
            check_finite_json_value(child)
        return
    if type(item) is dict:
        for key, child in item.items():
            if type(key) is not str:
                raise TypeError("JSON object keys must be strings")
            check_finite_json_value(child)
        return
    raise TypeError(f"Unsupported JSON value: {type(item).__name__}")


def canonical_json_bytes(value: Any, *, max_bytes: int = MAX_JSON_BYTES) -> bytes:
    """Encode strict finite JSON deterministically as sorted compact UTF-8 bytes."""
    try:
        check_finite_json_value(value)
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except RecursionError as error:
        raise ValueError("Cyclic or excessively nested JSON") from error
    if len(encoded) > max_bytes:
        raise ValueError(f"JSON evidence exceeds the {max_bytes / 1_000_000:g} MB bound")
    return encoded


def canonical_json_str(value: Any, *, max_bytes: int = MAX_JSON_BYTES) -> str:
    """Return canonical_json_bytes decoded as UTF-8."""
    return canonical_json_bytes(value, max_bytes=max_bytes).decode("utf-8")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON object key: {key}")
        out[key] = val
    return out


def _reject_nonfinite_constant(token: str) -> Any:
    raise ValueError(f"Nonfinite JSON constant not allowed: {token}")


def parse_strict_json(raw: bytes | str) -> Any:
    """Parse JSON strictly, rejecting NaN/Infinity and duplicate object keys."""
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw
    parsed = json.loads(
        text,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_nonfinite_constant,
    )
    check_finite_json_value(parsed)
    return parsed


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_json(value: Any, *, max_bytes: int = MAX_JSON_BYTES) -> str:
    """Return lowercase hex SHA-256 of canonical JSON bytes."""
    return sha256_bytes(canonical_json_bytes(value, max_bytes=max_bytes))


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Stream a regular file and return its lowercase hex SHA-256 digest."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()
