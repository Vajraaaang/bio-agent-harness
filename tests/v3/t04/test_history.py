"""Historical V2 synthetic workspaces, never a source of current authority.

legacy-a.zip and legacy-b.zip preserve two independent calls to history(root)
from tests/v3/t04/test_history.py at 25811ee3e43d78551d3f6c6d7d448edf0a142c01
(source SHA-256 c93177cb2088ff2ad9e82bbd0ec7328031a32ad63c93e38dd4b34b673ee264f9).
legacy-runtime.zip preserves the workspace at TemporaryDirectory cleanup
of test_p0_1_executor_bulk_de_calibration_gate_and_duplicate_staging in
tests/test_runtime_oci_and_daemon.py at the same revision (source SHA-256
04b438224c735b9f2ad71feff1df564a80147ee0fa210a42297b0545711607d3).
Each contains the closed public-only workspace with original modes and a
separate signers.json of public keys returned by that fixture. The L2 rows
are synthetic test records. Only the disposable plan approvals were signed.
"""

import json
from hashlib import sha256
from pathlib import Path
from shutil import copytree
from zipfile import ZipFile

import pytest

from devharness.custody.canonical import canonical_json_bytes, sha256_json
from devharness.custody.legacy_v2.history import KeyHistory
from devharness.custody.legacy_v2.reader import inspect_archive
from devharness.custody.legacy_v2.snapshot import DAG
from devharness.custody.trust import TrustedSigner, generate_ed25519_keypair, public_key_fingerprint
from devharness.custody.v3.codec import Refusal

from .test_migration import service
from .test_reader import inventory

_ARCHIVES = {
    "legacy-runtime.zip": "b973bf2e691697dfbadf5df5401cf3b28ad2a833c992b011079d5e782c414739",
    "legacy-a.zip": "11dc85e8277f025be0e106855105be760830e91a24bc2b5a0573c5f6019cbd0a",
    "legacy-b.zip": "6036f2c75f19aca760994505b6c503501145d4c3c43d91f25e9f85bd943421fe",
}


def history(root: Path, name: str = "legacy-a.zip") -> KeyHistory:
    path = Path(__file__).with_name(name)
    assert sha256(path.read_bytes()).hexdigest() == _ARCHIVES[name]
    root.mkdir(mode=0o700)
    with ZipFile(path) as archive:
        keys = tuple(
            TrustedSigner.model_validate(k) for k in json.loads(archive.read("signers.json"))
        )
        for member in archive.infolist():
            if member.filename == "signers.json":
                continue
            target = root / member.filename
            assert target.resolve().is_relative_to(root.resolve())
            if member.is_dir():
                target.mkdir(mode=0o700)
            else:
                target.write_bytes(archive.read(member))
            target.chmod((member.external_attr >> 16) & 0o777)
    if name == "legacy-runtime.zip":
        return KeyHistory(keys)
    return KeyHistory(keys, (public_key_fingerprint(keys[0].public_key_pem),))


def test_originals(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    keys = history(root)
    before = inventory(root)
    view = inspect_archive(root, tmp_path, keys)
    assert [r[1] for r in view.outcomes] == ["failed", "abstained", "completed"]
    assert view.outcomes[-1][-1] == "L2" and view.stale == ("review",)
    assert ("s", "shared", "E_ABSTAIN", "none") in view.aims
    assert [r[1] for r in view.signatures] == ["verified_revoked", "verified"]
    rotated = keys.keys[0].model_copy(update={"public_key_pem": generate_ed25519_keypair()[1]})
    assert inspect_archive(root, tmp_path, KeyHistory((rotated,))).signatures[0][1] == "unverified"
    m = service(tmp_path / "store")
    receipt = m.run(root, retained=m.store.prefix(), keys=keys)
    rows = next(r for r in receipt.records if r.name == "IdentifierMap").payload["bindings"]
    aims = [r for r in rows if r["kind"] == "aim"]
    assert [r["session_id"] for r in aims] == ["s", "t"]
    assert len({r["replacement"] for r in aims}) == 2
    assert inventory(root) == before


@pytest.mark.parametrize("fault", ["object", "head", "mixed", "truncated"])
def test_unknown(tmp_path: Path, fault: str) -> None:
    root = tmp_path / "archive"
    history(root)
    dag = root / DAG
    if fault == "object":
        next((dag / "objects").iterdir()).unlink()
    elif fault == "head":
        (dag / "root.sha256").unlink()
    elif fault == "mixed":
        other = tmp_path / "other"
        other_keys = history(other, "legacy-b.zip")
        assert (
            inspect_archive(other, tmp_path, other_keys).root
            != inspect_archive(root, tmp_path).root
        )
        (root / DAG).rename(tmp_path / "saved")
        copytree(other / DAG, root / DAG)
    else:
        node = next((dag / "nodes").iterdir())
        node.chmod(0o600)
        node.write_bytes(b"{")
    with pytest.raises(Refusal):
        inspect_archive(root, tmp_path)


def test_rehashed_wrong_result(tmp_path: Path) -> None:
    from devharness.custody.dag import ExecutionDAG

    root = tmp_path / "source"
    history(root)
    dag = ExecutionDAG(root / DAG, read_only=True)
    original = dag.nodes_dir / (dag.head() + ".json")
    node = json.loads(original.read_bytes())
    node["objects"] = [
        next(
            obj.name
            for obj in dag.objects_dir.iterdir()
            if obj.name != node["payload"]["result_sha256"]
        )
    ]
    digest = sha256_json(node)
    original.unlink()
    (dag.nodes_dir / (digest + ".json")).write_bytes(canonical_json_bytes(node))
    dag.root_file.chmod(0o600)
    dag.root_file.write_text(digest)
    assert dag.verify_root()[0]
    with pytest.raises(Refusal):
        inspect_archive(root, tmp_path)


def test_read_only_entry_point(tmp_path: Path) -> None:
    import subprocess
    import sys

    from devharness.custody.trust import init_trust_store

    source = tmp_path / "archive"
    keys = history(source)
    init_trust_store(source, keys.keys)
    before = inventory(source)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "devharness.interfaces.legacy_v2",
            "archive",
            str(source),
            str(tmp_path),
        ],
        capture_output=True,
        check=True,
    )
    report = json.loads(result.stdout)
    assert report["unverified_signatures"] == 0
    assert report["verified_signatures"] == 2
    assert report["stale_reviews"] == 1 and report["replayable"] is False
    assert inventory(source) == before


def test_historical_bulk_de_runtime_gates(tmp_path: Path) -> None:
    """Retain the original post-execution checks behind the current pre-execution gate."""
    import sqlite3
    from contextlib import closing

    from devharness.custody.legacy_v2.snapshot import DB

    root = tmp_path / "runtime"
    keys = history(root, "legacy-runtime.zip")
    before = inventory(root)
    view = inspect_archive(root, tmp_path, keys)
    assert [s for _, s in view.signatures] == ["verified"] * 6
    assert [(status, tier) for _, status, tier in view.outcomes] == [
        ("abstained", "none"),
        ("completed", "L1"),
        ("abstained", "none"),
        ("abstained", "none"),
        ("completed", "L1"),
        ("completed", "L2"),
    ]
    with closing(sqlite3.connect((root / DB).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = [
            db.execute(
                "SELECT p.calibration_status,r.receipt_json FROM runs r JOIN plans p "
                "ON r.plan_id=p.plan_id WHERE r.run_id=?",
                (rid,),
            ).fetchone()
            for rid, _, _ in view.outcomes
        ]
    receipts = [json.loads(raw) for _, raw in rows]
    for index, model, measurement, count in (
        (0, "gaussian_ols", "continuous_normalized", False),
        (2, "negative_binomial_irls_lrt", "ambient_adjusted_counts", True),
        (3, "negative_binomial_irls_lrt", "raw_integer_counts", False),
    ):
        assert rows[index][0] == "calibrated_L2"
        rec = receipts[index]
        assert rec["model"] == model and rec["measurement_class"] == measurement
        assert rec["count_1_verified"] is count
        assert rec["calibration_status"] == "uncalibrated_L1"
        assert rec["error"] == (
            "bulk_de confirmatory calibrated_L2 requires COUNT-1 verified "
            "raw_integer_counts with negative_binomial_irls_lrt"
        )
    assert receipts[1]["calibration_status"] == "operator_acknowledged_L1"
    assert receipts[4]["calibration_status"] == "uncalibrated_L1"
    assert receipts[5]["calibration_status"] == "calibrated_L2"
    assert receipts[5]["input_matrix_values_sha256"] == "8" * 64
    assert inventory(root) == before
