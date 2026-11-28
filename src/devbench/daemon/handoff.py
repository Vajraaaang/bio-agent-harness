"""Ephemeral, origin-bound navigation codes. A code grants no Studio authority."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time

_ORIGIN = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})\Z")
_CODE = re.compile(r"[A-Za-z0-9_-]{43}\Z")


def loopback_origin(origin: object) -> bool:
    match = _ORIGIN.fullmatch(origin) if isinstance(origin, str) else None
    return bool(match and int(match[1]) <= 65535)


class HandoffCodes:
    """One store per listener. The lock makes simultaneous redemption single-use."""

    def __init__(self):
        self._entries: dict[bytes, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, origin: str) -> str:
        if not loopback_origin(origin):
            raise ValueError("Expected the Studio loopback origin")
        with self._lock:
            now = time.monotonic()
            self._entries = {
                key: entry for key, entry in self._entries.items() if now < entry[1]
            }
            if len(self._entries) >= 128:
                raise RuntimeError("Too many outstanding handoffs")
            code = secrets.token_urlsafe(32)
            self._entries[hashlib.sha256(code.encode()).digest()] = (origin, now + 60)
            return code

    def _remove(self, origin: str | None, code: object) -> bool:
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            return False
        candidate = hashlib.sha256(code.encode()).digest()
        with self._lock:
            # Always compare the full digest against every retained digest.
            matched = None
            for key in self._entries:
                if hmac.compare_digest(candidate, key):
                    matched = key
            if matched is None:
                return False
            bound, expires = self._entries[matched]
            if origin is not None and origin != bound:
                return False
            del self._entries[matched]
            return time.monotonic() < expires

    def consume(self, origin: str, code: object) -> bool:
        return loopback_origin(origin) and self._remove(origin, code)

    def revoke(self, code: str) -> None:
        self._remove(None, code)
