"""The critic must preserve unavailable rows and distinguish agreement from identity."""

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from devharness.bio.critic import corroborate_external_cohort
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.interfaces.workspace_ops import WorkspaceKernelService


@pytest.fixture
def service(tmp_path: Path) -> WorkspaceKernelService:
    return WorkspaceKernelService(
        workspace=tmp_path,
        ledger=CustodyLedger(tmp_path / "db.sqlite3"),
        dag=ExecutionDAG(tmp_path / "dag"),
        outputs_dir=tmp_path / "out",
    )


def fitted(effects: list[float]) -> list[dict[str, Any]]:
    return [
        dict(feature_id=str(i), status="estimated", effect=e, p_value=0.001, q_value=0.001)
        for i, e in enumerate(effects)
    ]


@pytest.mark.parametrize(
    "effects", [[1.0, 2.0, 3.0], [1.00001, 2.0, 3.0], [2.0, 4.0, 6.0], [1.0, 2.0, 90.0]]
)
def test_agreement_is_review_only(service: WorkspaceKernelService, effects: list[float]) -> None:
    primary = service.workspace / "a"
    external = service.workspace / "b"
    primary.write_bytes(b"first")
    external.write_bytes(b"second")
    rows = fitted([1.0, 2.0, 3.0])
    other = fitted(effects)
    assert not service._is_external_clone(
        external_table_id="b",
        eff_tid="a",
        prim_path=primary,
        ext_path=external,
        primary_rows=rows,
        ext_rows=other,
    )
    assert service._requires_similarity_review(rows, other)
    assert not service._requires_similarity_review(rows, fitted([3.0, 1.0, 2.0]))
    assert service._is_external_clone(
        external_table_id="a",
        eff_tid="a",
        prim_path=primary,
        ext_path=external,
        primary_rows=rows,
        ext_rows=other,
    )
    missing = service._extract_cohort_provenance({}, {})
    assert not service._compare_cohort_provenance(missing, missing)[0]


def test_failed_census(service: WorkspaceKernelService) -> None:
    rows = fitted([1.0] * 50)
    rows.extend(
        dict(feature_id=str(i), status="failed", effect=None, p_value=None, q_value=None)
        for i in range(50, 1000)
    )
    table = service.workspace / "t.parquet"
    pd.DataFrame(rows).to_parquet(table)
    loaded, invalid = service._load_critic_table_rows(table, claim_type="differential_expression")
    assert len(loaded) == 1000
    assert invalid
    assert not corroborate_external_cohort(
        primary_rows=rows, external_rows=rows[:50], claim_type="differential_expression"
    )["corroborated"]
