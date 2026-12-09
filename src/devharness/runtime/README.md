# Layer 2: Hardened Execution & Daemon (`runtime/`)

OCI-only exploratory container execution, frozen-plan dispatch, background job supervision, and mutually exclusive workspace locking. Imports only `custody` and `bio`.

| File | Responsibility |
| --- | --- |
| [`daemon.py`](daemon.py) | Mutually exclusive workspace mode daemon (`flock` lock, stdin startup secrets, Ed25519 approvals). |
| [`executor.py`](executor.py) | Unified Tier 1 curated & Tier 2 OCI exploratory `RuntimeExecutor` with multistep DAG parent chaining, `/inputs/manifest.json` staging, and mandatory SHA-256 receipts. |
| [`guest_launch.py`](guest_launch.py) | Guest-side confine-and-execute launcher baked into OCI runs to isolate filesystem execution inside the pinned image. |
| [`images.py`](images.py) & [`images.lock.json`](images.lock.json) | Docker/Podman engine discovery and digest-pinned image pull, local build, and verification. |
| [`oci.py`](oci.py) & `seccomp/minimal-compute.json` | Fail-closed OCI runner (`--network=none`, `--read-only`, `--cap-drop=ALL`, custom `SCMP_ACT_ERRNO` seccomp, `/outputs` `tmpfs` quota, UID/GID `65534:65534`, live pre-start `inspect` verification). |
| [`supervisor.py`](supervisor.py) | Background `JobSupervisor` supporting foreground/background execution, cancellation, and SSE status events. |
