"""Bounded scientific records using the host's pinned T00 codec."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from struct import pack

from devharness.custody.v3.codec import Codec, Record, Refusal, canonical, require
from devharness.custody.v3.graph import MAX_METADATA, MAX_RECORDS


class DesignRefusal(Refusal):
    """Internal evidence only. The host retains this alongside the rejected input."""

    def __init__(
        self,
        code: str,
        condition: str,
        evidence: str,
        *,
        excluded: tuple[str, ...] = (),
        spend: str | None = None,
        narrower: str | None = None,
    ):
        super().__init__(code)
        self.condition = condition
        self.evidence = evidence
        self.excluded = excluded
        self.spend = spend
        self.narrower = narrower


@dataclass
class AuditTrail:
    evidence: str
    excluded: tuple[str, ...] = ()
    spend: str | None = None

    @contextmanager
    def checking(self, condition: str, narrower: str | None = None) -> Iterator[None]:
        try:
            yield
        except DesignRefusal as exc:
            if self.spend is None:
                raise
            raise DesignRefusal(
                str(exc),
                exc.condition,
                self.evidence,
                excluded=self.excluded,
                spend=self.spend,
                narrower=exc.narrower,
            ) from exc
        except Refusal as exc:
            raise DesignRefusal(
                str(exc),
                condition,
                self.evidence,
                excluded=self.excluded,
                spend=self.spend,
                narrower=narrower,
            ) from exc


def distinct(values: Sequence[str], code: str = "KEY_MISMATCH") -> None:
    require(
        values and all(v and v.strip() == v for v in values) and len(set(values)) == len(values),
        code,
    )


@dataclass(frozen=True, slots=True)
class Evidence:
    records: tuple[Record, ...]
    objects: tuple[bytes, ...]


class Builder:
    """Accumulate typed records and their exact preimages, never external approvals."""

    def __init__(self, codec: Codec):
        require(codec.context.workspace_mode == "public_only", "PRIVATE_DENIED")
        self.codec = codec
        self.records: dict[str, Record] = {}
        self.objects: dict[str, bytes] = {}
        self.size = 0

    def freeze(self) -> Evidence:
        return Evidence(tuple(self.records.values()), tuple(self.objects.values()))

    def add(self, name: str, /, **fields: object) -> str:
        record = self.codec.make(name, fields)
        if record.digest not in self.records:
            self.size += len(record.raw)
            require(len(self.records) < MAX_RECORDS and self.size <= MAX_METADATA, "RESOURCE_LIMIT")
            self.records[record.digest] = record
        return record.digest

    def axis(self, keys: Sequence[str]) -> str:
        distinct(keys)
        return self.add("Axis", keys=list(keys))

    def raw(self, value: bytes) -> str:
        digest = sha256(value).hexdigest()
        if digest not in self.objects:
            self.size += len(value)
            require(self.size <= MAX_METADATA, "RESOURCE_LIMIT")
            self.objects[digest] = value
        return digest

    def artifact(
        self, title: str, value: bytes, kind: str = "json", columns: Sequence[tuple[str, str]] = ()
    ) -> str:
        schema = self.add(
            "FormatSchema",
            name=title,
            version="1",
            kind=kind,
            definition=self.raw(
                canonical(["t07/1", title, kind, [list(column) for column in columns]])
            ),
            columns=[dict(name=k, encoding=t, nullable=False) for k, t in columns],
        )
        return self.add(
            "ObjectReference",
            content_sha256=self.raw(value),
            byte_length=len(value),
            format_schema=schema,
            tree_manifest=None,
            media_type="application/json" if kind == "json" else "application/octet-stream",
        )

    def values(self, columns: Sequence[str], rows: Sequence[Sequence[float]]) -> str:
        body = pack("<Q", len(rows)) + b"".join(pack(f"<{len(columns)}d", *row) for row in rows)
        return self.artifact("design-values", body, "table", [(k, "binary64_le") for k in columns])

    def definition(self, title: str, value: object) -> str:
        return self.add("Definition", title=title, body=self.artifact(title, canonical(value)))

    def parameters(
        self, items: dict[str, object], *, options: str | None = None, adjustment: str | None = None
    ) -> str:
        params = [
            self.add("ParameterValue", name=k, value=self.artifact(k, canonical(v)))
            for k, v in sorted(items.items())
        ]
        return self.add(
            "ParameterManifest", parameters=params, options=options, adjustment_family=adjustment
        )
