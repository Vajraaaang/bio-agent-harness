"""Coordinator-owned protected partitions and scientific ledger custody."""

import re
import sqlite3
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

import h5py
import numpy as np

from devbench.core.population_data import _annotation, bound_query_file
from devbench.core.protected_partitions import _SHA, _path, digest
from devbench.engine.provenance import canonical_json
from devbench.engine.scientific_authority import _lookup, _row
from devbench.engine.workflow_operations import OperationBlocked, OperationConflict

_INDEX_BYTES = 256 * 1024**2
_FITTED_ANCESTRY = {
    "training_scope",
    "fit_artifact_sha256",
    "training_observation_ids_sha256",
    "training_feature_ids_sha256",
    "training_labels_sha256",
    "configuration_sha256",
}


@contextmanager
def _verified_matrix(source, identity, staging):
    """Read HDF5 through its verified FD or Zarr through a private frozen copy."""
    from devbench.analysis.rna_scrna_input_contract import _closed_storage
    from devbench.core.hdf5_custody import validate_hdf5_tree
    from devbench.engine.mounted_matrix_vault import _copy, _hash

    if source.is_dir():
        from devbench.core.zarr_expression_store import open_zarr_group

        inventory = _hash(source)
        if inventory["sha256"] != identity:
            raise ValueError("Zarr source differs from the registered digest")
        snapshot = staging / "frozen.zarr"
        _copy(source, snapshot, inventory)
        if _hash(snapshot)["sha256"] != identity:
            raise ValueError("Zarr snapshot differs from the registered digest")
        group = open_zarr_group(snapshot)
        try:
            # Directory Merkle identity also covers separately addressable chunks.
            # Bind the payload members, excluding Zarr's shared schema metadata.
            members = sorted(
                {
                    entry["sha256"]
                    for entry in inventory["entries"]
                    if entry["kind"] == "file"
                    and not Path(entry["name"]).name.startswith(".")
                    and Path(entry["name"]).name != "zarr.json"
                }
            )
            yield group, members
        finally:
            group.store.close()
    else:
        with bound_query_file(source, identity, source.stat().st_size) as stream:
            with h5py.File(stream, "r") as handle:
                _closed_storage(handle)
                validate_hdf5_tree(handle)
                yield handle, []


def _identifiers(group, column, length):
    """Only read a named axis/annotation; never inherited embeddings or labels."""
    import anndata as ad

    if not isinstance(column, str) or "/" in column or column in {"", ".", ".."}:
        raise ValueError("Select an exact annotation column")
    element = group[column]
    if isinstance(group, h5py.Group):
        values, _ = _annotation(element, length, _INDEX_BYTES)
    else:
        # AnnData encodes low-cardinality text as a dictionary and integer codes.
        if element.attrs.get("encoding-type") == "categorical":
            arrays = [element["codes"], element["categories"]]
            if arrays[0].shape != (length,) or arrays[1].shape[0] > length:
                raise ValueError("Invalid categorical annotation shape")
        elif hasattr(element, "dtype") and element.shape == (length,):
            arrays = [element]
        else:
            raise ValueError("Expected a one-dimensional annotation")
        if (
            any(a.ndim != 1 for a in arrays)
            or sum(
                a.size * max(256 if a.dtype.hasobject else 1, a.dtype.itemsize)
                for a in arrays
            )
            > _INDEX_BYTES
        ):
            raise ValueError("Annotation exceeds metadata byte budget")
        values = ad.io.read_elem(element)
    if len(values) != length or any(
        not isinstance(v, str) or not v.strip() or len(v) > 200 or "\x00" in v
        for v in values
    ):
        raise ValueError("Partition identifiers and labels require nonmissing strings")
    return list(values)


def _check_provenance(handle, source_sha256, provenance, count_path, unit, label):
    from devbench.analysis.rna_scrna_input_contract import _provenance_records

    records = _provenance_records(provenance, source_sha256)
    if any(path not in handle for path in records):
        raise ValueError("Inherited provenance names an absent AnnData object")
    counts = records.get(count_path, {})
    if counts.get("training_scope") in {"full_cohort", "unknown"}:
        raise PermissionError(
            "adaptive_held_out_full_cohort_or_unknown_learned_state: fitted ancestry"
        )
    if (
        counts.get("representation") != "original_counts"
        or _FITTED_ANCESTRY & counts.keys()
    ):
        raise PermissionError(
            "Held-out partitions require original measurements without fitted ancestry"
        )
    for name in (unit, label):
        row = records.get("obs/" + name, {})
        if (
            row.get("label_origin")
            not in {"orthogonal_measurement", "independent_assignment"}
            or _FITTED_ANCESTRY & row.keys()
        ):
            raise PermissionError(
                "Unit and label annotations require independent unfitted provenance"
            )
    return records


def _counts(values):
    if (
        values.dtype.kind not in "iuf"
        or not np.isfinite(values).all()
        or np.any(values < 0)
        or np.any(values >= 1 << 53)
        or values.dtype.kind == "f"
        and np.any(values != np.floor(values))
    ):
        raise PermissionError(
            "Partition requires exact finite nonnegative original counts"
        )
    return values.astype(np.int64, copy=False)


def _sparse_matrix(element, shape):
    """Validate compressed axes before indexing; duplicates must never be summed."""
    layout = element.attrs.get("encoding-type")
    if layout not in {"csr_matrix", "csc_matrix"}:
        raise ValueError("Unsupported partition matrix storage")
    major, minor = shape if layout == "csr_matrix" else shape[::-1]
    data, indices, pointer = (element[k] for k in ("data", "indices", "indptr"))
    if (
        data.ndim != 1
        or data.shape != indices.shape
        or pointer.shape != (major + 1,)
        or pointer.dtype.kind not in "iu"
        or indices.dtype.kind not in "iu"
        or pointer[0] != 0
        or pointer[-1] != len(data)
    ):
        raise ValueError("Invalid sparse count components")
    # A canonical major segment has at most one value per minor coordinate.
    for left in range(0, major, 4096):
        offsets = np.asarray(
            pointer[left : min(major, left + 4096) + 1], dtype=np.int64
        )
        if (
            np.any(offsets < 0)
            or np.any(offsets > len(data))
            or np.any(np.diff(offsets) < 0)
            or np.any(np.diff(offsets) > minor)
        ):
            raise ValueError("Invalid sparse count pointers")
        if layout == "csc_matrix":
            # Reject unordered/duplicate coordinates before the disk transpose,
            # which changes storage order and would conceal this defect.
            for start, stop in zip(offsets[:-1], offsets[1:], strict=True):
                coords = indices[int(start) : int(stop)]
                if (
                    np.any(coords < 0)
                    or np.any(coords >= minor)
                    or np.any(coords[1:] <= coords[:-1])
                ):
                    raise ValueError("Noncanonical sparse count coordinates")
    return layout, data, indices, pointer


def _sparse_row(data, indices, left, right, size):
    cols = indices[left:right]
    if np.any(cols < 0) or np.any(cols >= size) or np.any(cols[1:] <= cols[:-1]):
        raise ValueError("Noncanonical sparse count coordinates")
    row = np.zeros(size, dtype=np.int64)
    row[cols] = _counts(data[left:right])
    return row


@contextmanager
def _row_reader(element, shape, staging):
    if hasattr(element, "dtype"):
        yield lambda i: _counts(np.asarray(element[i, :]))
        return
    layout, data, indices, pointer = _sparse_matrix(element, shape)
    if layout == "csr_matrix":

        def csr(i):
            left, right = map(int, pointer[i : i + 2])
            return _sparse_row(data, indices, left, right, shape[1])

        yield csr
        return

    # Row-wise reads of a backed CSC can silently materialize the entire matrix.
    # Transpose in bounded blocks, retain sparse rows in a temporary disk index,
    # then gather rows in canonical observation-ID order.
    from devbench.core.sparse_expression_blocks import iter_minor_blocks

    db = sqlite3.connect(staging / "row-index.sqlite")
    try:
        db.execute(
            "CREATE TABLE counts(row_id INTEGER PRIMARY KEY, coords BLOB, vals BLOB)"
        )
        for left, _, block in iter_minor_blocks(
            element, shape, block_rows=128, max_bytes=64 * 1024**2
        ):
            for i in range(block.shape[0]):
                start, stop = map(int, block.indptr[i : i + 2])
                idx = block.indices[start:stop].astype(np.int64)
                if np.any(idx[1:] <= idx[:-1]):
                    raise ValueError("Noncanonical sparse count coordinates")
                db.execute(
                    "INSERT INTO counts VALUES (?,?,?)",
                    (
                        left + i,
                        idx.tobytes(),
                        _counts(block.data[start:stop]).tobytes(),
                    ),
                )

        def csc(i):
            cols, values = db.execute(
                "SELECT coords, vals FROM counts WHERE row_id=?", (i,)
            ).fetchone()
            row = np.zeros(shape[1], dtype=np.int64)
            row[np.frombuffer(cols, dtype=np.int64)] = np.frombuffer(
                values, dtype=np.int64
            )
            return row

        yield csc
    finally:
        db.close()


def _write_subsets(
    handle,
    matrix,
    shape,
    unit_column,
    label_column,
    evaluation_units,
    count_path,
    staging,
    streams,
):
    cells, genes = shape
    if min(shape) < 1 or genes > 100_000 or cells > 2_000_000:
        raise ValueError("Partition axes exceed the supported AnnData index bounds")
    obs = handle["obs"]
    var = handle["raw/var"] if count_path == "raw/X" else handle["var"]
    samples = _identifiers(obs, obs.attrs.get("_index", "_index"), cells)
    features = _identifiers(var, var.attrs.get("_index", "_index"), genes)
    units = _identifiers(obs, unit_column, cells)
    labels = _identifiers(obs, label_column, cells)
    if len(set(samples)) != cells or len(set(features)) != genes:
        raise ValueError("Partition observation and feature identifiers must be unique")
    evaluation = set(evaluation_units)
    training = set(units) - evaluation
    if not training or not evaluation or not evaluation <= set(units):
        raise ValueError(
            "Both partitions must contain distinct observed biological units"
        )

    # This incremental encoding is byte-for-byte the v1 canonical cohort key.
    # Donor reassignments and alternate splits therefore cannot reset one-shot custody.
    cohort = sha256()
    cohort.update(
        b'{"features":' + canonical_json(sorted(features)) + b',"measurements":['
    )
    order = sorted(range(genes), key=features.__getitem__)
    prefix = b'{"features":' + canonical_json(features) + b',"rows":['
    for stream in streams:
        stream.write(prefix)
    started = [False, False]
    with _row_reader(matrix, shape, staging) as read:
        for ordinal, i in enumerate(sorted(range(cells), key=samples.__getitem__)):
            values = read(i)
            counts = values.tolist()
            which = int(units[i] in evaluation)
            stream = streams[which]
            if started[which]:
                stream.write(b",")
            stream.write(
                canonical_json(
                    {
                        "observation": samples[i],
                        "unit": units[i],
                        "label": labels[i],
                        "counts": counts,
                    }
                )
            )
            started[which] = True
            if ordinal:
                cohort.update(b",")
            cohort.update(canonical_json([samples[i], values[order].tolist()]))
    cohort.update(b"]}")
    for stream in streams:
        stream.write(b"]}")
        stream.seek(0)
    return cohort.hexdigest(), [training, evaluation]


def materialize_counts(
    source,
    source_sha256,
    provenance,
    *,
    verify_provenance,
    count_path,
    unit_column,
    label_column,
    evaluation_units,
    training_vault,
    evaluation_vault,
):
    """Seal independently mountable donor partitions, one verified row at a time."""
    source = _path(source)
    roots = (training_vault.root, evaluation_vault.root)
    if (
        roots[0].is_relative_to(roots[1])
        or roots[1].is_relative_to(roots[0])
        or any(root.is_relative_to(source) for root in roots)
    ):
        raise ValueError("Training and evaluation require separate vaults")
    provenance = deepcopy(provenance)
    if (
        not callable(verify_provenance)
        or verify_provenance(source_sha256, deepcopy(provenance)) is not True
    ):
        raise PermissionError("Partitioning requires verified source-linked provenance")
    if count_path != "X" and not re.fullmatch(r"(?:layers/[^/]+|raw/X)", count_path):
        raise ValueError("Select an exact original-count matrix path")
    with (
        TemporaryDirectory(dir=training_vault.root.parent) as tmp,
        TemporaryFile(dir=training_vault.root) as train,
        TemporaryFile(dir=evaluation_vault.root) as held,
    ):
        staging = Path(tmp)
        with _verified_matrix(source, source_sha256, staging) as (handle, members):
            declarations = _check_provenance(
                handle, source_sha256, provenance, count_path, unit_column, label_column
            )
            matrix = handle[count_path]
            shape = tuple(
                matrix.shape if hasattr(matrix, "shape") else matrix.attrs["shape"]
            )
            if len(shape) != 2:
                raise ValueError("Expected a two-dimensional partition matrix")
            cohort, units = _write_subsets(
                handle,
                matrix,
                shape,
                unit_column,
                label_column,
                evaluation_units,
                count_path,
                staging,
                (train, held),
            )
            if (
                isinstance(handle, h5py.File)
                and source.stat().st_size <= 64 * 1024**2
                and int(shape[0]) * int(shape[1]) <= 500_000
            ):
                # Preserve existing small H5AD inventory/manifest identities on reseal.
                from devbench.analysis.rna_scrna_input_contract import (
                    audit_inherited_anndata,
                )

                inventory = audit_inherited_anndata(handle, source_sha256, provenance)
            else:
                inventory = {
                    "format": "devbench.partition-inventory/2",
                    "source_sha256": source_sha256,
                    "measurement_path": count_path,
                    "shape": [int(n) for n in shape],
                    "provenance": declarations,
                }
        return {
            "cohort_sha256": cohort,
            "source_sha256": source_sha256,
            "inventory_sha256": digest(inventory),
            "count_path": count_path,
            **({"source_members": members} if members else {}),
            "training": {
                "sha256": training_vault.put_partition_stream(train),
                "units_sha256": digest(sorted(units[0])),
            },
            "evaluation": {
                "sha256": evaluation_vault.put_partition_stream(held),
                "units_sha256": digest(sorted(units[1])),
            },
        }


def embargoed(db, identity):
    rows = db.execute(
        "SELECT * FROM scientific_records WHERE record_id=? "
        "AND kind='execution_event' LIMIT 2",
        ("embargo-" + identity,),
    ).fetchall()
    return any(_row(row)["record"]["event"] == "protected_artifact" for row in rows)


def backfill_partition_graph(db, lineage):
    """Restore historical evaluator and donor links from v1 records."""
    from devbench.engine.epistemic_graph import add_edge

    cohort = lineage.removeprefix("partition-")
    if cohort == lineage or not _SHA.fullmatch(cohort):
        return
    seal = _lookup(db, lineage, "partition-manifest")
    if not seal:
        return
    if (
        seal["record"]["event"] != "partition_sealed"
        or seal["record"]["state"].get("cohort_sha256") != cohort
    ):
        raise OperationConflict("Protected partition manifest identity changed")
    owners = {lineage}
    evaluator = _lookup(db, lineage, "authorized")
    if evaluator:
        if evaluator["record"]["event"] != "partition_authorized":
            raise OperationConflict("Protected evaluator identity changed")
        state = evaluator["record"]["state"]
        owners.add(state["lineage"])
        add_edge(
            db,
            state["lineage"],
            "artifact",
            "partition:" + cohort,
            "step",
            state["step"]["step_id"],
        )
    for owner in owners:
        add_edge(
            db,
            owner,
            "basis",
            "donor-forensics:" + cohort,
            "artifact",
            "partition:" + cohort,
        )


class PartitionAuthority:
    """A cohort-keyed custody record in the same SQLite authority as T11."""

    def __init__(self, ledger, cohort_sha256, *, lineage_id=None, cohort_id=None):
        if not isinstance(cohort_sha256, str) or not _SHA.fullmatch(cohort_sha256):
            raise ValueError("Expected an exact cohort digest")
        self.authority = ledger.scientific
        self.lineage = "partition-" + cohort_sha256
        self.node_id = "partition:" + cohort_sha256
        self.investigation = lineage_id
        self.cohort_id = cohort_id or cohort_sha256

    def _record(self, db, event, identity, state):
        self.authority._append_execution_record(
            db,
            self.lineage,
            {
                "kind": "execution_event",
                "record_id": identity,
                "event": event,
                "state_sha256": digest(state),
                "state": state,
            },
        )

    def _protect(self, db, identities):
        for identity in set(identities):
            if not _SHA.fullmatch(identity):
                raise ValueError("Protected artifacts require exact content hashes")
            if not embargoed(db, identity):
                self._record(
                    db,
                    "protected_artifact",
                    "embargo-" + identity,
                    {"sha256": identity},
                )

    def _bind_forensics(self, db, lineage, cohort):
        from devbench.engine.epistemic_graph import add_edge
        from devbench.engine.scientific_authority import _check_lineage

        _check_lineage(lineage)
        _check_lineage("donor-forensics:" + cohort)
        add_edge(
            db, lineage, "basis", "donor-forensics:" + cohort, "artifact", self.node_id
        )

    def _latest(self, db, event):
        row = db.execute(
            "SELECT * FROM scientific_records WHERE lineage_id=? "
            "AND kind='execution_event' AND json_extract(payload,'$.event')=? "
            "ORDER BY revision DESC LIMIT 1",
            (self.lineage, event),
        ).fetchone()
        return _row(row) if row is not None else None

    def current_manifest(self, db):
        return self._latest(db, "partition_sealed")

    def _validate_manifest(self, manifest):
        if type(manifest) is not dict:
            raise ValueError("Invalid exact protected partition manifest")
        manifest = dict(manifest)
        members = manifest.pop("source_members", [])
        if not isinstance(members, list) or any(
            type(v) is not str or not _SHA.fullmatch(v) for v in members
        ):
            raise ValueError("Invalid partition source member digests")
        if (
            set(manifest)
            != {
                "cohort_sha256",
                "source_sha256",
                "inventory_sha256",
                "count_path",
                "training",
                "evaluation",
            }
            or self.lineage != "partition-" + manifest["cohort_sha256"]
            or not all(
                type(manifest[key]) is str and _SHA.fullmatch(manifest[key])
                for key in ("source_sha256", "inventory_sha256")
            )
            or any(
                type(manifest[key]) is not dict
                or set(manifest[key]) != {"sha256", "units_sha256"}
                or not all(
                    type(value) is str and _SHA.fullmatch(value)
                    for value in manifest[key].values()
                )
                for key in ("training", "evaluation")
            )
            or manifest["training"]["units_sha256"]
            == manifest["evaluation"]["units_sha256"]
            or manifest["training"]["sha256"] == manifest["evaluation"]["sha256"]
        ):
            raise ValueError("Invalid exact protected partition manifest")
        return manifest, members

    def seal(
        self,
        manifest,
        *,
        lineage_id=None,
        cohort_id=None,
        forensic_evidence_sha256=None,
    ):
        manifest, members = self._validate_manifest(manifest)
        with self.authority._execution_tx(self.lineage) as db:
            self._bind_forensics(
                db,
                lineage_id or self.investigation or self.lineage,
                cohort_id or self.cohort_id,
            )
            if members:
                manifest["source_members_sha256"] = digest(sorted(set(members)))
            previous = self.current_manifest(db)
            seal_id = "partition-manifest"
            if previous is not None:
                old = previous["record"]["state"]
                if old == manifest:
                    return self._status(db)
                stale = self._invalidation_digests(db)
                if not stale or forensic_evidence_sha256 not in stale:
                    raise OperationConflict(
                        "The cohort already has an immutable partition"
                    )
                consumed = self._consumption(db)
                if (
                    _lookup(db, self.lineage, "compromised")
                    or (consumed is not None and not self._unlaunched(db, consumed))
                    or self._prior_exposure(
                        db,
                        (
                            old["training"]["sha256"],
                            old["evaluation"]["sha256"],
                            old["source_sha256"],
                        ),
                    )
                ):
                    raise OperationBlocked("protected_partition_already_exposed")
                # A correction acknowledges only these exact invalidations. Later
                # changes to the same donor map revoke the replacement as well.
                for sha in stale:
                    self._record(
                        db,
                        "partition_repartitioned",
                        "partition-change-" + sha,
                        {
                            "previous_manifest_sha256": previous["sha256"],
                            "replacement_manifest_sha256": digest(manifest),
                            "invalidation_sha256": sha,
                        },
                    )
                seal_id = "partition-manifest-" + forensic_evidence_sha256
            self._record(db, "partition_sealed", seal_id, manifest)
            protected = [
                manifest["source_sha256"],
                manifest["evaluation"]["sha256"],
                *members,
            ]
            self._protect(db, protected)
            if self._prior_exposure(db, protected):
                self._record(
                    db,
                    "partition_compromised",
                    "compromised",
                    {"reason": "prior_cohort_exposure"},
                )
                return "compromised"
            return "sealed"

    @staticmethod
    def _prior_exposure(db, identities):
        # Use one bound JSON array even for Zarr sources with many chunk files.
        hashes = (canonical_json(sorted(set(identities))).decode(),)
        candidates = "WITH protected AS (SELECT value FROM json_each(?)) "
        if db.execute(
            candidates
            + """
             SELECT 1 FROM scientific_records r WHERE r.kind='adaptive_event'
             AND json_extract(r.payload,'$.event')='dispatch'
             AND (EXISTS (SELECT 1 FROM json_each(r.payload,'$.state.envelope.pins') p
                       WHERE json_extract(p.value,'$.sha256') IN protected)
                  OR EXISTS (SELECT 1 FROM json_each(r.payload,
                    '$.state.envelope.derived_source_sha256s')
                       WHERE value IN protected))
             LIMIT 1""",
            hashes,
        ).fetchone():
            return True
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='scientific_disclosures'"
        ).fetchone():
            return bool(
                db.execute(
                    candidates
                    + """
                SELECT 1 FROM scientific_disclosures d
                WHERE json_extract(d.payload,'$.possible')=1 AND (
                    json_extract(d.payload,'$.content_sha256') IN protected
                    OR json_extract(d.payload,'$.scope.content_sha256') IN protected
                    OR EXISTS (SELECT 1 FROM json_each(d.payload,'$.scope.roots')
                               WHERE value IN protected)
                    OR EXISTS (SELECT 1 FROM json_each(d.payload,
                        '$.query_page.dependencies') WHERE value IN protected))
                LIMIT 1""",
                    hashes,
                ).fetchone()
            )
        return False

    def _consumption(self, db):
        row = db.execute(
            """SELECT * FROM scientific_records WHERE lineage_id=?
            AND kind='execution_event'
            AND (record_id='consumed' OR record_id GLOB 'consumed-*')
            ORDER BY revision DESC LIMIT 1""",
            (self.lineage,),
        ).fetchone()
        return _row(row)["record"]["state"] if row is not None else None

    def _unlaunched(self, db, token):
        lineage, attempt_id = token.get("lineage_id"), token.get("attempt_id")
        if not lineage or not attempt_id:
            return False
        attempt = self.authority._load_state(db, lineage, attempt_id)
        return (
            attempt is not None
            and attempt["token"] == token
            and attempt["execution_state"] == "noncompletion_confirmed"
            and attempt["cleanup_state"] == "confirmed"
            and attempt["external_job_id"] is None
            and attempt.get("no_container_binding") is True
        )

    def _invalidation_digests(self, db):
        from devbench.engine.epistemic_graph import invalidation_record

        # The same sealed cohort may be authorized from several reopened handles.
        # Only a custody relationship actually bound to this exact seal is relevant.
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='dependency_edges'"
        ).fetchone():
            owners = db.execute(
                "SELECT DISTINCT lineage_id FROM dependency_edges "
                "WHERE target_kind='artifact' AND target_id=? "
                "AND source_kind='basis' AND source_id LIKE 'donor-forensics:%'",
                (self.node_id,),
            )
            outstanding = []
            for owner in owners:
                change = invalidation_record(db, owner[0], "artifact", self.node_id)
                if change and not _lookup(
                    db, self.lineage, "partition-change-" + change["sha256"]
                ):
                    outstanding.append(change["sha256"])
            return sorted(set(outstanding))
        return []

    def _authorization(self, db):
        authorized = self._latest(db, "partition_authorized")
        manifest = self.current_manifest(db)
        return (
            authorized
            if authorized and manifest and authorized["revision"] > manifest["revision"]
            else None
        )

    def _status(self, db):
        if _lookup(db, self.lineage, "compromised"):
            return "compromised"
        if self._invalidation_digests(db):
            return "invalidated"
        consumed = self._consumption(db)
        if consumed is not None and not self._unlaunched(db, consumed):
            return "consumed"
        if self._authorization(db):
            return "authorized"
        return "sealed" if self.current_manifest(db) else "absent"

    def authorize(self, lineage, step, inputs, basis):
        """Freeze the evaluator's step, input pins and inherited decision basis."""
        state = self.entitlement(lineage, step, inputs, basis)
        with self.authority._execution_tx(self.lineage) as db:
            self._bind_forensics(db, lineage, self.cohort_id)
            if self._status(db) != "sealed" or not self._valid_inputs(db, inputs):
                raise OperationBlocked("protected_partition_unavailable")
            record_id = "authorized"
            if _lookup(db, self.lineage, record_id):
                record_id += "-" + self.current_manifest(db)["sha256"]
            from devbench.engine.epistemic_graph import add_edge

            add_edge(db, lineage, "artifact", self.node_id, "step", step.step_id)
            self._record(db, "partition_authorized", record_id, state)
        return digest(state)

    @staticmethod
    def entitlement(lineage, step, inputs, basis):
        if step.purpose != "protected_evaluation" or not step.held_out:
            raise PermissionError(
                "An evaluation entitlement requires a held-out evaluator"
            )
        if any(
            item.learned_scope in {"full_cohort", "unknown"} for item in inputs.values()
        ):
            raise OperationBlocked(
                "adaptive_held_out_full_cohort_or_unknown_learned_state"
            )
        return {
            "lineage": lineage,
            "step": step.model_dump(mode="json"),
            "inputs": {
                name: item.model_dump(mode="json") for name, item in inputs.items()
            },
            "basis": basis,
        }

    def _valid_inputs(self, db, inputs):
        manifest = self.current_manifest(db)["record"]["state"]
        evaluation = manifest["evaluation"]
        return sum(
            item.sha256 == evaluation["sha256"]
            and item.unit_membership_sha256 == evaluation["units_sha256"]
            for item in inputs.values()
        ) == 1 and all(
            item.learned_scope in {"none", "partition_only"}
            and (
                item.sha256 == evaluation["sha256"]
                or item.unit_membership_sha256 == manifest["training"]["units_sha256"]
                and not embargoed(db, item.sha256)
            )
            for item in inputs.values()
        )

    def check(self, db, lineage, step, inputs, basis, *, token=None, consume=False):
        state = self.entitlement(lineage, step, inputs, basis)
        frozen = self._authorization(db)
        status = self._status(db)
        if (
            status not in {"authorized", "consumed"}
            or frozen["record"]["state"] != state
            or not self._valid_inputs(db, inputs)
        ):
            raise OperationBlocked("protected_partition_entitlement_mismatch")
        if status == "consumed":
            if token is None or self._consumption(db) != token:
                raise OperationBlocked("protected_partition_consumed")
        elif consume:
            previous = self._consumption(db)
            identity = (
                "consumed" if previous is None else "consumed-" + token["attempt_id"]
            )
            self._record(db, "partition_consumed", identity, token)
        return True

    def check_training_ancestry(self, db, state, inputs):
        record = self.current_manifest(db)
        if record is None:
            raise OperationBlocked("protected_partition_unavailable")
        manifest = record["record"]["state"]
        base, held = manifest["training"]["sha256"], manifest["evaluation"]["sha256"]
        pending = [item.version_id for item in inputs.values() if item.sha256 != held]
        visited = set()
        while pending:
            version = pending.pop()
            if version in visited:
                continue
            visited.add(version)
            item, producer = state.artifacts[version]
            if item["sha256"] == base and item["learned_scope"] == "none":
                continue
            if (
                producer is None
                or item["learned_scope"] != "partition_only"
                or embargoed(db, item["sha256"])
            ):
                raise OperationBlocked(
                    "protected_partition_unverified_training_ancestry"
                )
            outcome = state.latest[producer]
            parent = state.dispatches[outcome["attempt_id"]]["envelope"]
            if (
                not outcome.get("accepted_record_id")
                or not parent["step"].get("oci_method_version_id")
                or parent["step"]["held_out"]
                or not parent["pins"]
            ):
                raise OperationBlocked(
                    "protected_partition_unverified_training_ancestry"
                )
            pending.extend(pin["version_id"] for pin in parent["pins"])

    def compromise(self, reason):
        with self.authority._execution_tx(self.lineage) as db:
            status = self._status(db)
            if status not in {"absent", "compromised"}:
                self._record(
                    db, "partition_compromised", "compromised", {"reason": reason}
                )

    def protect_outputs(self, identities):
        with self.authority._execution_tx(self.lineage) as db:
            self._protect(db, identities)


def seal_holdout(
    partition: PartitionAuthority, manifest: dict, *, forensic_evidence_sha256=None
) -> str:
    """Seal a held-out manifest through the coordinator's partition authority."""
    if type(partition) is not PartitionAuthority:
        raise PermissionError(
            "Sealing a holdout requires the exact partition authority"
        )
    return partition.seal(manifest, forensic_evidence_sha256=forensic_evidence_sha256)
