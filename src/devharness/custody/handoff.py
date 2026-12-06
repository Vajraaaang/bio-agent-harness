"""Ephemeral, single-use, origin-bound 30-second Studio handoff codes."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time

_ORIGIN_RE = re.compile(r"^http://(?:127\.0\.0\.1|localhost|\[::1\]):([1-9][0-9]{0,4})$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


def loopback_origin(origin: object) -> bool:
    """Return True iff origin is a valid loopback http://(127.0.0.1|localhost|[::1]):<port>."""
    match = _ORIGIN_RE.fullmatch(origin) if isinstance(origin, str) else None
    return bool(match and int(match[1]) <= 65535)


class HandoffCodes:
    """Thread-safe single-use 30-second bootstrap code store."""

    def __init__(self, *, ttl_seconds: float = 30.0) -> None:
        self._ttl_seconds = ttl_seconds
        self._entries: dict[bytes, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, origin: str) -> str:
        """Mint a 256-bit single-use handoff code bound to origin."""
        if not loopback_origin(origin):
            raise ValueError("Expected a valid loopback origin")
        with self._lock:
            now = time.monotonic()
            self._entries = {k: v for k, v in self._entries.items() if now < v[1]}
            if len(self._entries) >= 128:
                raise RuntimeError("Too many outstanding handoffs")
            code = secrets.token_urlsafe(32)
            digest = hashlib.sha256(code.encode("ascii")).digest()
            self._entries[digest] = (origin, now + self._ttl_seconds)
            return code

    def consume(self, origin: str, code: object) -> bool:
        """Consume a valid, unexpired, origin-bound handoff code once."""
        if not loopback_origin(origin) or not isinstance(code, str) or not _CODE_RE.fullmatch(code):
            return False
        candidate = hashlib.sha256(code.encode("ascii")).digest()
        with self._lock:
            matched: bytes | None = None
            for key in self._entries:
                if hmac.compare_digest(candidate, key):
                    matched = key
            if matched is None:
                return False
            bound_origin, expires = self._entries.pop(matched)
            return bound_origin == origin and time.monotonic() < expires

    def revoke(self, code: str) -> None:
        """Revoke an outstanding handoff code."""
        if not _CODE_RE.fullmatch(code):
            return
        candidate = hashlib.sha256(code.encode("ascii")).digest()
        with self._lock:
            for key in list(self._entries):
                if hmac.compare_digest(candidate, key):
                    del self._entries[key]
                    break
