"""Bounded reads and writes of receipt-backed cross-aim gene tables."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import BinaryIO

from devbench.analysis.episode_evidence_queries import _open_tier_a_parquet
from devbench.core.joint_bh import JOINT_BH_INPUT, JointBHRow
from devbench.platform.adaptive_workflow_state import ArtifactVersion

from .provenance import canonical_json

_METADATA = b"devbench.result"
_LOCAL_ADJUSTMENTS = {"q_local", "q_budget"}
OpenMember = Callable[[ArtifactVersion], AbstractContextManager[BinaryIO]]


@contextmanager
def _open_member(artifact: ArtifactVersion, opener: OpenMember):
    if artifact.representation != JOINT_BH_INPUT or artifact.permitted_uses:
        raise PermissionError("Joint BH requires a sealed member artifact")
    with _open_tier_a_parquet(artifact, opener) as checked:
        yield checked


@contextmanager
def _native_member(artifact, opener):
    import hashlib

    import pyarrow.parquet as pq

    if artifact.representation != JOINT_BH_INPUT or artifact.permitted_uses:
        raise PermissionError("A native joint member requires sealed receipt custody")
    with opener(artifact) as stream:
        if not 0 < stream.seek(0, 2) <= 256 * 1024**2:
            raise ValueError("Native member exceeds its byte limit")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != artifact.sha256:
            raise ValueError("Native joint member bytes changed")
        stream.seek(0)
        with pq.ParquetFile(
            stream,
            thrift_string_size_limit=65536,
            thrift_container_size_limit=16384,
            arrow_extensions_enabled=False,
        ) as reader:
            meta = reader.metadata
            if (
                not 0 < meta.num_rows <= 100_000
                or sum(
                    meta.row_group(i).total_byte_size
                    for i in range(meta.num_row_groups)
                )
                > 256 * 1024**2
            ):
                raise ValueError("Native joint table exceeds its decoded limit")
            names = reader.schema_arrow.names
            feature = next(
                (k for k in ("hypothesis_id", "feature_id", "gene_id") if k in names),
                None,
            )
            if not feature or "p_value" not in names or len(set(names)) != len(names):
                raise ValueError(
                    "Native table lacks an unambiguous attempted hypothesis inventory"
                )
            yield reader, feature


def read_probabilities(
    artifact: ArtifactVersion,
    opener: OpenMember,
    *,
    family_sha256: str,
    generic: bool = False,
) -> tuple[tuple[str, float | None], ...]:
    if generic:
        with _native_member(artifact, opener) as (reader, feature):
            return tuple(
                (row[feature], row["p_value"])
                for batch in reader.iter_batches(
                    columns=[feature, "p_value"], batch_size=2048, use_threads=False
                )
                for row in batch.to_pylist()
            )
    with _open_member(artifact, opener) as (reader, footer):
        if footer["family_sha256"] != family_sha256:
            raise ValueError("Joint BH member differs from the compiled family")
        rows = tuple(
            (row["gene_id"], row["p_value"])
            for batch in reader.iter_batches(
                batch_size=2048,
                columns=["gene_id", "p_value"],
                use_threads=False,
            )
            for row in batch.to_pylist()
        )
        if (
            sum(probability is not None for _, probability in rows)
            != footer["tested_count"]
        ):
            raise ValueError("Joint BH member changed the attempted test inventory")
        return rows


def encode_pooled_table(
    artifact: ArtifactVersion,
    opener: OpenMember,
    adjusted: Sequence[JointBHRow],
    *,
    publication_sha256: str,
    procedure: str | None = None,
    generic: bool = False,
) -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq

    if generic:
        with _native_member(artifact, opener) as (reader, feature):
            data = reader.read(use_threads=False)
            if data[feature].to_pylist() != [row.gene_id for row in adjusted]:
                raise ValueError("Native pooled inventory differs from the frozen rows")
            names = set(data.schema.names)
            data = data.drop_columns(
                sorted(
                    names
                    & {
                        "q_value",
                        "q",
                        "padj",
                        "adjusted_p_value",
                        "q_local",
                        "q_budget",
                    }
                )
            )
            data = data.append_column(
                "q_value", pa.array([r.q_value for r in adjusted], type=pa.float64())
            )
            metadata = {
                **(data.schema.metadata or {}),
                b"devbench.joint": canonical_json(
                    {"procedure": procedure, "publication_sha256": publication_sha256}
                ),
            }
            sink = pa.BufferOutputStream()
            pq.write_table(data.replace_schema_metadata(metadata), sink)
            return sink.getvalue().to_pybytes()
    with _open_member(artifact, opener) as (reader, footer):
        original = reader.schema_arrow
        fields = [field for field in original if field.name not in _LOCAL_ADJUSTMENTS]
        schema = pa.schema(
            fields,
            metadata={
                _METADATA: canonical_json(
                    {
                        **footer,
                        "multiplicity_method": procedure or "cross_aim_bh",
                        "multiplicity_sha256": publication_sha256,
                    }
                )
            },
        )
        if len(adjusted) != footer["row_count"]:
            raise ValueError("Joint BH projection differs from the attempted row count")
        sink = pa.BufferOutputStream()
        with pq.ParquetWriter(sink, schema, compression="snappy") as writer:
            position = 0
            for batch in reader.iter_batches(
                batch_size=2048, columns=schema.names, use_threads=False
            ):
                size = batch.num_rows
                projected = [
                    row.q_value for row in adjusted[position : position + size]
                ]
                columns = [
                    pa.array(projected, type=field.type)
                    if field.name == "q_value"
                    else batch.column(batch.schema.get_field_index(field.name))
                    for field in schema
                ]
                writer.write_batch(pa.RecordBatch.from_arrays(columns, schema=schema))
                position += size
    return sink.getvalue().to_pybytes()
