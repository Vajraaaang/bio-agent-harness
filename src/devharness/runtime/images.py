"""OCI engine discovery and digest-pinned image pull/build/verification."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from devharness.custody.canonical import (
    Digest,
    FrozenContract,
    NonemptyText,
    parse_strict_json,
    sha256_file,
)

EngineKind = Literal["docker", "podman", "apptainer"]
OciDigest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
DEFAULT_IMAGES_LOCK = Path(__file__).resolve().parents[3] / "containers" / "images.lock.json"


class PlatformImageLock(FrozenContract):
    """Per-architecture reproducible lockfile binding for a container image."""

    lockfile: NonemptyText
    lockfile_sha256: Digest


class ImageSpec(FrozenContract):
    """Digest-pinned OCI image specification (zero unbuildable local config SHAs)."""

    image_name: NonemptyText
    repository: NonemptyText
    tag: NonemptyText
    digest: OciDigest
    dockerfile: NonemptyText
    platforms: dict[str, PlatformImageLock]
    interpreter: NonemptyText
    non_root_uid: int = 65534
    non_root_gid: int = 65534

    @property
    def pinned_ref(self) -> str:
        """Return immutable OCI repository@sha256:... reference."""
        return f"{self.repository}@{self.digest}"


class ImagesLock(FrozenContract):
    """Repository image lock manifest (`containers/images.lock.json`)."""

    schema_version: Literal["devharness.images/2"] = "devharness.images/2"
    clinical_release_allowed: Literal[False] = False
    images: dict[str, ImageSpec]


class EngineProbe(FrozenContract):
    """Availability status of an OCI container runtime on the local host."""

    engine: EngineKind
    binary_path: str | None
    ready: bool
    rootless: bool
    detail: str


def _default_images_lock_data() -> ImagesLock:
    return ImagesLock(
        images={
            "python-science": ImageSpec(
                image_name="python-science",
                repository="ghcr.io/vajraaaang/devharness-python-science",
                tag="2.0.0",
                digest="sha256:4a66b4c2fffc074f7731e98206e3bfd5981d36b59aa136ec6fb2a154ec2ea270",
                dockerfile="containers/exploratory-science/Dockerfile",
                platforms={
                    "linux/amd64": PlatformImageLock(
                        lockfile="containers/exploratory-science/python-amd64.lock",
                        lockfile_sha256=(
                            "bc87ccce907c5328840446a776656958f02cc45bf9c8a18d77e43c785d90a767"
                        ),
                    ),
                    "linux/arm64": PlatformImageLock(
                        lockfile="containers/exploratory-science/python-arm64.lock",
                        lockfile_sha256=(
                            "e62b7c7a4094e916dc35d0df05aabba171a44f51569d173e3f4e4443020e0db7"
                        ),
                    ),
                },
                interpreter="python3",
            ),
            "r-bioconductor": ImageSpec(
                image_name="r-bioconductor",
                repository="ghcr.io/vajraaaang/devharness-r-bioconductor",
                tag="2.0.0",
                digest="sha256:9b7b0e2e3d06d0c0d39f49f6ad5eb243f5f65c4fa168b7cc26e81a50681f384d",
                dockerfile="containers/exploratory-science/Dockerfile.r",
                platforms={
                    "linux/amd64": PlatformImageLock(
                        lockfile="containers/exploratory-science/r-science-amd64.lock.json",
                        lockfile_sha256=(
                            "53dc30c46ebbb726ad1153a77a7037aa11702de525101a5cae32fd8af1c52bc3"
                        ),
                    ),
                    "linux/arm64": PlatformImageLock(
                        lockfile="containers/exploratory-science/r-science-arm64.lock.json",
                        lockfile_sha256=(
                            "aa318a23ced77057970f725bea472e65a16caea99a24b9644299bdbf74bf8c2c"
                        ),
                    ),
                },
                interpreter="Rscript",
            ),
        }
    )


def load_images_lock(lock_path: Path = DEFAULT_IMAGES_LOCK) -> ImagesLock:
    """Load and validate digest-pinned image lock metadata."""
    if not lock_path.exists():
        return _default_images_lock_data()
    data = parse_strict_json(lock_path.read_bytes())
    return ImagesLock.model_validate(data)


def probe_engines() -> list[EngineProbe]:
    """Probe Docker, rootless Podman, and Apptainer readiness without failing."""
    probes: list[EngineProbe] = []
    for engine in ("docker", "podman", "apptainer"):
        kind: EngineKind = engine
        binary = shutil.which(engine)
        if binary is None:
            probes.append(
                EngineProbe(
                    engine=kind,
                    binary_path=None,
                    ready=False,
                    rootless=(kind != "docker"),
                    detail=f"{engine} binary not found on PATH",
                )
            )
            continue
        cmd = [binary, "info"] if kind in {"docker", "podman"} else [binary, "--version"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            probes.append(
                EngineProbe(
                    engine=kind,
                    binary_path=binary,
                    ready=False,
                    rootless=(kind != "docker"),
                    detail=f"{engine} probe failed: {exc}",
                )
            )
            continue
        rootless = True if kind == "apptainer" else ("rootless: true" in proc.stdout.lower())
        detail = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else proc.stderr.strip()
        probes.append(
            EngineProbe(
                engine=kind,
                binary_path=binary,
                ready=proc.returncode == 0,
                rootless=rootless or (kind == "podman"),
                detail=detail[:240] or ("ready" if proc.returncode == 0 else "daemon unavailable"),
            )
        )
    return probes


def verify_lockfile_hashes(repo_root: Path, lock: ImagesLock | None = None) -> dict[str, bool]:
    """Verify on-disk Dockerfile/lockfiles referenced by images.lock.json match digests."""
    resolved = lock or load_images_lock()
    results: dict[str, bool] = {}
    for name, spec in resolved.images.items():
        for plat, plock in spec.platforms.items():
            path = (repo_root / plock.lockfile).resolve()
            if not path.exists():
                results[f"{name}:{plat}"] = False
            else:
                results[f"{name}:{plat}"] = sha256_file(path) == plock.lockfile_sha256
    return results


def pull_image(engine: EngineKind, binary: str, image: ImageSpec) -> str:
    """Pull a digest-pinned OCI image from its immutable repository@sha256 reference."""
    ref = image.pinned_ref
    if engine in {"docker", "podman"}:
        cmd = [binary, "pull", ref]
    else:
        cmd = [binary, "pull", f"docker://{ref}"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to pull {ref} via {engine}: {proc.stderr.strip()[:300]}")
    return ref


def build_image(
    engine: EngineKind,
    binary: str,
    image: ImageSpec,
    *,
    repo_root: Path,
    platform: str | None = None,
) -> str:
    """Reproducibly build a digest-locked OCI image from its repo Dockerfile."""
    if engine == "apptainer":
        raise RuntimeError("Apptainer pulls OCI images; build with docker or podman")
    dockerfile = (repo_root / image.dockerfile).resolve()
    context = dockerfile.parent
    local_tag = f"{image.repository}:{image.tag}"
    cmd = [binary, "build", "--no-cache", "-f", str(dockerfile), "-t", local_tag]
    if platform:
        cmd.extend(["--platform", platform])
    cmd.append(str(context))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to build {local_tag}: {proc.stderr.strip()[:300]}")
    return local_tag


def verify_image(engine: EngineKind, binary: str, image: ImageSpec) -> dict[str, str]:
    """Verify the locally cached OCI image matches the pinned digest in images.lock.json."""
    if engine == "apptainer":
        raise RuntimeError("Apptainer digest verification operates on SIF image pull")
    ref = image.pinned_ref
    proc = subprocess.run(
        [binary, "image", "inspect", ref],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Pinned image {ref} unavailable in {engine}: {proc.stderr.strip()[:240]}"
        )
    parsed = parse_strict_json(proc.stdout)
    if not isinstance(parsed, list) or not parsed:
        raise RuntimeError(f"Unexpected {engine} image inspect payload")
    record = parsed[0]
    image_id = str(record.get("Id", ""))
    repo_digests = [str(d) for d in (record.get("RepoDigests") or [])]
    if ref not in repo_digests:
        raise RuntimeError(f"Image RepoDigests {repo_digests} do not match pinned {ref}")
    return {"engine": engine, "pinned_ref": ref, "image_id": image_id}
