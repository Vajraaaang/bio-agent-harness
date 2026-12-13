import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

from devharness.custody.legacy_v2.package import inspect_package
from devharness.interfaces.legacy_v2 import summary
from devharness.interfaces.studio_api import StudioRuntime
from devharness.interfaces.studio_report import build_session_package_zip, build_session_report

from .test_reader import fixture


@pytest.mark.parametrize("case", ["reference", "damaged", "missing", "private", "version"])
def test_package(tmp_path: Path, case: str) -> None:
    source = tmp_path / "source"
    ledger = fixture(source)
    (source / "data").mkdir()
    path = source / "data" / "sample.csv"
    path.write_bytes(b"test")
    digest = sha256(b"test").hexdigest()
    ledger.register_artifact(
        artifact_id="sample",
        session_id="first",
        relative_path="data/sample.csv",
        sha256=digest,
        fmt="csv",
        measurement_class="raw_integer_counts",
        count_1_verified=True,
        tainted_noncount=False,
        privacy_class="public",
        source_lane="intake",
        metadata={},
    )
    rt = StudioRuntime(workspace=source, read_only=True)
    try:
        report = build_session_report(
            policy=rt.policy,
            ledger=rt.ledger,
            dag=rt.dag,
            ops=rt.ops,
            session_id="first",
            read_only=True,
            scrub_fn=lambda value: value,
        )
        raw, _ = build_session_package_zip(
            report=report, ops=rt.ops, session_id="first", ledger=rt.ledger
        )
    finally:
        rt.close()
    original = tmp_path / "archive.zip"
    original.write_bytes(raw)
    assert inspect_package(original).references == (digest,)
    assert summary(["write", str(original)])["status"] == "UPGRADE_REQUIRED"
    with ZipFile(original) as z:
        files = {k: z.read(k) for k in z.namelist()}
    manifest = json.loads(files["MANIFEST.json"])
    if case == "missing":
        manifest["referenced_inputs"] = []
    if case == "version":
        manifest["schema_version"] = "unknown"
    if case == "private":
        report["workspace_mode"] = "private_offline"
        files["report.json"] = json.dumps(report).encode()
    files["MANIFEST.json"] = json.dumps(manifest).encode()
    sums = {k: sha256(data).hexdigest() for k, data in files.items() if k != "SHA256SUMS.json"}
    files["SHA256SUMS.json"] = json.dumps(dict(files=sums, clinical_release_allowed=False)).encode()
    if case == "damaged":
        files["summary.md"] = b"changed"
    target = tmp_path / "copy.zip"
    with ZipFile(target, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    result = summary(["package", str(target)])
    if case in ("missing", "reference"):
        assert result["missing"] == int(case == "missing")
        assert result["replayable"] is False
    else:
        assert result["status"] == ("FORBIDDEN" if case == "private" else "QUARANTINED")
