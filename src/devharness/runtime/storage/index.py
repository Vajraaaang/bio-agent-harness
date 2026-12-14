"""One bounded sorted run per projected Parquet row group, then a fixed-width seek index."""

import heapq
import shutil
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from struct import Struct
from tempfile import TemporaryFile
from typing import Annotated, Any, BinaryIO, Literal

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import Field

from devharness.custody.v3.checkpoints.model import Digest, Message
from devharness.custody.v3.codec import SAFE, canonical, require
from devharness.runtime.eligibility.service import encode
from devharness.runtime.resources.budget import MIB, digest

from .access import Access
from .admission import RETAIN

type Column = Annotated[str, Field(pattern="^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
type Row = tuple[int, ...]


class Query(Message):
    version: Literal["offline.query/1"] = "offline.query/1"
    fields: Annotated[tuple[Column, ...], Field(min_length=1, max_length=8)]
    minimum: Annotated[int, Field(ge=-SAFE, le=SAFE)] | None = None
    order: Literal["ascending", "descending"] = "ascending"
    limit: Annotated[int, Field(ge=1, le=100)] = 100

    @property
    def record(self) -> Struct:
        # Sort by the first projected integer with the input ordinal as the tie key.
        return Struct("<" + "q" * (len(self.fields) + 1))


class Part(Message):
    version: Literal["offline.part/1"] = "offline.part/1"
    key: Digest
    previous: Digest | None
    number: int
    start: int
    stop: int
    matched: int
    total: str
    content: Digest
    random_state: Literal["deterministic"] = "deterministic"


class Manifest(Message):
    version: Literal["offline.index/1"] = "offline.index/1"
    key: Digest
    previous: Digest | None
    groups: int
    scanned: int
    matched: int
    total: str
    content: Digest
    clinical_release_allowed: Literal[False] = False


@dataclass
class Metrics:
    source_bytes: int = 0
    merged_bytes: int = 0
    page_bytes: int = 0
    restored: int = 0
    processed: int = 0
    pruned: int = 0


class Reader:
    """Arrow requests only footer, metadata and selected chunks. Reject unbounded reads."""

    def __init__(self, source: BinaryIO, metrics: Metrics):
        self.source = source
        self.metrics = metrics

    @property
    def closed(self) -> bool:
        return self.source.closed

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.source.seek(offset, whence)

    def tell(self) -> int:
        return self.source.tell()

    def read(self, size: int) -> bytes:
        require(0 <= size <= 16 * MIB, "BUDGET_EXCEEDED")
        data = self.source.read(size)
        self.metrics.source_bytes += len(data)
        return data


def projected(pf: Any, group: int, q: Query, chunk: int, metrics: Metrics) -> Iterator[Row]:
    fields = list(q.fields)
    info = pf.metadata.row_group(group)
    # Predicate pushdown is safe only if statistics prove *every*
    # projected integer is present and representable, including filtered rows.
    stats = [info.column(pf.schema_arrow.get_field_index(k)).statistics for k in fields]
    if (
        q.minimum is not None
        and all(
            s is not None
            and s.has_min_max
            and s.null_count == 0
            and s.num_values == info.num_rows
            and -SAFE <= s.min <= s.max <= SAFE
            for s in stats
        )
        and stats[0].max < q.minimum
    ):
        metrics.pruned += 1
        return
    count = 0
    for batch in pf.iter_batches(
        batch_size=chunk, row_groups=[group], columns=fields, use_threads=False
    ):
        require(batch.schema.names == fields and batch.num_rows <= chunk)
        require(all(not c.null_count for c in batch.columns), "INPUT_MISMATCH")
        for row in zip(*(c.to_pylist() for c in batch.columns), strict=True):
            require(all(type(v) is int and abs(v) <= SAFE for v in row), "INVALID_SCHEMA")
            yield (count, *row)
            count += 1
    require(count == info.num_rows, "INPUT_MISMATCH")


def rows(file: BinaryIO, layout: Struct, metrics: Metrics) -> Iterator[Row]:
    while data := file.read(layout.size * 512):
        metrics.merged_bytes += len(data)
        yield from layout.iter_unpack(data)


class Index:
    def __init__(self, access: Access, query: Query):
        self.access = access
        self.query = q = Query.model_validate(query)
        require(
            access.source.counts is None and len(set(q.fields)) == len(q.fields),
            "SCOPE_UNSUPPORTED",
        )
        self.metrics = Metrics()
        self.key = sha256(
            canonical(
                [
                    "offline.index/1",
                    "projected-validation/2",
                    digest(access.source),
                    digest(access.scope),
                    digest(q),
                    pa.__version__,
                    "int64-le/input-ordinal/1",
                ]
            )
        ).hexdigest()
        self.stream = "offline.index." + self.key[:48]
        require(self.authorized(), "FORBIDDEN")

    def authorized(self) -> bool:
        a = self.access
        return a.port.authorize(a.actor, "authorized", self.key)

    def validate(self, pf: Any) -> None:
        md = pf.metadata
        require(
            md.serialized_size <= 4 * MIB
            and md.num_row_groups <= 128
            and md.num_columns <= 128
            and md.num_columns == len(set(pf.schema_arrow.names))
            and all(
                pf.schema_arrow.get_field_index(k) >= 0
                and pa.types.is_int64(pf.schema_arrow.field(k).type)
                for k in self.query.fields
            ),
            "INVALID_SCHEMA",
        )
        for i in range(md.num_row_groups):
            g = md.row_group(i)
            require(
                0 < g.num_rows <= 65536
                and 0 < g.total_byte_size <= 8 * MIB
                and all(not g.column(j).file_path for j in range(md.num_columns)),
                "BUDGET_EXCEEDED",
            )
        required = 3 * md.num_rows * self.query.record.size + 16 * MIB
        require(
            required <= min(1024 * MIB, shutil.disk_usage(self.access.store.objects.root).free),
            "BUDGET_EXCEEDED",
        )

    def part(self, pf: Any, i: int, start: int, previous: str | None, batch: int) -> Part:
        q = self.query
        selected = [
            (row[1], row[0] + start, *row[2:])
            for row in projected(pf, i, q, batch, self.metrics)
            if q.minimum is None or row[1] >= q.minimum
        ]
        selected.sort()
        layout = q.record
        data = b"".join(layout.pack(*row) for row in selected)
        key = sha256(data).hexdigest()
        self.access.store.stage(BytesIO(data), key, len(data), retain_until=RETAIN)
        result = Part(
            key=self.key,
            number=i,
            previous=previous,
            start=start,
            stop=start + pf.metadata.row_group(i).num_rows,
            matched=len(selected),
            total=str(sum(row[0] for row in selected)),
            content=key,
        )
        self.access.commit(self.stream, i, encode(result), self.authorized)
        self.metrics.processed += 1
        return result

    def restore(self, pf: Any) -> tuple[list[Part], Manifest | None]:
        parts: list[Part] = []
        final = None
        pos = 0
        head = None
        for seq, who, raw in self.access.store.domain_history(self.stream):
            require(
                who == self.access.actor and final is None and seq == len(parts) + 1,
                "UNKNOWN_HISTORY",
            )
            if seq > pf.metadata.num_row_groups:
                final = Manifest.model_validate_json(raw)
                expected = self.manifest(parts, final.content)
                require(final == expected and raw == encode(expected), "CHECKPOINT_INELIGIBLE")
                continue
            part = Part.model_validate_json(raw)
            count = pf.metadata.row_group(seq - 1).num_rows
            require(
                raw == encode(part)
                and part.previous == head
                and part.key == self.key
                and part.number == seq - 1
                and part.start == pos
                and part.stop == pos + count
                and 0 <= part.matched <= count,
                "CHECKPOINT_INELIGIBLE",
            )
            head = digest(part)
            pos = part.stop
            parts.append(part)
        self.metrics.restored = len(parts)
        return parts, final

    def manifest(self, parts: list[Part], content: str) -> Manifest:
        return Manifest(
            key=self.key,
            previous=digest(parts[-1]) if parts else None,
            groups=len(parts),
            scanned=parts[-1].stop if parts else 0,
            matched=sum(p.matched for p in parts),
            total=str(sum(int(p.total) for p in parts)),
            content=content,
        )

    def merge(self, parts: list[Part]) -> Manifest:
        layout = self.query.record
        a = self.access
        h = sha256()
        count = total = 0
        last = None
        with TemporaryFile(dir=a.store.objects.root) as dest, ExitStack() as stack:
            files = [
                stack.enter_context(a.files.open(p.content, p.matched * layout.size)) for p in parts
            ]
            for row in heapq.merge(*(rows(file, layout, self.metrics) for file in files)):
                if count % 65536 == 0:
                    a.check()
                    require(self.authorized(), "FORBIDDEN")
                require(last is None or last < row[:2], "INPUT_MISMATCH")
                last = row[:2]
                total += row[0]
                count += 1
                packed = layout.pack(*row)
                h.update(packed)
                dest.write(packed)
            final = self.manifest(parts, h.hexdigest())
            require(count == final.matched and total == int(final.total), "INPUT_MISMATCH")
            dest.seek(0)
            a.store.stage(dest, final.content, count * layout.size, retain_until=RETAIN)
        a.commit(self.stream, len(parts), encode(final), self.authorized)
        return final

    def build(self, file: BinaryIO, batch: int, progress: Callable[[int], None]) -> Manifest:
        require(type(batch) is int and 1 <= batch <= 65536, "BUDGET_EXCEEDED")
        pf = pq.ParquetFile(
            Reader(file, self.metrics),
            thrift_string_size_limit=MIB,
            thrift_container_size_limit=65536,
            pre_buffer=False,
        )
        self.validate(pf)
        parts, final = self.restore(pf)
        if final is not None:
            return final
        # Verify prior immutable runs before spending work on an interrupted suffix.
        for part in parts:
            with self.access.files.open(part.content, part.matched * self.query.record.size):
                pass
        for i in range(len(parts), pf.metadata.num_row_groups):
            self.access.check()
            require(self.authorized(), "FORBIDDEN")
            part = self.part(
                pf, i, parts[-1].stop if i else 0, digest(parts[-1]) if i else None, batch
            )
            parts.append(part)
            progress(i + 1)
        return self.merge(parts)
