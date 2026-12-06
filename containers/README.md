# DevHarness V2 OCI Container Images

All Tier 2 exploratory Python workloads execute inside digest-pinned, non-root (`65534:65534`) OCI containers with `--network=none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, custom seccomp (`minimal-compute.json`), a kernel-enforced `/outputs` `tmpfs` quota, and `--tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m`.

> [!NOTE]
> `r-bioconductor` is currently disabled (`language="r"` fails closed) pending complete immutable SHA-256-pinned Bioconductor lockfiles built on a live container host.

## Image Lock (`containers/images.lock.json`)

- `python-science` (`ghcr.io/vajraaaang/devharness-python-science:2.0.0`)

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
