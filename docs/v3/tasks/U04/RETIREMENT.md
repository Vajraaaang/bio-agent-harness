# U04 publication identity under retirement

This addresses RET-02 and RET-05 of R00 revision 1 at `25811ee` on the U04 predecessor
`b855e83a6683aa6e90a39e908272dad53955f8b2`. The decision remains conditional on the
complete reviewed stack. These checks concern execution history and grant no scientific
authority.

## Reproduction

The original verifier followed the marker to an intact DAG node with the correct previous
root. A substituted `plan_id` in that node still allowed verification and execution under
the distinct SQL plan. The detached archive reader refused the same history. On the U04
predecessor all 18 initial substitution cases failed to reject, across live publication,
settled replay and committed interruption. All five matched restart controls passed.
The [new tests](../../../../tests/test_retirement_publication.py) use disposable synthetic
workspaces and retain the original U04 tests unchanged.

## Decision

* Compare the exact SQL operation interval and session with the named DAG node before
  committing SQL, before completing an interrupted commitment and on settled replay.
  Check predecessor and successor hashes, marker identity and order, including earlier
  publications. Empty or inconsistent operations fail closed.
* Match freeze payloads to the chained event and stored plan digest. Match result objects,
  receipt digests, status, session and plan identity to the run event. Require explicit
  parent and cache origins, and require DAG parents to be earlier SQL-bound runs. An inline
  copy naming the same run cannot stand in for its recorded node.
* Check fork checkpoints, artifact edges, retirement lists and the exact creation and
  optional retirement events covered by a backtrack. Preserve explicitly ledger-only
  branches and the original pre-protocol reader. Reject contradictory or repeated named
  references. Never manufacture missing bytes or rewrite an old commitment.
* Keep a mismatched committed marker fenced. An uncommitted attempt follows the existing
  quarantine path. Recovery of a matched intent installs it once and leaves prior
  withdrawals, attempts and event bytes intact.
* Published event digests remain authoritative during ordinary reads. A damaged SQL
  receipt projection still fails relational verification. A withdrawal can be recorded
  independently. New paired publication and recovery require matching stored receipts.
  The composed Core checks current authorization and cache reuse separately.

The initial implementation checked mutable receipt projections on every SQL transaction.
This also blocked unrelated withdrawal after the Studio corruption test and preempted the
specific clinical-release rejection in the audit suite. Both original tests remain in force.
The successor additionally checks exact prefix preservation, withdrawal after damage,
direct freeze invention and a duplicate inline parent.

No migration, signature, calibration, spending change or clinical grant occurs here.
The [original U04 assumptions and limits](README.md) still apply. Additional history
checks cost time proportional to the inspected publications and their referenced records.
The branch alone does not implement the retirement ceiling. Full composed verification
and independent review remain required.

## Independent reproduction on `c54c19f`

An independent review found two further contradictions. A child could lose its input
producer's node even though the SQL dependency edges remained intact. Also, the SQL
freeze event and DAG node could both name an existing second branch while the immutable
plan still belonged to the original branch. Both contradictions survived all three
phases on the previous revision. A changed kernel also survived live publication.

The successor derives the required producer set from chained run-to-artifact edges
at the operation predecessor. It uses the ledger's branch visibility calculation in
the same transaction, checks the child's recorded input edges and requires exact
parent identities including explicit parents and cache origins. A later producer
cannot become an ancestor of an earlier result. A retained producer on a fork is
required. The freeze comparison reconstructs the event from the stored plan columns
and JSON, including session, aim, branch, kernel, purpose, lane, status and digest.
Where the retirement policy applies, explicit acknowledgement and the recorded
predecessor must agree. The original signature and current trust checks remain
separate. Daemon approval projections must match the corresponding approval, role,
plan and event hash. An SQL-only signed transition has no daemon projection.

The standalone predecessor's Tier 2 plot fixture supplies a file hash in place of
the plan digest. The stronger check refuses that operation. The retirement stack's
existing successor exercises that refusal and the canonical automatic plan, preserving
the harvested plot assertions. No fixture was replaced or skipped on this branch.
