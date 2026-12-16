# T13-01 · Public control evidence

[Contract and handoff](README.md) · [Expectations before implementation](PROTOCOL.md) · [Public records](../../../../../tests/v3/t13/p01/literal.json) · [Original T00 fixture](../../../../../tests/v3/t13/p01/t00.json) · [Refusal vectors](../../../../../tests/v3/t13/p01/adverse.json)

The focused local Python 3.13 run passed 126 tests with zero skips. These are software controls. The six allocated development opportunities are explicitly constructed abstentions with two unavailable features each, zero detections and no favorable inference. The precision checks remain unresolved, the mock roster lacks approval, and the assessment and charged closure are held. T11's real local public conformance call is separate. No locked evaluation, external replication, study, account service or clinical assessment was run. The final revision, full gates, hosted preview and pending independent reviews are recorded outside the frozen tree in the return packet.

## Reproduction

Use a clean offline development environment at the tested revision. All paths below are relative to the verified checkout via the absolute shell variable.

```bash
set -euo pipefail
export UV_OFFLINE=1
checkout="$(git rev-parse --show-toplevel)"
t="$checkout/tests/v3/t13/p01"
uv run --frozen python "$t/vectors.py" | cmp - "$t/literal.json"
uv run --frozen python "$t/vectors.py" --pre-open | cmp - "$t/pre_open.json"
uv run --frozen python "$t/adverse.py" | cmp - "$t/adverse.json"
node "$t/recheck.mjs"
uv run --frozen pytest "$t" -W error::RuntimeWarning
```

Use the union of t00.json and **one** scenario's objects. Decode each map value as UTF-8 bytes unless prefixed by `hex:`, which identifies literal binary bytes. Verify original type and hash before following any edge. The outer JSON transport is separate from the hashed inner bytes. For the observation verifier deliver only [the standalone cut](../../../../../tests/v3/t13/p01/pre_open.json). Its 189 identities comprise exactly 90 t00_pre_open and 99 pre_open entries. Withhold the rest of the transport. Add the 43 openings for Judgment, then final for Assessment, Closure and Hold using floor. The Node consumer separately inventories all original T00 examples on later reads. The aborted subobject replaces the entire scenario. It has one retained generation page, no intent, no debit, no assessment and a separately approved successor plan. It cannot be joined to the charged history. The two scenarios intentionally share a genesis and demonstrate divergent histories. The isolated opaque Hold shape in test_wire.py must fail graph validation.

The Python constructor uses standard-library arithmetic and a small canonical literal subset. Original T00 registration and environment inputs are frozen separately. The independent Node consumer reads only serialized data, uses ECMAScript canonical scalar spelling, validates the typed edges and reconstructs both commitment preimages, all four roots and every shard. It checks 189 byte identities before opening, 233 through Judgment, 270 in the final scenario and 124 in the aborted scenario. The literal Python tests load these same files without calling the constructor.

## Case ledger

For each row the positive and adverse fixture, expected refusal and actual assertion are in the named files. The full identity map and root rows are in literal.json. Adverse.json gives original keys, exact field replacements, SHA-256 of mutated raw bytes and expected codes. Test inputs stay disposable. Pure checks have zero external ledger, worker, witness, access, charge and publication effects. Each T11 integration control uses its own local disposable T01 store, a fresh software source signature, T06 admission and exactly two T11 deltas. It issues no scientific grant. No failure was deleted or retried for a favorable result.

| Cases | Boundary and observed outcome |
|---|---|
| A08, A03, Q24 | Scope and plan rejected substituted target kinds and changed generator, phase and N. Original Plan remained valid. Live native-closure measurement is deferred. |
| A32, Q09, Q34 | The six-cell plan retained three distinct slot targets, 21 ordered gates and delta 1/840. Reordering, wrong target or slot, added, duplicated or removed gates and deleting the powered .005 cell with a smaller K failed. Numerical power and inflation calculations belong to 02, 05 and 07. |
| A36, Q03, A01, A02, A12 | Aliased units, reused latent roots, missing, overlapping and substituted ranges failed. All six no-calls survived through the disabled assessment. Forcing CONFORMANT failed. |
| Q05, Q31, A06, A23, A24, A38 | A second alias, absent or pending floor, reset, refund or inconsistent closure failed. Both zero-generation and first-page aborts charged no invented debit, forfeited 1/40 and advanced to delta 1/1680. Actual writer races and independent deployment remain open. |
| Q19 | Import-free markers, independent constructor and production AST controls passed. Injected evaluator, tests, upward, private and dynamic imports were refused. |
| Q21, A07, A25 | Exact 1 MiB File, 384 KiB delta, 4,096 supplied objects and 16 MiB aggregate accepted at their respective boundaries. Extra bytes, forged descriptor, count, offset, missing target, duplicate key and cycle failed. |
| Q30, A26, A37 | Changing worker preserved the observation root and adjudication roots and changed history. Corrupted inventory, roots and shard caused zero calls to the opening reader. A valid original opened once. Rebound hidden evidence failed. No secrecy or side-channel claim follows. |
| Q33, A04, A28, S02 | The original public eight-pair T11 capture returned five rows, first p=1/256 and Holm=5/256. The same bytes failed promotion. Missing journal, substituted proof, counts, design or archive and moved or omitted detached paths were rejected. |

Inherited design, selection, interruption, revocation and access controls A11, A15–A17, A27 and A30 are exercised through the unmodified predecessor suites where available. No additional runner, deployment, policy trajectory, endorsement or method qualification is claimed. D01–D09, estimator, adaptive, biological and external qualification remain unevaluated. T14 receives the disabled disposition only.

## Corrective verification

The primary thread and independent architectural and statistical reviewers required changes at `17f360b699b2972bf7887159618a32426b8f8094`. That revision is superseded. Review corrections retain the approved 14 envelope and nine inline inventories. The development subformats and preimages changed before acceptance. Reject the superseded table and fixture bytes. No upstream wire or authorization changed.

- [Review regressions](../../../../../tests/v3/t13/p01/test_review.py) cover inconsistent census rows, rehashed cancellation and generation changes, unrecorded issuance, late retention, charged closures with and without a seal, contradictory floors, shared mask and integer bytes, exact signed values, separate planning rates, declaration versus opening, discovery overlap, exhausted ceilings and impossible displayed limits. The five primary counterexamples originally accepted now yield three INPUT_MISMATCH and two UNKNOWN_HISTORY refusals.
- [Original capture controls](../../../../../tests/v3/t13/p01/test_capture.py) preserve the eight-pair positive case. A separate nine-pair two-feature .005 first-cell fixture runs the original T11 public worker once per control. One COMPLETED row and five explicit software abstentions reconcile through seal, assessment and disabled Hold. A different physical arm assignment with identical counts seals but contradicts the hidden mask at adjudication. A signed f64 source substitution fails against u64. Reused subject, changed design, original revision, assignment, implementation, units, exposure and layer are challenged. These public fixtures give no scientific qualification.
- The first full gate caught an ambiguous test-module import. The corrected independent AST controls have no cross-root import. The initial private logging wrapper also changed the test subprocess file mode. The two V2 failures reproduced at mask 077 and both passed at the original 022. Directory permissions keep logs private without changing test permissions. No gate or V2 test was weakened.

The second reviews at `b8824000dc8887e2d8e822ad909af8436efb48eb` confirmed the first corrections and identified four further gaps. The full gates passed on that superseded SHA but it exposed the schedule through the mandatory verification inputs. The next revision separates the full custodian freeze from a restricted pre-opening packet, binds admission-only failures to the ordered roster, verifies retry and winner timing, and rejects alternative encodings with identical expanded laws. The first restricted run uncovered an Approval edge to Plan. That occurrence now checks the retained Plan digest. The [standalone verification test](../../../../../tests/v3/t13/p01/test_projection.py) needs no hidden records. The live nine-pair tests now use this same restricted opening boundary. Both [superseded scope examples](../../../../../tests/v3/t13/p01/superseded.json) retain valid original hashes but fail current File identity validation. The new candidate requires fresh reviews.

The third reviews at `b034e50624666e5275a4e41dbb305d1c1ff6b3cd` confirmed the prior remedies and required historical-cut restoration, tighter chronology and keyed alignment. Its gates passed but publication stayed on hold. The [multi-attempt controls](../../../../../tests/v3/t13/p01/test_history.py) cover a capture followed by abstentions, the reverse order, and two genuine captures with T11 journal revisions 1–4 in one disposable store. They challenge missing, duplicate, shadowed, reordered and substituted subjects, actors, closure IDs and delta bytes. Additional controls separately alter row and column positions under reordered enrollment, put a T11 operation after the proposed winner, and move a refusal beyond a winner or unfinished closure. Equal timestamps remain admissible where the journal establishes order. These corrections preserve the full table and all previously frozen literal bytes.

## Identity and intervention record

| Artifact | SHA-256 |
|---|---|
| PROTOCOL.md | `9de01348ab7836f54ea5dfd9e32944c2a43fc5679a3f9e77f375e4315a331cb5` |
| formats.json including LF | `625e2150f4aa6cd38e4ea59f163275d87331f6b9c4f7d8befd9b7993694d826f` |
| detached-eight.json | `846192fccdc59485f90c184d7b3fd38d9f1c3ef55a4ce2a4431327b7b3f5469d` |
| t00.json | `6ffd4fa26f7db88ce6180cf799b08c7de1550b1ebb70060fef7c2bc38f156266` |
| literal.json | `fff24a1fb3391eccbbc8ba1ddebbf11d17bc524d751292c3dc067f5db47b83c6` |
| adverse.json | `7e5a0b1d234ffa3f7a66acb0bf0a28bb809e590f6c080f2f12f518586996945d` |
| pre_open.json | `ebea718ddbfe0fdb20df8f3ec00b32bc02ddc6d24836900369cdb96fcced3487` |
| superseded.json | `00607bb2c7893e0633a6bb6e1c3e6b496dca794bd8a328e092d6b82a083459b5` |
| Inventory root | `aee4a52f4d3eb8da841d9e82bc18766fc5bc80a21af8b0958522e45b60ed760c` |
| Observation root | `91ec085822d9e60ea2d55a1072d0edaaf7a8337f08a08674e076c8f0112c93f1` |
| History root | `10271fc20ef3d268ee1fc4e73e8629e1e9cff84a84972be28a486494fa0e845d` |
| Adjudication root | `e53ba86b9ea742c5ad6ec0c8b4f47cbf5ec586968ce904d375424b7158d79af4` |

The literal digest control passed before implementation while the missing decoder failed. The first T11 probe refused a nonphysical temporary path. Resolving it to the physical directory succeeded without changing the guard. Strict typing caught a swapped method and arms argument. An early export omitted initial records already in the in-memory constructor. The corrected literal consumer verifies the transport itself and separates both histories. The independent ECMAScript reader first confused T00 Definition with the development File role. It now dispatches on the envelope identity. Failed attempts and final gate outputs remain in private local logs. Independent architectural and statistical review are required separately.
