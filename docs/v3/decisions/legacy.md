# T00 decision · Preserve V2 identity scope

Revision 1 of the [catalog](../../../contracts/v3/catalog.json) preserves the keys in
[the V2 ledger](../../../src/devharness/custody/ledger.py#L39-L248).
Custody verifies the map against an independently inventoried, quiescent source under
[the migration rules](../MIGRATION.md#20-non-destructive-migration). T00 defines
the wire contract. The forensic reader, recovery tests and activation remain T04 work.

## Source keys

Bind each `IdentifierMap.source_origin` to one `LegacyOrigin` containing the exact
policy workspace ID, ledger ID and schema string. The accepted ledger schema is
`devharness.ledger/2`. Use the tuple **(source origin, kind, session_id, original)**
for every binding. Both strings from a scoped key retain their exact Unicode
scalar sequences. Never join fields with delimiters, trim, normalize, fold case,
parse a UUID or infer a missing scope. Preserve the original bytes for audit.

| OriginKind | V2 source of `original` | Required `session_id` |
|---|---|---|
| `workspace`, `ledger` | Policy workspace ID and ledger metadata ID, exactly one binding each | null |
| `session` | sessions.session_id | null |
| `aim` | aims.aim_id | Exact aims.session_id, resolving to a session in this map |
| `event`, `artifact`, `branch` | events.event_id, artifacts.artifact_id, branches.branch_id | null |
| `plan`, `approval`, `run` | plans.plan_id, approvals.approval_id, runs.run_id | null |
| `review`, `joint_family` | critic_reviews.review_id, joint_families.family_id | null |
| `private_identifier` | private_identifiers.identifier, restricted to private custody | null |
| Other catalog kinds | Only an explicit, verified identity unique within the origin and kind | null |

An aim reference in a plan, review, family or dependency edge resolves in the
referencing session. Two sessions can use the same aim ID. A second plan with
the same plan ID conflicts even if its session differs. Keep the full composite
keys of dependency edges and artifact lineage in historical evidence, including
the edge use. Preserve chronological event sequences separately from event IDs.
Keep embedded task labels, array positions and statuses with their parent runs.
They do not establish independent task or attempt identities.

## Allocation and verification

Allocate one fresh UUIDv4 per distinct source key. Persist the ordered binding
list and reuse that exact allocation and order on replay. Check complete source
coverage, uniqueness in both directions and consistency with prior allocations.
Resolve each standalone `LegacyIdentifier` reference against the exact binding in
the authenticated map. A changed spelling, duplicate, unresolved session,
cross-origin substitution or rebound replacement fails with `IDENTITY_CONFLICT`.
Reject missing or invalid scopes at schema validation. Preserve unrepresentable
or contradictory evidence in quarantine without guessing a replacement.

`MigrationReceipt.source_workspace_id` is the workspace replacement. Its ledger
ID and schema remain the exact original strings. Verify the map digest,
original roots and committed destination prefix before activation. An independent
verifier attests to the receipt digest for the migration purpose. Bind that
attestation and the same receipt in `SignedMigration`. Replaying an identical
origin and verified roots returns the recorded result. Divergent roots for the
same origin require reconciliation. Neither operation creates new authority or
restores access, testing allocations or scientific eligibility.

[The synthetic identity test](../../../tests/v3/contracts/test_boundaries.py)
covers scoped keys, normalization, origin and replay conflicts. M01 and M02
integration remain **NOT_EVALUATED**.
