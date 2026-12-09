# DevHarness V2 OCI Container Images

All Tier 2 exploratory Python workloads execute inside digest-pinned, non-root (`65534:65534`) OCI containers with `--network=none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, custom seccomp (`minimal-compute.json`), a kernel-enforced `/outputs` `tmpfs` quota, and `--tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m`.

> [!NOTE]
> `r-bioconductor` is currently disabled (`language="r"` fails closed) pending complete immutable SHA-256-pinned Bioconductor lockfiles built on a live container host.

## Image Lock ([`images.lock.json`](images.lock.json))

- `python-science` (`ghcr.io/vajraaaang/devharness-python-science:2.0.0`)

## Build Definition (`exploratory-science/`)

| File | Purpose |
| --- | --- |
| [`exploratory-science/Dockerfile`](exploratory-science/Dockerfile) | Multi-arch Python 3.13 OCI build running as non-root `65534:65534` with `/inputs` and `/outputs`. |
| [`exploratory-science/requirements.in`](exploratory-science/requirements.in) | Top-level exploratory scientific Python dependencies. |
| [`exploratory-science/python-amd64.lock`](exploratory-science/python-amd64.lock) | Hash-pinned `pip` lockfile for `linux/amd64`. |
| [`exploratory-science/python-arm64.lock`](exploratory-science/python-arm64.lock) | Hash-pinned `pip` lockfile for `linux/arm64`. |
| [`exploratory-science/verify_python.py`](exploratory-science/verify_python.py) | Build-time import and environment verification script. |

## Commands

```bash
# Inspect available Docker / rootless Podman engines
devharness runtime probe

# Build locally from digest-pinned multi-arch lockfiles (required while digest_status = local_build_required)
devharness runtime build --engine docker --image python-science
devharness runtime verify --engine docker --image python-science

# Once published with immutable @sha256 manifest digests, images can also be pulled:
# devharness runtime pull --engine docker --image python-science
```
