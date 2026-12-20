# U03 · R04 legacy exposure

The project owner's RET-06 decision and [verification protocol](../../wave7/corrective/VERIFICATION.md)
at `25811ee3e43d78551d3f6c6d7d448edf0a142c01` govern this diagnostic change to
`ccd7b34c991e4dad7bd3d7e82b283de3119b4be8` (#46). The question is whether
a prior attempt could inform a later choice on overlapping units. These
public controls were specified before changing the audit. See [P1-11](../../wave7/corrective/REGISTER.md),
[§§11–12](../../SCIENCE.md), [C02-02/03/04](../../wave7/corrective/controls/exposure.md)
and the [requirements](../../SPECIFICATION.md).

| U03 responsibility and downstream use | Independent expectation for synthetic sessions |
|---|---|
| RET-06, SCI-02/10, STAT-06, A06/A30, Q02 · cohort evidence for G5 | Shared original units or lineage keep the link through a renamed derivative. Unknown units on either side cannot prove separation by mismatched matrix fingerprints. Distinct units with no common source remain usable. |
| RET-06, CUST-02/03/07, A24/A26, Q22 · history for session and critic | Partial output survives failure, abstention, cancellation or interruption. An unexplained stop stays possible exposure. Compare an independently recorded queue closure before dispatch against a different subject, missing record or contradictory output. Retiring a branch preserves the link. No refund or new success. |
| P1-11, STAT-05/06/09, A06/A11, Q12 · peer chronology for review | With related views at 5 and 8 and target at 10, all applicable peer commitments must precede 5. A freeze at 6 fails even for the peer ending at 8. Compare 4, a genuinely later unrelated view, missing order, and a partial view before the terminal event. Preserve verified G5 split and E4 controls. |
| STAT-08, CUST-10, RET-02/03 · disclosure to the critic | Report conditional selection, do not veto L1 merely for exposure. Retain higher-tier domain holds and direction-specific compatibility checks. No scientific or clinical approval. |

These fixtures stipulate identity tokens, terminal events and any independently
verified first access or pre-dispatch closure. The audit can check correspondence
within the supplied session only. It cannot authenticate producers, establish
biological independence, detect an omitted external history or approve use.
The exposure comparison uses overlapping or unresolved inputs across aims and
branches. It allocates no testing family. No population, endpoint, contrast,
scale, assignment law or null is estimated. Statistical compatibility, family
adjustment, eligibility, spend, replay and actual approval remain with their
respective owners. No protected adaptation, A11 independence, Q12 inference,
Q22 disclosure authorization or wider scientific coverage is claimed.

## Evidence and remaining work

[Public tests](../../../../tests/v3/u03/test_retirement_exposure.py) exercise
`audit_run_forking_paths`, `summarize_session_forking_paths`, the G5 critic
holds and the workspace audit. The original 20 cases at
`7fe24caa2df871cca63087176690f5da0c5398aa` gave 19 failures and one pass
on the unchanged source. Two failures involved the absent closure projection.
The passing case froze the last peer at 4. Additional development checks
found matching absent aims, an unrelated benchmark binding and a false
rejection of disjoint folds with a common parent fingerprint. All three
were reproduced before correction.

| Symbols in the R04 test module | Expected and observed on source `92f132f30f79acaa11c412e558ca9c826b8ccea6` |
|---|---|
| `test_partial_output_survives_status`, `test_unknown_access_is_possible_without_a_result` | All five non-completed statuses retain potential access. Explicit output and unresolved history stay distinguishable. Blind curated work and distinct units remain separate. |
| `test_independent_pre_access_closure`, `test_reconciled_failure_preserves_independent_peer_check` | A unique matching pre-dispatch record removes only its own link. Wrong bindings, contradictory evidence and repeated closure stay held. A peer still needs joint commitment. |
| `test_unknown_exploratory_units`, `test_ancestral_units_survive_derivation` | Blank or missing identity and ancestral overlap hold. A disjoint source or a known later view clears this comparison. |
| `test_joint_freeze_before_first_related_access`, `test_first_access_precedes_terminal_event`, `test_missing_joint_identity_and_contradictory_retirement` | All six delivery orders agree. An earlier partial view takes precedence over termination. Simultaneous commitment, absent aim and conflicting retirement fail joint commitment. |
| `test_benchmark_requires_bound_pre_access_protocol`, `test_disjoint_folds_share_source_but_require_prior_split` | A bound E4 protocol and previously separated folds retain their narrow G5 exceptions. A late transition, mismatched plan or unverified split order fails. |
| `test_workspace_failure_retained_without_a_table` | Duplicate input keys cause a real exploratory KEY_MISMATCH. Two workspace reads retain one unresolved attempt, zero completed runs and the unchanged ledger chain. |

Focused Ruff and strict mypy passed. All 25 new cases and 62 total U03
cases passed locally and with the source delta of Core
`c2ecf82a07b616c798a423d6cdd92f72e5c50379`. Ports was still at the governance
base. The first overlay run used pytest's checkout-first path and received
no credit. The rerun explicitly set pytest's pythonpath to the disposable
tree and checked imported paths inside pytest. Eleven isolated mutations
targeted output presence, unresolved access, closure session, unknown units,
ancestry, first family view, first access, split order, E4 equality, aim and
conditional disclosure. Of 11 generated, 11 were detected, zero equivalent,
surviving, untested or blocked. This is a bounded author check only.

Adding the unchanged `tests/test_forking_paths.py` gave 67 passes and
one failure in `test_clean_workflows_have_zero_false_positives` at line 217.
That fixture supplies a failed exploratory attempt on the same intake
without proof of non-access. Its original uncommitted comparison now retains
both `r_fail` and `r_peer`. The integration owner must migrate the fixture
outside R04 ownership. Preserve this unresolved case and add the independently
closed case with a matching exploratory plan and queue and terminal sequences
in both prefixes, as exercised by the reconciled-failure test. Retain the
original peer and blind counts, the clean G5 comparison, an actual L1 scope
check and the successor higher-tier refusal. A G5 ceiling by itself grants
nothing.

The legacy workspace projection supplies terminal events and no verified
first-view or pre-dispatch records. Completed legacy outcomes use their
recorded event unless earlier access is supplied. For incomplete attempts
a terminal event alone cannot establish first access. The workspace owner
would need independently reconciled events before projecting any earlier
view or claiming a pre-access closure. Do not manufacture these from a
receipt flag or lack of a table. Cross-session recovery, Core and Ports
composition, full gates and independent review remain integration work.

### Integration follow-up

The project thread retained the earlier 67/68 result. It reproduced the failure
and checked the independent rule in RET-06. Unknown first access leaves both
the failed overlapping attempt and the peer unresolved, even after the two
plan commitments. The first revised expectation incorrectly exempted that peer
and also failed 1/68. The final matched case moves only the failed attempt to
the independently disjoint input. The uncommitted, ambiguous and clean
scenarios now run in the original test. All 68 focused tests passed with the
original scientific holds preserved. The prospective authority retirement is
a separate prerequisite.

### R04 re-review · split publication and identity

RET-06 and the G5 chronology and lineage rows above apply to this correction
on `7fb267a103bfb35e6b9e17b9aa95380edc4e45f6`. The original fixture in
`tests/v3/u03/test_retirement_exposure.py` has SHA-256
`1c95b4aff5707c4734dfd1e64904ba48ec5968df6b3a3054da06e06c8215b6c3`.
Its inputs are shared by the new controls and its original assertions remain.
The public control file before implementation has SHA-256
`b24cfe18ce5034655385541c3c8709c8cd1deaa3ce0b106f72484edc2762f976`.

| Added controls in that file | Expected result at the run and session audits |
|---|---|
| `test_publication_precedes_exploration_and_sets_peer_boundary`, `test_publication_precedes_target_first_view` | The completed split event must precede each consumer's earliest view. Access by the producer at 3 cannot publish folds at 3. Publication at 4 permits a read at 5. Publication at 5 or 8 keeps that read and the peer frozen at 6 under the hold, in all 24 delivery orders. |
| `test_staged_opposite_fold_survives_receipt_conflict`, `test_prefixed_fold_identity_matches_staged_files` | On either side, staging the opposite artifact keeps the hold. A supplied receipt must agree with the artifact, including equivalent SHA-256 prefix notation. Omitted optional digests and matching digests preserve the clean pair. |
| `test_split_needs_both_outputs_from_recorded_parent`, `test_split_rejects_unreconciled_publication` | Require both curated outputs and their explicit countsplit edges to the same recorded expression input. Missing, contradictory or unresolved evidence cannot establish separation. A diagnostic summary may accompany the two outputs. |

The single expression parent and output identities follow
`WorkspaceKernelService.handle_scrna_nb_countsplit` and the terminal event
projection in `interfaces/workspace_ops.py`. The supplied session stipulates
these records. This check cannot independently authenticate publication.
The first 23 added cases gave 14 failures and 77 passes including the original
suites. The final 30 gave 21 failures and 77 passes on unchanged source.

Controls were committed at `434c65f1b2d9d59c0fafcc86aa5b2171f90a9ce6`.
On `5acb7f4571c6658d22e7bf797a1aeb8991ef4dc5` all 98 tests in
`tests/v3/u03` and `tests/test_forking_paths.py` passed. Focused Ruff and
strict mypy passed, including the unchanged original suite. A separate
replay without the peer retained the exploratory link for publication at 8
with and without producer access at 3, either receipt when the opposite file
was staged, and absent edges. The clean pair remained exempt. A split can
be available to the target yet too late for the earlier reader. In that
case the target binding can verify while the earlier link remains held.

Local in-memory mutations exercised producer and consumer timing, strict
order, the prior reader check, split chronology, outputs, lane, both receipt
digests, staging, missing edges, parent correspondence, missing source,
source digest and prefix normalization. Of 15 generated, 15 were detected
by assertions, with zero equivalent, surviving, untested or blocked. The
original checks passed before and after each substitution. These offline
synthetic checks cover the diagnostic only. Independent re-review, composed
verification and full gates remain outstanding. No estimator, authority or
clinical release decision changed.
