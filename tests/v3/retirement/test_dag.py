"""A historical payload can be retained as opaque bytes, never reissued as a grant."""

from pathlib import Path

import pytest

from devharness.custody.canonical import canonical_json_bytes
from devharness.custody.dag import ExecutionDAG


@pytest.mark.parametrize(
    "key, high, supported",
    [
        ("claim_tier", "L3", "L1"),
        ("evidence_tier", "L2", "L1"),
        ("calibration_status", "calibrated_L2", "uncalibrated_L1"),
        ("clinical_release_allowed", True, False),
    ],
)
def test_new_dag_writes_have_an_l1_ceiling(
    tmp_path: Path, key: str, high: object, supported: object
) -> None:
    dag = ExecutionDAG(tmp_path / "dag")
    original = canonical_json_bytes({key: high})
    archived = dag.store_bytes(original)
    head = dag.record(kind="test", payload={key: supported}, object_digests=(archived,))
    with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
        dag.record(kind="test", payload={key: high})
    assert dag.head() == head and dag.verify_root() == (True, 1)
    assert dag.read_object_bytes(archived) == original
