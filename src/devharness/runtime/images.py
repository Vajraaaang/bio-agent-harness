"""OCI engine discovery and digest-pinned image pull/build/verification."""

from __future__ import annotations

import platform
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
DEFAULT_IMAGES_LOCK = Path(__file__).resolve().parent / "images.lock.json"


class PlatformImageLock(FrozenContract):
    """Per-architecture reproducible lockfile binding for a container image."""

    lockfile: NonemptyText
    lockfile_sha256: Digest


class ImageSpec(FrozenContract):
    """OCI image specification with honest digest vs local-build status (no fake digests)."""

    image_name: NonemptyText
    repository: NonemptyText
    tag: NonemptyText
    digest: OciDigest | None = None
    digest_status: Literal["local_build_required", "published_manifest"] = "local_build_required"
    dockerfile: NonemptyText
    platforms: dict[str, PlatformImageLock]
    interpreter: NonemptyText
    non_root_uid: int = 65534
    non_root_gid: int = 65534

    @property
    def pinned_ref(self) -> str:
        """Return immutable @sha256 reference when published, or explicit local repo:tag."""
        if self.digest is not None:
            return f"{self.repository}@{self.digest}"
        return f"{self.repository}:{self.tag}"

    @property
    def is_digest_pinned(self) -> bool:
        """True iff this image specifies a real published registry manifest digest."""
        return self.digest is not None and self.digest_status == "published_manifest"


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
                digest=None,
                digest_status="local_build_required",
                dockerfile="containers/exploratory-science/Dockerfile",
                platforms={
                    "linux/amd64": PlatformImageLock(
                        lockfile="containers/exploratory-science/python-amd64.lock",
                        lockfile_sha256=(
                            "4b679aabafc7639ab0b192970e90583e185f614bff9e81b52a6b5c43569d7ed6"
                        ),
                    ),
                    "linux/arm64": PlatformImageLock(
                        lockfile="containers/exploratory-science/python-arm64.lock",
                        lockfile_sha256=(
                            "de502a87ba17a5e5351ed6cb0d65c3e4685e5d7f97c6b6d1360d41ec40f916c3"
                        ),
                    ),
                },
                interpreter="python3",
            ),
            "r-bioconductor": ImageSpec(
                image_name="r-bioconductor",
                repository="ghcr.io/vajraaaang/devharness-r-bioconductor",
                tag="2.0.0",
                digest=None,
                digest_status="local_build_required",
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
    if not image.is_digest_pinned:
        raise RuntimeError(
            f"Image {image.image_name!r} has digest_status={image.digest_status!r}; "
            "run 'devharness runtime build' locally instead of pulling unpinned manifest"
        )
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
    platform_target: str | None = None,
) -> str:
    """Reproducibly build a digest-locked OCI image from its repo Dockerfile."""
    if engine == "apptainer":
        raise RuntimeError("Apptainer pulls OCI images; build with docker or podman")
    dockerfile = (repo_root / image.dockerfile).resolve()
    context = dockerfile.parent
    local_tag = f"{image.repository}:{image.tag}"
    arch_raw = (
        platform_target.split("/")[-1]
        if platform_target
        else ("arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "amd64")
    )
    cmd = [
        binary,
        "build",
        "--no-cache",
        "--build-arg",
        f"TARGETARCH={arch_raw}",
        "-f",
        str(dockerfile),
        "-t",
        local_tag,
    ]
    if platform_target:
        cmd.extend(["--platform", platform_target])
    cmd.append(str(context))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to build {local_tag}: {proc.stderr.strip()[:300]}")
    return local_tag


def verify_image(engine: EngineKind, binary: str, image: ImageSpec) -> dict[str, str]:
    """Verify locally cached OCI image (published RepoDigest when pinned, else local image Id)."""
    if engine == "apptainer":
        raise RuntimeError("Apptainer verification disabled until pre-start inspect parity")
    ref = image.pinned_ref
    proc = subprocess.run(
        [binary, "image", "inspect", ref],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Image {ref} unavailable in {engine}: {proc.stderr.strip()[:240]}")
    parsed = parse_strict_json(proc.stdout)
    if not isinstance(parsed, list) or not parsed:
        raise RuntimeError(f"Unexpected {engine} image inspect payload")
    record = parsed[0]
    image_id = str(record.get("Id", ""))
    repo_digests = [str(d) for d in (record.get("RepoDigests") or [])]
    if image.is_digest_pinned and ref not in repo_digests:
        raise RuntimeError(f"Image RepoDigests {repo_digests} do not match pinned {ref}")
    return {"engine": engine, "pinned_ref": ref, "image_id": image_id}
