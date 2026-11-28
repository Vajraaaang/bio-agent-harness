"""Synthetic observations verifying streamed partition custody and invalidation."""

import hashlib
import json

import anndata as ad
import h5py
import numpy as np
import pandas as pd
import pytest
from scipy.sparse import csc_matrix, csr_matrix

from devbench.core.protected_partitions import PartitionVault, digest
from devbench.engine.partition_authority import PartitionAuthority, materialize_counts
from devbench.engine.provenance import hash_artifact
from devbench.engine.workflow_operations import OperationBlocked
from tests.test_investigation_invalidation import artifact, link, make, step


def _seal(path, train, held, *, measurement=None):
    sha = hash_artifact(path)["sha256"]
    provenance = [
        {"artifact_sha256": sha, "source": "synthetic observations", **row}
        for row in [
            {
                "path": "X",
                **(
                    {"representation": "original_counts"}
                    if measurement is None
                    else measurement
                ),
            },
            {"path": "obs/donor", "label_origin": "independent_assignment"},
            {"path": "obs/type", "label_origin": "orthogonal_measurement"},
        ]
    ]
    return materialize_counts(
        path,
        sha,
        provenance,
        verify_provenance=lambda s, p: s == sha and p == provenance,
        count_path="X",
        unit_column="donor",
        label_column="type",
        evaluation_units=["b"],
        training_vault=train,
        evaluation_vault=held,
    )


def _source(counts):
    n, g = counts.shape
    return ad.AnnData(
        counts,
        obs=pd.DataFrame(
            {"donor": ["a", "b"] * (n // 2), "type": ["known"] * n},
            index=[f"s{x:05}" for x in reversed(range(n))],
        ),
        var=pd.DataFrame(index=[f"g{x:05}" for x in reversed(range(g))]),
    )


def test_partition_larger_than_inline_budget_is_chunk_verified_and_row_sliced(
    tmp_path, monkeypatch
):
    root = tmp_path.resolve()
    path = root / "source.h5ad"
    data = _source(np.full((640, 5000), 1_000_000_000, np.int32))
    data.write_h5ad(path)
    train, held = (PartitionVault(root / name) for name in ("training", "evaluation"))
    get = h5py.Dataset.__getitem__

    def bounded(ds, key):
        if ds.name == "/X":
            assert isinstance(key, tuple) and isinstance(key[0], int), (
                "matrix read exceeds one observation"
            )
        return get(ds, key)

    monkeypatch.setattr(h5py.Dataset, "__getitem__", bounded)
    manifest = _seal(path, train, held)
    identity = manifest["training"]["sha256"]
    proof = train.root / (identity + ".chunks")
    desc = json.loads(proof.read_bytes())
    assert desc["size_bytes"] > 16_000_000 and desc["chunk_bytes"] == 1024**2
    with PartitionVault(train.root).open(identity) as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == identity
    assert not (held.root / identity).exists()
    proof.chmod(0o600)
    desc["chunks_sha256"] = "0" * 64
    proof.write_text(json.dumps(desc))
    with pytest.raises(ValueError, match="manifest"):
        with train.open(identity):
            pytest.fail("damaged manifest admitted")


@pytest.mark.parametrize("matrix_type", [csr_matrix, csc_matrix])
def test_sparse_h5ad_and_zarr_share_canonical_cohort_and_donor_seal(
    tmp_path, matrix_type
):
    root = tmp_path.resolve()
    data = _source(matrix_type([[1, 0, 2], [4, 0, 0], [3, 1, 0], [0, 0, 7]]))
    paths = [root / "source.h5ad", root / "source.zarr"]
    data.write_h5ad(paths[0])
    data.write_zarr(paths[1])
    train, held = (PartitionVault(root / name) for name in ("train", "held"))
    one, two = (_seal(path, train, held) for path in paths)
    assert one["source_sha256"] != two["source_sha256"]
    assert one["training"] == two["training"] and one["evaluation"] == two["evaluation"]
    assert (
        one["cohort_sha256"]
        == two["cohort_sha256"]
        == digest(
            {
                "features": ["g00000", "g00001", "g00002"],
                "measurements": [
                    ["s00000", [7, 0, 0]],
                    ["s00001", [0, 1, 3]],
                    ["s00002", [0, 0, 4]],
                    ["s00003", [2, 0, 1]],
                ],
            }
        )
    )
    with held.open(two["evaluation"]["sha256"]) as stream:
        rows = json.load(stream)["rows"]
        assert [(r["observation"], r["unit"]) for r in rows] == [
            ("s00000", "b"),
            ("s00002", "b"),
        ]


@pytest.mark.wal
def test_donor_correction_closes_exact_partition_before_consumption(tmp_path):
    from devbench.engine.epistemic_graph import propagate_invalidation

    flow = make(tmp_path)
    cohort = digest("cohort")
    partition = PartitionAuthority(
        flow.ledger, cohort, lineage_id="study", cohort_id="arm"
    )
    held = artifact("held").model_copy(update={"unit_membership_sha256": digest(["b"])})
    manifest = {
        "cohort_sha256": cohort,
        "source_sha256": digest("original"),
        "inventory_sha256": digest("audit"),
        "count_path": "X",
        "training": {"sha256": digest("train"), "units_sha256": digest(["a"])},
        "evaluation": {
            "sha256": held.sha256,
            "units_sha256": held.unit_membership_sha256,
        },
    }
    assert partition.seal(manifest) == "sealed"
    node = step(
        "eval",
        link("counts", "held", immutable=True),
        purpose="protected_evaluation",
        held_out=True,
    )
    partition.authorize("study", node, {"held": held}, {})
    with flow.authority._execution_tx("study") as db:
        for source in ["qc-mask:arm", "donor-forensics:sibling"]:
            propagate_invalidation(
                db, "study", [("basis", source, "compute")], "diagnostic_revisit"
            )
        assert partition.check(db, "study", node, {"held": held}, {})
        propagate_invalidation(
            db,
            "study",
            [("basis", "donor-forensics:arm", "compute")],
            "mapping_corrected",
        )
        assert partition._status(db) == "invalidated"
        with pytest.raises(OperationBlocked, match="entitlement"):
            partition.check(
                db,
                "study",
                node,
                {"held": held},
                {},
                token={"attempt": "stale"},
                consume=True,
            )
        assert partition._consumption(db) is None
        (invalidation_sha,) = partition._invalidation_digests(db)
    replacement = dict(
        manifest,
        evaluation={
            "sha256": digest("corrected evaluation"),
            "units_sha256": digest(["b", "c"]),
        },
    )
    assert (
        partition.seal(replacement, forensic_evidence_sha256=invalidation_sha)
        == "sealed"
    )
    with flow.authority._execution_tx("study") as db:
        assert partition.current_manifest(db)["record"]["state"] == replacement
        with pytest.raises(OperationBlocked, match="entitlement"):
            partition.check(db, "study", node, {"held": held}, {})


@pytest.mark.parametrize(
    "declaration,message",
    [
        ({}, "original measurements"),
        (
            {
                "representation": "normalized_expression",
                "training_scope": "full_cohort",
            },
            "adaptive_held_out_full_cohort_or_unknown_learned_state",
        ),
        (
            {"representation": "original_counts", "training_scope": "unknown"},
            "adaptive_held_out_full_cohort_or_unknown_learned_state",
        ),
    ],
)
def test_zarr_declared_fitted_or_unknown_measurements_are_never_sealed(
    tmp_path, declaration, message
):
    root = tmp_path.resolve()
    path = root / "latent.zarr"
    _source(np.array([[0.8, 0.1], [0.2, 0.9]])).write_zarr(path)
    train, held = (PartitionVault(root / name) for name in ("train", "held"))
    with pytest.raises(PermissionError, match=message):
        _seal(path, train, held, measurement=declaration)
    assert list(train.root.iterdir()) == list(held.root.iterdir()) == []


@pytest.mark.wal
def test_partition_embargo_covers_individually_addressable_zarr_payloads(tmp_path):
    from devbench.engine.partition_authority import embargoed

    root = tmp_path.resolve()
    path = root / "raw.zarr"
    _source(np.array([[1, 2], [3, 4]])).write_zarr(path)
    train, held = (PartitionVault(root / name) for name in ("train", "held"))
    manifest = _seal(path, train, held)
    member = next(
        item for item in (path / "X").iterdir() if not item.name.startswith(".")
    )
    chunk = hashlib.sha256(member.read_bytes()).hexdigest()
    assert chunk in manifest["source_members"]
    flow = make(root)
    authority = PartitionAuthority(
        flow.ledger, manifest["cohort_sha256"], lineage_id="study"
    )
    assert authority.seal(manifest) == "sealed"
    with flow.authority._execution_tx("study") as db:
        assert embargoed(db, chunk)


@pytest.mark.wal
def test_planner_seals_a_registered_mounted_zarr_on_its_investigation(tmp_path):
    from devbench.engine.workflow_operations import LEDGER_NAME, WorkflowOperationLedger
    from tests.test_method_planner import setup

    root = tmp_path.resolve()
    planner, state, *_ = setup(root)
    sid = state["session_id"]
    ledger = WorkflowOperationLedger(
        planner.methods.root / LEDGER_NAME, scientific=True
    )
    source = root / "cohort.zarr"
    _source(np.array([[1, 2], [2, 4]])).write_zarr(source)
    backend = planner.exploratory_executor(sid, ledger, ())
    source_sha = backend.zarr_vault.put(source)
    records = [
        {"path": k, "artifact_sha256": source_sha, "source": "synthetic", **v}
        for k, v in {
            "X": {"representation": "original_counts"},
            "obs/donor": {"label_origin": "independent_assignment"},
            "obs/type": {"label_origin": "orthogonal_measurement"},
        }.items()
    ]
    partition, manifest, status = planner.prepare_protected_partition(
        sid,
        ledger,
        source_sha,
        records,
        verify_provenance=lambda sha, p: sha == source_sha and p == records,
        count_path="X",
        unit_column="donor",
        label_column="type",
        evaluation_units=["b"],
        allow_data_execution=True,
    )
    assert status == "sealed"
    with ledger._database() as db:
        assert (
            db.execute(
                "SELECT target_id FROM dependency_edges WHERE lineage_id=? "
                "AND source_kind='basis' AND source_id=?",
                (sid, "donor-forensics:" + manifest["cohort_sha256"]),
            ).fetchone()[0]
            == partition.node_id
        )
