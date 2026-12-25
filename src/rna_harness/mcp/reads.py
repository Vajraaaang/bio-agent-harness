"""Bounded materialized views and projected CAS reads."""

import heapq
import json
import sqlite3
from abc import abstractmethod
from collections.abc import Iterator
from typing import Annotated, Any, BinaryIO

from pydantic import Field

from ..ledger import Ledger
from ..models import Digest, Model, Text, require

type Body = dict[str, Any]
type Offset = Annotated[int, Field(ge=0, le=2**63 - 1)]
type Limit = Annotated[int, Field(ge=1, le=100)]


def _page(rows: list[Body], offset: int, limit: int) -> Body:
    return {"rows": rows[:limit], "next_offset": offset + limit if len(rows) > limit else None}


class Tool(Model):
    @abstractmethod
    def execute(self, ledger: Ledger) -> Body: ...


class Summary(Tool):
    """Resume at the current head with active and recent jobs, questions and freezes."""

    def execute(self, ledger: Ledger) -> Body:
        with ledger.read() as db:
            result = dict(
                db.execute(
                    "SELECT study_id,objective,head_seq,metadata_rev FROM study_meta"
                ).fetchone()
            )
            for field in ("study_id", "objective"):
                if len(result[field]) > 512:
                    result[field] = result[field][:512]
                    result[field + "_truncated"] = True
            for name, condition in (
                ("active_runs", "status IN ('queued','running','needs_reconciliation')"),
                ("recent_runs", "completed_at_seq IS NOT NULL AND status!='needs_reconciliation'"),
            ):
                rows = db.execute(f"""SELECT run_id,method,lane,status FROM runs WHERE {condition}
                    ORDER BY coalesce(completed_at_seq,created_at_seq) DESC LIMIT 6""").fetchall()
                result[name] = [dict(row) for row in rows[:5]]
                if len(rows) > 5:
                    result[name + "_truncated"] = True
            for name, status in (("pending_escalations", "pending"), ("active_freezes", "active")):
                rows = db.execute(
                    """SELECT record_id,requested_at_rev,branch,
                    substr(json_extract(spec_json,'$.text'),1,200) AS question
                    FROM governance_records WHERE status=? ORDER BY created_at_seq DESC LIMIT 6""",
                    (status,),
                ).fetchall()
                result[name] = [dict(row) for row in rows[:5]]
                if len(rows) > 5:
                    result[name + "_truncated"] = True
            return result


class History(Tool):
    """Read newest events first. Pin through_seq to summary.head_seq for stable paging.

    For a full payload, pass only event_seq and a character offset (initially 0).
    Concatenate text pages of up to 512 characters until next_offset is null, then parse JSON.
    """

    limit: Limit = 10
    offset: Offset = 0
    through_seq: Offset | None = None
    kind: Text | None = None
    branch: Text | None = None
    event_seq: Offset | None = None

    def execute(self, ledger: Ledger) -> Body:
        with ledger.read() as db:
            if self.event_seq is not None:
                require(
                    self.model_fields_set <= {"event_seq", "offset"},
                    "EVENT_REQUIRES_SEQ_AND_OFFSET_ONLY",
                )
                row = db.execute(
                    """SELECT substr(payload_json, ? + 1, 512), length(payload_json)
                       FROM events WHERE seq = ?""",
                    (self.offset, self.event_seq),
                ).fetchone()
                require(row, "UNKNOWN_EVENT")
                text, size = row
                require(self.offset <= size, "INVALID_OFFSET")
                after = self.offset + len(text)
                return {
                    "seq": self.event_seq,
                    "text": text,
                    "next_offset": after if after < size else None,
                }
            rows = db.execute(
                """SELECT seq,kind,actor,branch,created_at_utc,
                  substr(payload_json,1,512) AS preview,length(payload_json)>512 AS truncated
                  FROM events WHERE seq<=coalesce(?,9223372036854775807)
                  AND (? IS NULL OR kind=?) AND (? IS NULL OR branch=?)
                  ORDER BY seq DESC LIMIT ? OFFSET ?""",
                (
                    self.through_seq,
                    self.kind,
                    self.kind,
                    self.branch,
                    self.branch,
                    self.limit + 1,
                    self.offset,
                ),
            )
            return _page([dict(row) for row in rows], self.offset, self.limit)


def artifact_info(db: sqlite3.Connection, digest: str) -> sqlite3.Row:
    row: sqlite3.Row = db.execute(
        """SELECT digest,kind,media_type,byte_size,metadata_json,created_at_seq
                        FROM artifacts WHERE digest=?""",
        (digest,),
    ).fetchone()
    require(row, "UNKNOWN_ARTIFACT")
    return row


class ReadArtifact(Tool):
    """Page UTF-8 bytes or Parquet rows (max 100). Sort by q for top genes.
    The first unfiltered DE page includes full-family fit counts. No need to page all rows.
    """

    digest: Digest
    offset: Offset = 0
    limit: Annotated[int, Field(ge=1, le=8192)] | None = None
    columns: Annotated[list[Text], Field(min_length=1, max_length=32)] | None = None
    features: Annotated[list[Text], Field(min_length=1, max_length=500)] | None = None
    sort_by: Text | None = None
    descending: bool = False

    def execute(self, ledger: Ledger) -> Body:
        with ledger.read() as db:
            row = artifact_info(db, self.digest)
        with ledger.objects.open(self.digest, row["byte_size"]) as source:
            if "parquet" in row["media_type"] or source.read(4) == b"PAR1":
                source.seek(0)
                return self.parquet(source)
            require(
                not (self.features or self.columns or self.sort_by or self.descending), "TEXT_ONLY"
            )
            source.seek(self.offset)
            limit = self.limit or 2048
            raw = source.read(limit + 3)
            # Keep a whole character even for a one-byte page. Return a byte cursor.
            end = min(len(raw), limit)
            while end < len(raw) and raw[end] & 0xC0 == 0x80:
                end += 1
            text = raw[:end].decode()
            after = self.offset + end
            return {"text": text, "next_offset": after if after < row["byte_size"] else None}

    def parquet(self, source: BinaryIO) -> Body:
        import pyarrow.parquet as pq  # type: ignore[import-untyped]

        limit = self.limit or 20
        require(limit <= 100, "PARQUET_LIMIT_100")
        table = pq.ParquetFile(source)
        names = table.schema_arrow.names
        columns = self.columns or names[:12]
        require(len(set(columns)) == len(columns) and set(columns) <= set(names), "UNKNOWN_COLUMN")
        feature = "gene" if "gene" in names else "feature"
        wanted = set(self.features or ())
        require(not wanted or feature in names, "NO_FEATURE_COLUMN")
        sort = self.sort_by
        require(not self.descending or sort is not None, "SORT_COLUMN_REQUIRED")
        require(sort is None or sort in names, "UNKNOWN_COLUMN")
        projected = list(
            dict.fromkeys([*columns, *([feature] if wanted else []), *([sort] if sort else [])])
        )

        def records() -> Iterator[Body]:
            for batch in table.iter_batches(batch_size=512, columns=projected, use_threads=False):
                for row in batch.to_pylist():
                    if not wanted or row[feature] in wanted:
                        yield row

        stop = self.offset + limit + 1
        if sort is None:
            from itertools import islice

            rows = list(islice(records(), self.offset, min(stop, 2**63 - 1)))
        else:
            # Stable ties follow file order. Missing estimates always sort last.
            require(self.offset <= 100_000, "SORT_WINDOW_TOO_LARGE")
            pick = heapq.nlargest if self.descending else heapq.nsmallest
            rows = pick(
                stop,
                records(),
                key=lambda r: (
                    r[sort] is not None if self.descending else r[sort] is None,
                    r[sort],
                ),
            )[self.offset :]
        page = _page([{k: r[k] for k in columns} for r in rows], self.offset, limit)
        # Status counts cannot be inferred from a sorted preview. Project only
        # the two flag columns in bounded batches, never the full DE table.
        if (
            not self.offset
            and not wanted
            and {"gene", "status", "convergence", "p", "q"} <= set(names)
        ):
            estimated = failed = 0
            for batch in table.iter_batches(
                batch_size=4096, columns=["status", "convergence"], use_threads=False
            ):
                for status, convergence in zip(
                    batch.column(0).to_pylist(), batch.column(1).to_pylist(), strict=True
                ):
                    if status == "estimated" and convergence == "converged":
                        estimated += 1
                    elif status == "failed":
                        failed += 1
            page["family"] = {
                "estimated": estimated,
                "failed": failed,
                "other": table.metadata.num_rows - estimated - failed,
            }
        return {"total_rows": table.metadata.num_rows, "columns": columns, **page}


class InspectDataset(Tool):
    """Discover registered inputs or preview an artifact by digest, without reading host paths."""

    digest: Digest | None = None
    offset: Offset = 0
    limit: Annotated[int, Field(ge=1, le=20)] = 5

    def execute(self, ledger: Ledger) -> Body:
        with ledger.read() as db:
            if self.digest is None:
                rows = db.execute(
                    """SELECT digest,kind,media_type,byte_size FROM artifacts
                    WHERE kind IN ('input','metadata','biological_unit')
                    ORDER BY created_at_seq DESC LIMIT ? OFFSET ?""",
                    (self.limit + 1, self.offset),
                )
                return _page([dict(r) for r in rows], self.offset, self.limit)
            info = dict(artifact_info(db, self.digest))
        metadata = info.pop("metadata_json")
        if len(metadata) <= 1024:
            info["metadata"] = json.loads(metadata)
        else:
            info["metadata_truncated"] = True
        with ledger.objects.open(self.digest, info["byte_size"]) as source:
            prefix = source.read(8)
            source.seek(0)
            if prefix.startswith(b"PAR1"):
                info.update(
                    ReadArtifact(digest=self.digest, offset=self.offset, limit=self.limit).parquet(
                        source
                    )
                )
            elif prefix.startswith(b"\x89HDF"):
                info["format"] = "HDF5"
            else:
                source.seek(self.offset)
                info["preview"] = source.read(1024).decode(errors="replace")
        return info
