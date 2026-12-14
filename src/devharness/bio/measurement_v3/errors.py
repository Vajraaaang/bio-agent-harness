"""Translate documented decoder failures only. An incomplete read is inconclusive."""

import asyncio
import binascii
import sys
from collections.abc import Iterator
from concurrent.futures import CancelledError
from typing import Literal
from zipfile import BadZipFile

import pyarrow as pa

from devharness.custody.v3.codec import Refusal

type Failure = Literal["interrupted", "cancelled", "timeout", "io_error", "failed"]


def causes(error: BaseException, ambient: BaseException | None) -> Iterator[BaseException]:
    """Follow explicit causes and group members, and only this operation's implicit context."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        # A retry inside an except block inherits the caller's active exception.
        if current.__context__ is not None and current.__context__ is not ambient:
            pending.append(current.__context__)


def operational(error: BaseException, ambient: BaseException | None) -> Failure | None:
    fallback: Failure | None = None
    for cause in causes(error, ambient):
        if isinstance(cause, (asyncio.CancelledError, CancelledError, pa.ArrowCancelled)):
            return "cancelled"
        if isinstance(cause, (KeyboardInterrupt, InterruptedError)):
            return "interrupted"
        if isinstance(cause, TimeoutError):
            return "timeout"
        if isinstance(cause, OSError):
            fallback = "io_error"
        elif isinstance(cause, (RuntimeError, MemoryError, SystemExit)) and fallback is None:
            fallback = "failed"
    return fallback


def decoding[T](fmt: str, source: Iterator[T]) -> Iterator[T]:
    """Limit format translation to the decoder, never the store or admission policy."""
    ambient = sys.exception()
    try:
        yield from source
        return
    except (BadZipFile, pa.ArrowInvalid, binascii.Error, UnicodeError) as exc:
        if operational(exc, ambient):
            raise
        raise Refusal("INPUT_MISMATCH") from exc
    except OSError as exc:
        # h5py uses plain OSError for malformed files as well as failed system calls.
        # Preserve every ambiguous failure, including wrappers, for operational recovery.
        if (
            fmt != "h5ad"
            or type(exc) is not OSError
            or exc.errno is not None
            or exc.__cause__ is not None
            or (exc.__context__ is not None and exc.__context__ is not ambient)
            or not any(
                marker in str(exc)
                for marker in (
                    "(file signature not found)",
                    "(truncated file:",
                    "(bad superblock",
                    "(bad object header",
                    "(bad byte number in an address)",
                    "(incorrect metadata checksum",
                    "(filter returned failure during read)",
                    "(data error detected by Fletcher32 checksum)",
                )
            )
        ):
            raise
    # Outside the handler so the confirmed format diagnostic is not an I/O cause.
    raise Refusal("INPUT_MISMATCH")
