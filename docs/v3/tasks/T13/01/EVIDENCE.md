# T13-01 · Public control evidence

[Contract and handoff](README.md) · [Expectations before implementation](PROTOCOL.md) · [Public records](../../../../../tests/v3/t13/p01/literal.json) · [Original T00 fixture](../../../../../tests/v3/t13/p01/t00.json) · [Refusal vectors](../../../../../tests/v3/t13/p01/adverse.json)

The focused local Python 3.13 run passed 74 tests with zero skips. These are software controls. The six allocated development opportunities are explicitly constructed abstentions with two unavailable features each, zero detections and no favorable inference. The precision checks remain unresolved, the mock roster lacks approval, and the assessment and charged closure are held. T11's real local public conformance call is separate. No locked evaluation, external replication, study, account service or clinical assessment was run. The final revision, full gates, hosted preview and pending independent reviews are recorded outside the frozen tree in the return packet.

## Reproduction

Use a clean offline development environment at the tested revision. All paths below are relative to the verified checkout via the absolute shell variable.

```bash
set -euo pipefail
export UV_OFFLINE=1
checkout="$(git rev-parse --show-toplevel)"
t="$checkout/tests/v3/t13/p01"
uv run --frozen python "$t/vectors.py" | cmp - "$t/literal.json"
uv run --frozen python "$t/adverse.py" | cmp - "$t/adverse.json"
node "$t/recheck.mjs"
uv run --frozen pytest "$t" -W error::RuntimeWarning
```

Use the union of t00.json and **one** scenario's objects. Decode each map value as UTF-8 bytes unless prefixed by `hex:`, which identifies literal binary bytes. Verify original type and hash before following any edge. The outer JSON transport is separate from the hashed inner bytes. Select the initial scenario's pre_open list and seal_floor for the sealed graph, then add openings for Judgment, then final for Assessment, Closure and Hold using floor. The aborted subobject replaces the entire scenario. It has one retained generation page, no intent, no debit, no assessment and a separately approved successor plan. It cannot be joined to the charged history. The two scenarios intentionally share a genesis and demonstrate divergent histories. The isolated opaque Hold shape in test_wire.py must fail graph validation.

The Python constructor uses standard-library arithmetic and a small canonical literal subset. Original T00 registration and environment inputs are frozen separately. The independent Node consumer reads only serialized data, uses ECMAScript canonical scalar spelling, validates the typed edges and reconstructs both commitment preimages, all four roots and every shard. It checks 194 byte identities before opening, 225 through Judgment, 261 in the final scenario and 124 in the aborted scenario. The literal Python tests load these same files without calling the constructor.

## Case ledger

For each row the positive and adverse fixture, expected refusal and actual assertion are in the named files. The full identity map and root rows are in literal.json. Adverse.json gives original keys, exact field replacements, SHA-256 of mutated raw bytes and expected codes. Test inputs stay disposable. Pure checks have zero external ledger, worker, witness, access, charge and publication effects. The T11 integration uses a local disposable T01 store, a fresh software source signature, T06 admission and exactly two T11 deltas. It issues no scientific grant. No failure was deleted or retried for a favorable result.

| Cases | Boundary and observed outcome |
|---|---|
| A08, A03, Q24 | Scope and plan rejected substituted target kinds and changed generator, phase and N. Original Plan remained valid. Live native-closure measurement is deferred. |
| A32, Q09, Q34 | The six-cell plan retained three distinct slot targets, 21 ordered gates and delta 1/840. Reordering, wrong target or slot, added, duplicated or removed gates and deleting the powered .005 cell with a smaller K failed. Numerical power and inflation calculations belong to 02, 05 and 07. |
| A36, Q03, A01, A02, A12 | Aliased units, reused latent roots, missing, overlapping and substituted ranges failed. All six no-calls survived through the disabled assessment. Forcing CONFORMANT failed. |
| Q05, Q31, A06, A23, A24, A38 | A second alias, absent or pending floor, reset, refund or inconsistent closure failed. Both zero-generation and first-page aborts charged no invented debit, forfeited 1/40 and advanced to delta 1/1680. Actual writer races and independent deployment remain open. |
| Q19 | Import-free markers, independent constructor and production AST controls passed. Injected evaluator, tests, upward, private and dynamic imports were refused. |
| Q21, A07, A25 | Exact 1 MiB File, 384 KiB delta, 4,096 supplied objects and 16 MiB aggregate accepted at their respective boundaries. Extra bytes, forged descriptor, count, offset, missing target, duplicate key and cycle failed. |
| Q30, A26, A37 | Changing worker preserved the observation root and changed history. Corrupted inventory, roots and shard caused zero calls to the opening reader. A valid original opened once. Rebound hidden evidence failed. No secrecy or side-channel claim follows. |
| Q33, A04, A28, S02 | The original public eight-pair T11 capture returned five rows, first p=1/256 and Holm=5/256. The same bytes failed promotion. Missing journal, substituted proof, counts, design or archive and moved or omitted detached paths were rejected. |

Inherited design, selection, interruption, revocation and access controls A11, A15–A17, A27 and A30 are exercised through the unmodified predecessor suites where available. No additional runner, deployment, policy trajectory, endorsement or method qualification is claimed. D01–D09, estimator, adaptive, biological and external qualification remain unevaluated. T14 receives the disabled disposition only.

## Identity and intervention record

| Artifact | SHA-256 |
|---|---|
| PROTOCOL.md | `9de01348ab7836f54ea5dfd9e32944c2a43fc5679a3f9e77f375e4315a331cb5` |
| formats.json including LF | `86143afbd1c19c034b3a1b126ccff816bbd4083cc671dc143d47148484c0d1fb` |
| detached-eight.json | `846192fccdc59485f90c184d7b3fd38d9f1c3ef55a4ce2a4431327b7b3f5469d` |
| t00.json | `6ffd4fa26f7db88ce6180cf799b08c7de1550b1ebb70060fef7c2bc38f156266` |
| literal.json | `b3c3c23504b24921c9902cbd1ff02dca4e1d46511cf943f72c5086030d491347` |
| adverse.json | `b559e84274a101d763c38fbe7f1cd8177548070958687a5fe6256a286703fd6c` |
| Inventory root | `015286a38f8b272af4c1ad1224d813caeec00f154b1f60c767c391193b292684` |
| Observation root | `a96f5b8f90035001e040f55399953ff9a9498015a4253c5ae9610e1b06aa9ed7` |
| History root | `e23e9d3c0db94c7e1d64e98f0d69576878a542a24488d7effaa00e91a3051307` |
| Adjudication root | `6006527cd20efe04e22499ba00252193cab0865d58d8b7d188d5a37429011f4c` |

The literal digest control passed before implementation while the missing decoder failed. The first T11 probe refused a nonphysical temporary path. Resolving it to the physical directory succeeded without changing the guard. Strict typing caught a swapped method and arms argument. An early export omitted initial records already in the in-memory constructor. The corrected literal consumer verifies the transport itself and separates both histories. The independent ECMAScript reader first confused T00 Definition with the development File role. It now dispatches on the envelope identity. Failed attempts and final gate outputs remain in private local logs. Independent architectural and statistical review are required separately.
