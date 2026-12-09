# Layer 0: Custody & Epistemic State (`custody/`)

Foundational trust, persistence, and epistemic governance primitives. Imports no higher `devharness` layers (`bio`, `runtime`, `interfaces`).

| Module | Responsibility |
| --- | --- |
| [`canonical.py`](canonical.py) | Strict finite JSON (`allow_nan=False`), canonical serialization, SHA-256 helpers, and frozen Pydantic contract base models. |
| [`dag.py`](dag.py) | Content-addressed local SHA-256 `ExecutionDAG` with atomic `os.link` hard-link custody. |
| [`epistemic.py`](epistemic.py) | DB-derived epistemic state machine (`E0`–`E6`, `E_ABSTAIN`), branch management (`branch_manage`), dependency edges, and BFS transitive invalidation. |
| [`fs.py`](fs.py) | POSIX `dir_fd` / `O_NOFOLLOW` symlink-safe workspace file custody, atomic writes, and `flock` locking. |
| [`handoff.py`](handoff.py) | Ephemeral, single-use, 30-second origin-bound Studio bootstrap handoff codes. |
| [`ledger.py`](ledger.py) | Chained SHA-256 SQLite WAL ledger with immutability triggers, `clinical_release_allowed = 0` check, and structural exclusion of `L4`. |
| [`policy.py`](policy.py) | Immutable operator-created `.devharness-policy.json` (`public_only` vs `private_offline`, `clinical_release_allowed = False`). |
| [`trust.py`](trust.py) | Ed25519 key generation, trust-store management, detached payload signing, and dual-role (`author` + `reviewer`) approval verification. |
