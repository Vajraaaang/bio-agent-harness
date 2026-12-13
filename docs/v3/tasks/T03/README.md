# T03 domain authority

[Assignment](../../handoffs/T03.md) · [Threat model](../../decisions/threat-model.md) · [T01](../T01/README.md) · [Gates](../../WORKFLOW.md)

## Integration

The host supplies a single canonical root, original Codec context, authenticated coordinator, trusted clock, active signer registry, exact operation and digest decisions, and independent ProofPort. The runtime authority policy Port implements T01 Authority. Only a trusted service can call this port. A Principal describes an authenticated host identity. Never deserialize it from a request. Keep separate domain registrations, processes, keys, roots and caches for each mode. Only the local console, isolated worker and coordinator service pairs exist. No protected status endpoint, preview, export, agent access or external execution route exists here. No private data is used in the tests.

FixtureDomain.bind requires the T02 structural domain_read and domain_compare_exchange methods on the same Store. Namespace is `authority`. Its absence on the T01 base yields UNKNOWN_VERSION. The test adapter instead stores disposable snapshots as immutable staged bytes indexed by T01 holds on the same WAL. Its special expiry and external file lock emulate the port only in tests. Never use that adapter for deployment. Combined T02 replay and authorization checks remain an integration gate.

The authority.fixture/1 snapshot holds one frozen program and one ordered slot. It accepts only software_fixture partitions. Registration requires the curator's exhaustive unit, relatedness and source closures, known prior history, a clean exposure root, exact plan, family, recipient, invocation, law, opening commitment and versions. The operator decision covers the complete frozen registry. A second registration cannot replenish the allocation. The fixture exercises accounting under these premises. T08 owns scientific eligibility, legal assignment reconstruction, complete blind lineage and approval of a real plan. No fixture qualifies any of them. Confirmation remains unavailable. Clinical release stays false.

Each bounded snapshot is at most 384 KiB. The disclosure list is capped at 512 attempts. Exhaustion denies further delivery. Domain revision and retained SHA-256 must match. An unrelated journal advance invokes T01 replay at the retained cut. A changed exposure or witness outside this protocol blocks further use. A missing snapshot, unknown retention after a failed compare-and-set or interrupted exposure recording requires operator reconciliation. Never synthesize a new floor. Keep the domain serialized through the first-byte callback. The sink must implement immediate local delivery without reentry. T01 records potential exposure before the domain update. No bytes are released across a gap between those transactions.

The external witness port requires authenticated monotonic append, authoritative negative lookup, exact ID recovery, a trusted head and an independently retained floor even for unanchored tails. The test parent retains these in memory across writer death. No file or process in this checkout provides independent production protection. Test spend receipts commit the T01 event and execution cut plus a distinct fixture budget root. T01 does not project these into its publication anchor chain. The spend and anchored exploratory disclosure trials run on separate disposable domains. They cannot be composed to release a protected result. No real witness, protected mount, adaptive retry, deployment isolation or timing-channel assurance has been qualified.

## Evidence map

Run `uv run --frozen pytest tests/v3/t03 -W error::RuntimeWarning` and the common gates. All cases below are software fixtures. Scientific qualification and deployment remain NOT_EVALUATED.

| Case | Tests and expected observation |
|---|---|
| A23 | test_crash and test_domain kill or interrupt seven boundaries. The parent retains one append. Pending, revoked or consumed access cannot run a verifier again. |
| A24 | test_a24_alias and test_a24_race reject overlapping closures, cloned locations, replacement registration and competing intents across reopened handles. |
| A26 | test_delivery publishes and anchors through T01 proofs. It checks audience, canary refusal, loss at first byte, revocation, expiry, immutable retries and fresh exposure. |
| A37 | test_a37 and test_protected_object check fresh secrets, enumerable candidates, substitution and restricted opening. |
| A38 | test_a38_fork, test_a38_rollback, test_a38_missing_disclosure and test_interleaved_hold contrast contradictions and restored backups with valid unrelated progress. |
| S01 | test_s01 and test_s01_channels check private mode, principal and route isolation. Host enforcement and later transport integrations remain open. |
| S02 | test_s02, test_mutated_family and test_denied_confirmation check role substitution, literal false, frozen scope and disabled promotion. T00 and architecture tests cover the shared schema boundary. |

## Publication exclusion and interleaving

T02 must enforce both directions of witness exclusion under the shared WAL writer. An initial `authority` compare-and-exchange must refuse while a publication anchor is pending. A fresh publication must refuse after fixture enrollment. A separate reader check cannot establish this property. The T03 port propagates the writer's refusal with no fallback. The combined writer test belongs to integration.

The journal compares the protected roots before and after each save and after floor retention. The sole permitted exposure advance is the exact potential successor rooted in the prior floor. The spend request retains the original approved event, execution, exposure and witness cut. A failed floor update leaves the domain blocked. The independent witness keeps any existing spend. See test_interleaving for competing T01 observations during enrollment, spend, access and release, interruption after the local write, port denial, and witness key revocation before release, at potential disclosure and on retry.

All witness operations complete before the last local admission checks. Store.observation_boundary serializes those checks and the synchronous fixture handoff with Store.observe across handles. The host must supply bounded, non-reentrant local callbacks. No witness operation, external transfer or SQLite writer is held across verifier or sink entry. An expiry, revocation or competing disclosure during the last witness call leaves the prior potential exposure or consumption in force.
