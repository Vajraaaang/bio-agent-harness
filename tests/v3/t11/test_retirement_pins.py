"""RET-08. Change actual files only in a disposable copy of the fixture host."""

import inspect
import json
import os
import shutil
import subprocess
import sys
import tomllib
from base64 import urlsafe_b64encode
from hashlib import sha256
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.metadata import distribution, version
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from devharness.bio.estimands.design import matrix
from devharness.bio.estimands.evidence import Evidence
from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends.expression import pins
from devharness.runtime.backends.expression.worker import STREAM

from ..custody.fixtures import CODEC
from .fixtures import case
from .test_worker import assert_family

ROOT = Path(__file__).resolve().parents[3]


def artifact(evidence: Evidence, key: str) -> Any:
    record = next(r for r in evidence.records if r.digest == key)
    digest = record.payload["content_sha256"]
    return json.loads(next(b for b in evidence.objects if sha256(b).hexdigest() == digest))


@pytest.mark.parametrize("method", list(Method))
def test_scientific_sources(method: Method) -> None:
    current = pins.pin(CODEC, method)
    assert pins.pin(CODEC, method) == current
    reg = current.registration
    assert reg.manifest.payload == reg.identity.payload | {"qualification_manifests": []}
    assert reg.identity.payload["method_version"] == "1"
    key = reg.identity.payload["implementation_digest"]
    impl = next(r.payload for r in reg.evidence.records if r.digest == key)
    sources = artifact(reg.evidence, impl["code"])
    bio = ROOT / "src/devharness/bio"
    helper = Path(inspect.getfile(vars(matrix)["design_matrix_diagnostics"])).resolve()
    assert helper == bio / "design.py"
    assert {
        "design.py",
        "storage.py",
        "kernels/nb_irls.py",
        "estimands/design/matrix.py",
        "estimands/family.py",
        "measurement_v3/verify.py",
        "methods/bulk/upstream.py",
        "methods/fisher/statistic.py",
        "methods/pseudobulk/membership.py",
    } <= dict(sources).keys()
    assert len(dict(sources)) == len(sources)
    for name, digest in sources:
        assert sha256((bio / name).read_bytes()).hexdigest() == digest


def test_installed_environment() -> None:
    current = pins.pin(CODEC, Method.FISHER)
    env = next(r.payload for r in current.evidence.records if r.digest == current.environment)
    lock, installed, upstream = artifact(current.evidence, env["lock"])
    raw = (ROOT / "uv.lock").read_bytes()
    assert sha256(raw).hexdigest() == lock == pins.LOCK
    expected = {p["name"]: p["version"] for p in tomllib.loads(raw.decode())["package"]}
    assert {
        "numpy",
        "scipy",
        "pyarrow",
        "h5py",
        "pydantic",
        "pydantic-core",
        "zarr",
        "pydeseq2",
        "scikit-learn",
        "pandas",
    } <= installed.keys()
    for name, observed in installed.items():
        assert observed == version(name) == expected[name]
    assert upstream == pins.UPSTREAM
    (library,) = env["libraries"]
    native = dict(artifact(current.evidence, library))
    # Check loaded linear algebra extensions independently of the distribution inventory.
    for package in ("numpy", "scipy"):
        loaded = [
            Path(filename)
            for name, module in tuple(sys.modules.items())
            if name.startswith(package + ".linalg.")
            and (filename := getattr(module, "__file__", None))
            and filename.endswith(tuple(EXTENSION_SUFFIXES))
        ]
        assert loaded
        for path in loaded:
            key = path.relative_to(path.parents[2]).as_posix()
            assert native[key] == sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("module", ["scipy.linalg._fblas", "numpy.linalg._umath_linalg"])
def test_missing_loaded_row(tmp_path: Path, module: str) -> None:
    package = module.split(".")[0]
    dist = distribution(package)
    record = dist.read_text("RECORD")
    assert record
    path = Path(str(sys.modules[module].__file__)).resolve(strict=True)
    key = path.relative_to(Path(str(dist.locate_file(""))).resolve()).as_posix()
    rows = record.splitlines(keepends=True)
    remaining = [row for row in rows if not row.startswith(key + ",")]
    assert len(remaining) == len(rows) - 1 and len(remaining) > 1
    original = pins.pin(CODEC, Method.LEGACY)
    sample = case(tmp_path)
    store = sample.live.host.store
    with (
        patch.object(dist, "read_text", return_value="".join(remaining)),
        patch.object(
            pins, "distribution", lambda name: dist if name == package else distribution(name)
        ),
    ):
        with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
            pins.pin(CODEC, Method.LEGACY)
        with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
            sample.run()
    assert store.domain_read(STREAM)[0] == 0
    assert pins.pin(CODEC, Method.LEGACY) == original
    assert_family(sample.run(), Method.LEGACY)
    assert store.domain_read(STREAM)[0] == 2


def test_loaded_outside_inventory(tmp_path: Path) -> None:
    original = pins.pin(CODEC, Method.FISHER)
    module = sys.modules["scipy.linalg._fblas"]
    external = tmp_path / Path(str(module.__file__)).name
    shutil.copyfile(str(module.__file__), external)
    with patch.object(module, "__file__", str(external)):
        with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
            pins.pin(CODEC, Method.FISHER)
    assert pins.pin(CODEC, Method.FISHER) == original


@pytest.mark.parametrize(
    "extra",
    [
        "r05fixture/sub/unloaded.so",
        "r05fixture.libs/libblas.so.3",
        "r05fixture/.dylibs/libblas.dylib",
    ],
)
def test_unloaded_binary(tmp_path: Path, extra: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    origin = tmp_path / "r05fixture/__init__.py"
    origin.parent.mkdir()
    origin.touch()
    metadata = tmp_path / "r05fixture-1.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: r05fixture\nVersion: 1\n")
    record = metadata / "RECORD"
    record.touch()
    expected: dict[str, str] = {}
    for key in ("r05fixture/main.so", extra):
        path = tmp_path / key
        path.parent.mkdir(exist_ok=True)
        data = key.encode()
        path.write_bytes(data)
        if expected:
            with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
                pins._native("r05fixture", origin)
        digest = sha256(data)
        value = urlsafe_b64encode(digest.digest()).decode().rstrip("=")
        with record.open("a") as file:
            file.write(f"{key},sha256={value},{len(data)}\n")
        expected[key] = digest.hexdigest()
        assert pins._native("r05fixture", origin) == expected


def test_import_independent_pins() -> None:
    controller = pins.pin(CODEC, Method.FISHER)
    worker = """
import sys
from tests.v3.t11.test_retirement_pins import CODEC, Method, pins
before = pins.pin(CODEC, Method.FISHER)
assert "numpy.linalg.lapack_lite" not in sys.modules
import numpy.linalg.lapack_lite
assert "numpy.linalg.lapack_lite" in sys.modules
after = pins.pin(CODEC, Method.FISHER)
assert before == after
print(after.environment, after.registration.identity.digest)
"""
    result = subprocess.check_output(
        [sys.executable, "-B", "-c", worker],
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (ROOT / "src", ROOT)))),
        text=True,
        timeout=90,
    )
    assert result.split() == [controller.environment, controller.registration.identity.digest]


def test_installed_wheel(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    shutil.copytree(
        ROOT / "src/devharness",
        site / "devharness",
        ignore=shutil.ignore_patterns("__pycache__", "studio_static", "studio_vendor"),
    )
    metadata = site / "devharness-2.0.0.dev0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: devharness\nVersion: 2.0.0.dev0\n")
    (metadata / "WHEEL").write_text("Wheel-Version: 1.0\n")
    key = "devharness/runtime/backends/expression/pins.py"
    data = (site / key).read_bytes()
    digest = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
    (metadata / "RECORD").write_text(f"{key},sha256={digest},{len(data)}\n")
    controller = pins.pin(CODEC, Method.FISHER)
    worker = """
from pathlib import Path
import pytest
from tests.v3.t11.test_retirement_pins import CODEC, Method, Refusal, pins
site = Path.cwd() / "site-packages"
assert Path(pins.__file__).is_relative_to(site)
assert not (Path.cwd() / "uv.lock").exists()
current = pins.pin(CODEC, Method.FISHER)
assert current == pins.pin(CODEC, Method.FISHER)
assert current.registration.manifest.payload["qualification_manifests"] == []
print(current.environment)
record = next(site.glob("devharness-*.dist-info/RECORD"))
record.write_text(record.read_text().replace("sha256=", "sha256=wrong"))
with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
    pins.pin(CODEC, Method.FISHER)
record.unlink()
with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
    pins.pin(CODEC, Method.FISHER)
"""
    result = subprocess.check_output(
        [sys.executable, "-B", "-c", worker],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (site, ROOT)))),
        text=True,
        timeout=90,
    )
    assert result.strip() != controller.environment


def exercise_binary(root: Path) -> None:
    """An isolated synthetic distribution. Its files are hashed, never loaded."""
    origin = root / "r05fixture/__init__.py"
    origin.parent.mkdir()
    origin.touch()
    directory = root / "r05fixture-1.dist-info"
    directory.mkdir()
    (directory / "METADATA").write_text("Name: r05fixture\nVersion: 1\n")
    record = directory / "RECORD"
    binary = origin.with_name("fixture.so")
    key = binary.relative_to(root).as_posix()
    for data in (b"original", b"modified"):
        binary.write_bytes(data)
        if record.exists():
            with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
                pins._native("r05fixture", origin)
        digest = sha256(data)
        encoded = urlsafe_b64encode(digest.digest()).decode().rstrip("=")
        record.write_text(f"{key},sha256={encoded},{len(data)}\n")
        assert pins._native("r05fixture", origin) == {key: digest.hexdigest()}
    record.write_text(record.read_text().replace(key, str(binary)))
    with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
        pins._native("r05fixture", origin)
    record.write_text("r05fixture/__init__.py,,0\n")
    with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
        pins._native("r05fixture", origin)


def exercise_copy(change: str) -> None:
    root = Path.cwd()
    src = root / "src/devharness"
    assert root != ROOT and Path(pins.__file__).resolve().is_relative_to(src)
    if change == "binary":
        exercise_binary(root)
        return
    original = pins.pin(CODEC, Method.LEGACY)
    sample = case(root / "store")
    lock = root / "uv.lock"
    if change in ("design", "admission"):
        if change == "design":
            path = src / "bio/design.py"
            before, after = b"raw_rank == values.shape[1]", b"raw_rank <= values.shape[1]"
        else:
            path = src / "runtime/storage/admission.py"
            before, after = b"sha256(evidence(binding))", b"sha256(b'other')"
        data = path.read_bytes()
        assert data.count(before) == 1
        path.write_bytes(data.replace(before, after))
        changed = pins.pin(CODEC, Method.LEGACY)
        assert changed.environment == original.environment
        old, new = original.registration.identity, changed.registration.identity
        assert old.digest != new.digest
        assert old.payload["implementation_digest"] != new.payload["implementation_digest"]
        assert (old.payload["adapter_digest"] != new.payload["adapter_digest"]) == (
            change == "design"
        )
        with pytest.raises(Refusal, match="^INVALID_PROCEDURE$"):
            sample.run()
        path.write_bytes(data)
    else:
        if change == "missing":
            lock.unlink()
        elif change == "drift":
            lock.write_bytes(lock.read_bytes() + b"\n")
        else:
            name = "pyarrow" if change == "version" else "numpy"
            ver = "0.0" if change == "version" else version(name)
            metadata = root / f"{name}-{ver}.dist-info"
            metadata.mkdir()
            (metadata / "METADATA").write_text(f"Name: {name}\nVersion: {ver}\n")
        with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
            sample.run()
        if change in ("missing", "drift"):
            shutil.copyfile(ROOT / "uv.lock", lock)
        else:
            shutil.rmtree(metadata)
    store = sample.live.host.store
    assert store.domain_read(STREAM)[0] == 0
    assert pins.pin(CODEC, Method.LEGACY) == original
    assert_family(sample.run(), Method.LEGACY)
    assert store.domain_read(STREAM)[0] == 2


@pytest.mark.parametrize(
    "change", ["design", "admission", "missing", "drift", "version", "native", "binary"]
)
def test_disposable_host(tmp_path: Path, change: str) -> None:
    shutil.copytree(
        ROOT / "src/devharness",
        tmp_path / "src/devharness",
        ignore=shutil.ignore_patterns("__pycache__", "studio_static", "studio_vendor"),
    )
    shutil.copyfile(ROOT / "uv.lock", tmp_path / "uv.lock")
    search = os.pathsep.join(map(str, (tmp_path / "src", ROOT)))
    subprocess.run(
        [sys.executable, "-B", "-m", "tests.v3.t11.test_retirement_pins", change],
        env=dict(os.environ, PYTHONPATH=search),
        cwd=tmp_path,
        check=True,
        timeout=90,
    )


if __name__ == "__main__":
    exercise_copy(sys.argv[1])
