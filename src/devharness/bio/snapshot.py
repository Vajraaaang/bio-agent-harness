"""Dynamically track all Python kernels in SHA-256 runtime snapshots."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from devharness.custody.canonical import sha256_file, sha256_json

BIO_DIR = Path(__file__).resolve().parent
# Core statistical & I/O helpers directly imported by calibrated kernels; explicitly excludes
# calibration.py so updating PINNED_CALIBRATOR_PUBLIC_KEYS does not invalidate snapshot_sha256.
_CORE_BIO_MODULES: tuple[str, ...] = (
    "design.py",
    "measurement.py",
    "multiplicity.py",
    "storage.py",
)


def collect_bio_source_snapshot() -> dict[str, Any]:
    """Hash live bio kernel modules and core statistical helpers dynamically."""
    files: dict[str, str] = {}
    for rel_name in _CORE_BIO_MODULES:
        core_path = BIO_DIR / rel_name
        if core_path.is_file():
            files[rel_name] = sha256_file(core_path)
    base = BIO_DIR / "kernels"
    if base.exists():
        for path in sorted(base.rglob("*.py")):
            if path.is_file():
                rel = path.relative_to(BIO_DIR).as_posix()
                files[rel] = sha256_file(path)
    return {
        "schema_version": "devharness.bio-snapshot/2",
        "file_count": len(files),
        "files": files,
        "snapshot_sha256": sha256_json(files),
    }
