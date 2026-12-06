"""Dynamically track all Python kernels and R drivers in SHA-256 runtime snapshots."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from devharness.custody.canonical import sha256_file, sha256_json

BIO_DIR = Path(__file__).resolve().parent


def collect_bio_source_snapshot() -> dict[str, Any]:
    """Hash every kernel Python file and every R driver under src/devharness/bio/ dynamically."""
    files: dict[str, str] = {}
    for sub in ("kernels", "r"):
        base = BIO_DIR / sub
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in {".py", ".R"}:
                rel = path.relative_to(BIO_DIR).as_posix()
                files[rel] = sha256_file(path)
    return {
        "schema_version": "devharness.bio-snapshot/2",
        "file_count": len(files),
        "files": files,
        "snapshot_sha256": sha256_json(files),
    }
