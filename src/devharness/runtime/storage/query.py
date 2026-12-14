"""One coordinator-only query port. Sign exact T00 query scope before any continuation."""

from base64 import b64decode, urlsafe_b64encode
from binascii import Error
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import BinaryIO

from devharness.custody.v3.codec import Record, Refusal, canonical, parse, require
from devharness.runtime.eligibility.service import Coordinator, encode
from devharness.runtime.workflows.template import plus

from .access import Access, Scope, Source
from .index import Index, Manifest, Query, Row


class Reattach(Refusal):
    action = "reattach"


@dataclass(frozen=True)
class Page:
    rows: tuple[Row, ...]
    cursor: str | None


def predicate(index: Index) -> str:
    """Bind the complete projection, predicate, algorithm and policy to a typed rule."""
    codec = index.access.codec
    schema = codec.make(
        "FormatSchema",
        dict(
            name="offline.query",
            version="1",
            kind="binary",
            definition=sha256(b"offline.query/1 canonical JSON").hexdigest(),
            columns=[],
        ),
    )

    def obj(data: bytes) -> str:
        return codec.make(
            "ObjectReference",
            dict(
                content_sha256=sha256(data).hexdigest(),
                byte_length=len(data),
                media_type="application/json",
                format_schema=schema.digest,
                tree_manifest=None,
            ),
        ).digest

    value = codec.make("ParameterValue", dict(name="projection", value=obj(encode(index.query))))
    params = codec.make(
        "ParameterManifest", dict(parameters=[value.digest], options=None, adjustment_family=None)
    )
    algorithm = obj(canonical(["offline.index/1", "int64-le/input-ordinal/1"]))
    impl = codec.make(
        "Implementation",
        dict(
            code=algorithm,
            handler=algorithm,
            adapter=algorithm,
            native_dependencies=[],
            reference_data=[],
        ),
    )
    reason = codec.make(
        "Definition", dict(title="Authorized fixture projection", body=obj(canonical([index.key])))
    )
    return codec.make(
        "Rule",
        dict(
            algorithm=impl.digest,
            parameters=params.digest,
            outcome_access="blind",
            justification=reason.digest,
        ),
    ).digest


class _Cursors:
    def __init__(self, index: Index, sign: Callable[[str], bytes]):
        self.index = index
        self.sign = sign
        access = index.access
        q = index.query
        self.filter = access.codec.make(
            "Filter", dict(fields=list(q.fields), predicate=predicate(index))
        )
        branch = access.branch.payload
        req = access.codec.make(
            "ArtifactQuery",
            dict(
                artifact=access.request.artifact,
                filter=self.filter.digest,
                order=q.order,
                limit=q.limit,
                cursor=None,
                branch_id=branch["id"],
            ),
        )
        self.scope = access.codec.make(
            "QueryScope",
            dict(
                verb="artifact_query",
                study_id=branch["study_id"],
                branch_id=branch["id"],
                query=req.digest,
            ),
        )
        decision, prefix = access.check()
        self.revision = decision.revision
        self.event = prefix.event

    def current(self) -> None:
        require(self.index.authorized(), "FORBIDDEN")
        decision, prefix = self.index.access.check()
        if decision.revision != self.revision or prefix.event != self.event:
            raise Reattach("CURSOR_CONFLICT")

    def body(self, tie: str, expires: str) -> Record:
        a = self.index.access
        return a.codec.make(
            "CursorBody",
            dict(
                principal_id=a.actor,
                revision=self.revision,
                filter=self.filter.digest,
                order=self.index.query.order,
                tie_key=tie,
                event_prefix=self.event,
                expires_at=expires,
                scope=self.scope.digest,
            ),
        )

    def verify(self, body: Record, signed: bytes) -> Record:
        a = self.index.access
        att = a.port.trust.verify(signed, "Attestation", "coordinator", a.port.clock())
        data = att.payload
        require(
            data["actor_id"] == a.actor
            and data["purpose"] == "cursor"
            and data["subject"] == body.digest
            and signed == att.raw,
            "INVALID_SIGNATURE",
        )
        return a.codec.make("Cursor", dict(body=body.digest, signature=att.digest))

    def issue(self, offset: int, ordinal: int) -> str:
        a = self.index.access
        body = self.body(f"{offset}/{ordinal}", plus(a.port.clock(), 300))
        signed = self.sign(body.digest)
        token = self.verify(body, signed)
        return urlsafe_b64encode(
            canonical([body.raw.decode(), signed.decode(), token.raw.decode()])
        ).decode()

    def resume(self, token: str) -> tuple[int, int]:
        try:
            require(type(token) is str and 0 < len(token) <= 8192)
            raw = b64decode(token, altchars=b"-_", validate=True)
            require(urlsafe_b64encode(raw).decode() == token)
            parts = parse(raw)
            require(
                type(parts) is list
                and len(parts) == 3
                and canonical(parts) == raw
                and all(type(s) is str for s in parts)
            )
            body, att, cursor = (s.encode() for s in parts)
            a = self.index.access
            signed = a.codec.decode(body)
            require(signed.name == "CursorBody")
            tie = signed.payload["tie_key"]
            expires = signed.payload["expires_at"]
            require(self.body(tie, expires).raw == body and self.verify(signed, att).raw == cursor)
            offset, ordinal = map(int, tie.split("/"))
            require(tie == f"{offset}/{ordinal}" and offset > 0 and ordinal >= 0)
            if a.port.clock() >= expires:
                raise Reattach("CURSOR_EXPIRED")
            return offset, ordinal
        except Reattach:
            raise
        except (Error, ValueError, UnicodeError) as exc:
            raise Reattach("CURSOR_CONFLICT") from exc


class View:
    """A descriptor pin spans all warm reads. Page offsets are never caller supplied."""

    def __init__(
        self, index: Index, manifest: Manifest, file: BinaryIO, sign: Callable[[str], bytes]
    ):
        self.manifest = manifest
        self.metrics = index.metrics
        self.query = index.query
        self._file = file
        self._cursors = _Cursors(index, sign)

    def _read(self, start: int, size: int) -> tuple[Row, ...]:
        require(0 <= size <= 100 and 0 <= start <= self.manifest.matched - size)
        layout = self.query.record
        if self.query.order == "descending":
            start = self.manifest.matched - start - size
        self._file.seek(start * layout.size)
        data = self._file.read(size * layout.size)
        self.metrics.page_bytes += len(data)
        require(len(data) == size * layout.size, "INPUT_MISMATCH")
        rows = tuple(layout.iter_unpack(data))
        return rows if self.query.order == "ascending" else rows[::-1]

    def page(self, cursor: str | None = None) -> Page:
        require(not self._file.closed, "STALE_REVISION")
        self._cursors.current()
        matched = self.manifest.matched
        offset = 0
        if cursor is not None:
            offset, ordinal = self._cursors.resume(cursor)
            if offset >= matched or self._read(offset - 1, 1)[0][1] != ordinal:
                raise Reattach("CURSOR_CONFLICT")
        rows = self._read(offset, min(self.query.limit, matched - offset))
        end = offset + len(rows)
        token = self._cursors.issue(end, rows[-1][1]) if end < matched else None
        page = Page(tuple((row[0], *row[2:]) for row in rows), token)
        self._cursors.current()
        if cursor is not None:
            self._cursors.resume(cursor)
        if token is not None:
            self._cursors.resume(token)
        return page

    def export(self) -> Iterator[Page]:
        """Each yield transfers one freshly checked page. Never suspend within a page."""
        token = None
        while True:
            result = self.page(token)
            yield result
            token = result.cursor
            if not token:
                return


class Queries:
    def __init__(self, coordinator: Coordinator, sign: Callable[[str], bytes]):
        self.coordinator = coordinator
        self.sign = sign

    @contextmanager
    def open(
        self,
        scope: Scope,
        source: Source,
        query: Query,
        *,
        batch: int = 8192,
        progress: Callable[[int], None] = lambda _: None,
    ) -> Iterator[View]:
        access = Access(self.coordinator, scope, source)
        index = Index(access, query)
        with access.store.objects.pin(), access.files.open(source.content, source.size) as file:
            manifest = index.build(file, batch, progress)
            size = manifest.matched * query.record.size
            with access.files.open(manifest.content, size) as output:
                yield View(index, manifest, output, self.sign)
