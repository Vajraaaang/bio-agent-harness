# DevHarness V2 OCI Container Images

All Tier 2 exploratory Python and R/Bioconductor workloads execute inside digest-pinned,
non-root (`65534:65534`) OCI containers with `--network=none`, `--read-only`, `--cap-drop=ALL`,
`--security-opt=no-new-privileges:true`, custom seccomp (`minimal-compute.json`), and a
kernel-enforced `/outputs` `tmpfs` quota.

## Image Lock (`containers/images.lock.json`)

- `python-science` (`ghcr.io/vajraaaang/devharness-python-science:2.0.0`)
- `r-bioconductor` (`ghcr.io/vajraaaang/devharness-r-bioconductor:2.0.0`)

## Commands

```bash
# Inspect available Docker / rootless Podman / Apptainer engines
devharness runtime probe

# Pull digest-pinned images
devharness runtime pull --engine docker --image python-science
devharness runtime pull --engine docker --image r-bioconductor

# Or rebuild locally from digest-pinned multi-arch lockfiles
devharness runtime build --engine docker --image python-science
devharness runtime verify --engine docker --image python-science
```
