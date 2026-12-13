# V3 progress and evidence tracker

[Documentation index](README.md) · [Planned dependencies](ROADMAP.md) · [Verification and review](WORKFLOW.md)

**Wave 4 project review · 2026-12-13.** Started 8/25, verified 5/25, merged 5/25. I01 is closed. I02–I08 remain open. Branches, review evidence and decisions below. Only independently verified, authorized changes may merge. Clinical release remains prohibited.

[Current integration status](TRACKER.md#integration-status) · [Original integration plan](reviews/T00-2b6b1e8.md#integration-and-parallel-work) · [T01 custody prompt](prompts/T01.md) · [T05 evaluation prompt](prompts/T05.md)

## Who updates this file

The primary architecture and project-management thread reconciles accepted evidence, worktree ownership, prerequisites and current upstream state before dispatch. Implementation chats return the evidence packet below instead of concurrently rewriting this file. Preserve previous decisions and failed attempts in the activity log. The project thread records tracker changes through reviewed documentation commits. Verify live Git and PR state even if this snapshot lags.

READY means dependency-ready for assignment. WAITING means prerequisite evidence pending. Use ACTIVE, BLOCKED, IN_REVIEW, CHANGES_REQUESTED, VERIFIED and MERGED as work proceeds, recording why each status changed. VERIFIED requires the gates for that task and independent review at the recorded SHA. MERGED requires explicit user approval and a verified upstream commit. Research work is separately authorized.

| Task | Wave | Dependencies | Status | Proposed branch | Owner / PR | Evidence / review | Open issue |
|---|---:|---|---|---|---|---|---|
| [T00](handoffs/T00.md) | 1 | None | MERGED | `vajraang/v3-t00-contracts` | T00 chat / [#15](https://github.com/Vajraaaang/bio-agent-harness/pull/15) | [2b6b1e8 accepted](reviews/T00-2b6b1e8.md) · [Main-targeted CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49070412017) | I01 CLOSED |
| [T01](handoffs/T01.md) | 2 | T00 | MERGED | `vajraang/v3-t01-custody` | T01 / [#19](https://github.com/Vajraaaang/bio-agent-harness/pull/19) | 11b4281 · [CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49095629794) · 67d6d86 | — |
| [T05](handoffs/T05.md) | 2 | T00 | MERGED | `vajraang/v3-t05-oracles` | T05 / [#18](https://github.com/Vajraaaang/bio-agent-harness/pull/18) | 5979184 · [CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49094901074) · 5a181d0 | I04 in scope |
| [T02](handoffs/T02.md) | 3 | T01 | MERGED | `vajraang/v3-t02-eligibility` | T02 / [#21](https://github.com/Vajraaaang/bio-agent-harness/pull/21) | dce8094 · [CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49099166395) · 8fda442 | — |
| [T03](handoffs/T03.md) | 3 | T01 | MERGED | `vajraang/v3-t03-domain` | T03 / [#22](https://github.com/Vajraaaang/bio-agent-harness/pull/22) | 8c908e4 · [CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49100195447) · 3e3dc3a | I02 |
| [T04](handoffs/T04.md) | 4 | T02, T03 | CHANGES_REQUESTED | `vajraang/v3-t04-migration` | T04 chat / [#24](https://github.com/Vajraaaang/bio-agent-harness/pull/24) | Review `c60e698` · corrective pass | I03 |
| [T06](handoffs/T06.md) | 4 | T01, T03 | CHANGES_REQUESTED | `vajraang/v3-t06-admission` | T06 chat / [#23](https://github.com/Vajraaaang/bio-agent-harness/pull/23) | Review `1da793b` · corrective pass | — |
| [T09](handoffs/T09.md) | 4 | T01, T02, T03 | CHANGES_REQUESTED | `vajraang/v3-t09-scheduler` | T09 chat / [#25](https://github.com/Vajraaaang/bio-agent-harness/pull/25) | Review `6414464` · corrective pass | — |
| [T07](handoffs/T07.md) | 5 | T06 | WAITING | `vajraang/v3-t07-design` | Unassigned / — | — | Prerequisites |
| [T10](handoffs/T10.md) | 5 | T06, T09 | WAITING | `vajraang/v3-t10-local-runtime` | Unassigned / — | — | I06 |
| [T08](handoffs/T08.md) | 6 | T02, T03, T07 | WAITING | `vajraang/v3-t08-confirmation` | Unassigned / — | — | I02, I05 |
| [T11](handoffs/T11.md) | 6 | T07, T10 | WAITING | `vajraang/v3-t11-differential-expression` | Unassigned / — | — | Prerequisites |
| [T12a](handoffs/T12a.md) | 6 | T07, T10 | WAITING | `vajraang/v3-t12a-composition` | Unassigned / — | — | Prerequisites |
| [T12b](handoffs/T12b.md) | 6 | T07, T10 | WAITING | `vajraang/v3-t12b-spatial` | Unassigned / — | — | Prerequisites |
| [T12c](handoffs/T12c.md) | 6 | T07, T10 | WAITING | `vajraang/v3-t12c-cohorts` | Unassigned / — | — | Prerequisites |
| [T12d](handoffs/T12d.md) | 6 | T07, T10 | WAITING | `vajraang/v3-t12d-representations` | Unassigned / — | — | Prerequisites |
| [T18](handoffs/T18.md) | 6 | T03, T09, T10 | WAITING | `vajraang/v3-t18-remote-adapter` | Unassigned / — | — | I07 |
| [T13](handoffs/T13.md) | 7 | T05, T08, T11 | WAITING | `vajraang/v3-t13-qualification` | Unassigned / — | — | I04, I05 |
| [T14](handoffs/T14.md) | 8 | T08, T09, T13 | WAITING | `vajraang/v3-t14-review` | Unassigned / — | — | I05 |
| [T15](handoffs/T15.md) | 9 | T08, T09, T10, T14 | WAITING | `vajraang/v3-t15-service-mcp` | Unassigned / — | — | Prerequisites |
| [T16](handoffs/T16.md) | 10 | T15 | WAITING | `vajraang/v3-t16-studio` | Unassigned / — | — | Prerequisites |
| [T17](handoffs/T17.md) | 10 | T15 | WAITING | `vajraang/v3-t17-codex-loop` | Unassigned / — | — | Prerequisites |
| [T19a](handoffs/T19a.md) | 11 | T05, T11, T12a, T12b, T12c, T12d, T14, T16, T17 | WAITING | `vajraang/v3-t19a-investigation-evals` | Unassigned / — | — | I04, I06 |
| [T19b](handoffs/T19b.md) | 12 | T04, T18, T19a | WAITING | `vajraang/v3-t19b-release` | Unassigned / — | — | I03–I07 |
| [T20](handoffs/T20.md) | 13 | T19b | WAITING | `vajraang/v3-t20-research` | Unassigned / — | — | I08 |

## Outstanding issues and holds

| ID | Issue | Close with |
|---|---|---|
| I01 | **CLOSED at `2b6b1e8`.** The wire freeze covers digest order, signatures, types, scoped legacy identities and transition precedence. [Earlier findings](reviews/T00-3b10279.md) resolved. | [Independent re-review](reviews/T00-2b6b1e8.md) verified publication identity, cursor semantics and fixed trial denominators. Reopen on unresolved material drift. I02–I08 remain separate. |
| I02 | Domain witness, protected commitments and isolation have no operational proof. | Crash, rollback, access and disclosure evidence including A23–A28, A37 and A38. |
| I03 | Public fixture migration tested. Valid histories and late divergence need correction. Keep operational qualification open. | M01, M02 and S01 on disposable consistent and inconsistent sources. |
| I04 | Synthetic references landed in T05. Benchmark staging, independent deployment evidence and locked trials remain outstanding. | Separate operator-approved manifests, independent qualification reports and explicit missing-gate states. |
| I05 | Biological confirmation and higher inference remain disabled. No genuinely unavailable validation cohort is established. | Route-specific assumptions, fresh eligible evidence, independent assessment and [statistical gates](SCIENCE.md). |
| I06 | Recovery, large-scale memory and agent context limits are proposed. | Frozen hardware, complete fault logs and measured 12-hour run plus 72-hour wait. |
| I07 | Optional remote deployment has no provider-specific authorization or qualification. | Mock acceptance for core release. Keep live route off pending separate approval and provider evidence. |
| I08 | Experimental adaptive reuse and novel validity methods are unqualified. | Independent research protocols followed by a separate adoption decision. |

## Integration status

- **Documentation.** [Reviewed #14 checks](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49057497567) passed at `1d69753`. The merge commit `819f2fbabc143d40c3e8f803c2896c43be738c0b` has parents `e37fe04` and `1d69753` and the reviewed documentation tree. The branch was retained. [Post-merge main CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49069495911) passed.
- **T00.** Retargeted #15 to main. The base edit did not start CI. Closing and immediately reopening the draft triggered [an initial run](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49069671635) that checked out the old documentation-based preview `54cfca8`. Exclude that run from integration evidence. Reopening again after the preview refreshed triggered the verified run below. The PR stayed a draft. No head commit or gate changed. The merge base remains `8d010c9`. The 22 T00 commits add exactly 33 files, with no duplicate documentation commits. All 33 Git objects and file hashes in [test merge `d693961`](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49070412017) matched the accepted revision and its verification packet. Its parents were `819f2fb` and `2b6b1e8`. The refreshed preview `7633f32` has identical parents and tree. The regenerated schema and vectors matched the [accepted digests](reviews/T00-2b6b1e8.md#evidence-reconciliation). The local focused rerun passed 657 tests.
- **Checks.** Studio, Ubuntu and macOS passed on #15. Checkout logs for all three jobs confirm `d693961`. Ubuntu and macOS each ran 825 general tests, one browser test and seven passing V2 evaluation cases. SEQC and E09/E10 were unavailable. Live OCI belongs to the separate verification workflow. No new scientific qualification follows.
- **Integration.** The user approved the history-preserving merge of T00 at `2b6b1e8d895248e2041261875180c1e2d907a7ea`. Verified both parents of `f6acab160f0fc69187464712f4630435d29f32dc`, the tested tree and all 33 files against the accepted Git objects and local evidence packet. The schema and vectors retain their accepted hashes.
- **Wave 2 base.** Both chats verified clean, independent Git worktrees at [the #16 merge](https://github.com/Vajraaaang/bio-agent-harness/commit/86ba71021c85c9dcd1bf029c662ccefa8605b0a5) `86ba71021c85c9dcd1bf029c662ccefa8605b0a5` before work. The two independent task branches merged in order T05, then T01. The primary verified both upstream trees and their parents.
- **Wave 3 base.** T02 and T03 share [the #19 merge](https://github.com/Vajraaaang/bio-agent-harness/commit/67d6d86bc0c02aebf610df7c1ffb1cb017699d9e) `67d6d86bc0c02aebf610df7c1ffb1cb017699d9e`. T02 owns checkpoints and runtime eligibility. T03 owns domain identity, witness and authority. Status changes and reservations are recorded in the activity log.
- **Wave 4 review.** Drafts #23, #25 and #24 share `3e3dc3acd939d34349677f2e38f27a5e7c767760`. Their 49 changed paths are disjoint. Each original packet includes one browser and four OCI passes. Hosted Studio, Ubuntu and macOS passed. SEQC and E09/E10 remain unavailable. No change to T00 contracts or qualification. Original task owners are correcting the findings below. Recheck each changed SHA and combined behavior before acceptance.
- **Wave 5 hold.** T07 needs integrated T06. T10 needs integrated T06 and T09. T04 is a separate migration hold. No launch or merge authorized.

## Return packet for each task

```text
Task / wave / owner / date
Base ref and full SHA / dependency commits and PRs
Worktree / branch / draft PR URL / tested head SHA
Scope, paths and exclusions / schema versions / design decisions
Invariant and acceptance IDs, dataset versions and digests
Exact commands, environment, exit codes, passed/failed/skipped counts
Independent oracle, metrics, thresholds, evidence location and artifact digests
Failure history, recovery behavior, resource measurements and operator actions
Per-gate PASS, FAIL, NOT_EVALUATED or NOT_APPLICABLE with justification
Independent reviewer identities, role, revision, findings, dispositions and retest
Residual risk, blocked capabilities, issues, suggested tracker change
User merge approval reference / upstream SHA when applicable
```

Store evidence in an approved location with privacy-safe links or content references. Never include secrets, protected metadata or clinical inputs in an issue or PR.

## Activity log

| Date | Scope | Decision and evidence | Next action |
|---|---|---|---|
| 2026-12-12 | R2.1 design | [Review dispositions](REVIEW.md) recorded. V2 baseline `e37fe04f2e3169d1f20bdc8a87fc2843a867a52e`. | Assign T00 in a separate chat once the reviewed documents are available on its base. |
| 2026-12-12 | T00 · Wave 1 | [#15](https://github.com/Vajraaaang/bio-agent-harness/pull/15) delivered `3b10279` on [#14](https://github.com/Vajraaaang/bio-agent-harness/pull/14) at `8d010c9`. [Project review](reviews/T00-3b10279.md) confirmed software results and a blocking CUST-04/CUST-05 fixture gap. | T00 owner revises #15. Recheck before closing I01 or dispatching T01 and T05. Integrate documentation first only with user approval. |
| 2026-12-12 | T00 · re-review | [Project acceptance](reviews/T00-2b6b1e8.md) at `2b6b1e8d895248e2041261875180c1e2d907a7ea`. All three findings resolved. I01 closed. | Seek approval for #14 first. Verify and retarget #15 after #14 lands, then seek approval for #15. Use the same authorized base for both Wave 2 tasks. |
| 2026-12-12 | Documentation integration | User approved #14 only. [Merged documentation](https://github.com/Vajraaaang/bio-agent-harness/commit/819f2fbabc143d40c3e8f803c2896c43be738c0b) and verified its two parents and exact tree. | Retargeted #15 without rewriting its branch. |
| 2026-12-12 | T00 · integration checks | [Main-targeted CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49070412017) passed. Verified accepted content. I01 remains closed. | Await separate #15 approval and verify the eventual common base before any Wave 2 dispatch. |
| 2026-12-12 | Wave 1 integrated | User approved #15 at `2b6b1e8`. Verified [merge f6acab1](https://github.com/Vajraaaang/bio-agent-harness/commit/f6acab160f0fc69187464712f4630435d29f32dc) against accepted T00 bytes. T00 MERGED and I01 CLOSED. | Verify the #16 merge commit and pin it for both Wave 2 assignments. Neither task has started. |
| 2026-12-12 | Wave 2 dispatch | User authorized parallel T01 and T05. Verified both branch names, base, clean status and independent ownership. | Track implementation, tests and independent review separately. Require explicit user approval before any merge. |
| 2026-12-12 | Wave 2 delivery | T01 #19 and T05 #18 are unmerged drafts from the pinned base. Studio, Ubuntu and macOS passed for each. Files changed by the two tasks do not overlap. | Independently review the final SHAs and evidence. Keep I02–I08 and scientific qualification open. Require separate user approval before merging. |
| 2026-12-13 | T01 | c27dd0b failed independent prefix, proof, design and refusal tests. 026d8f0 adds cross-record checks and 42 focused regressions passed locally. | Verify exact corrected CI, gates and re-reviews. |
| 2026-12-13 | T05 | f2a4b0c lost iterator outcomes and interval denominators. 55b98f3 corrects those cases. Review then reproduced fixed-width fraction overflow and duplicate-coordinate false zeros. | Retest overflow, complex data and missing markers. |
| 2026-12-13 | Wave 2 coordination | User authorized overnight integration subject to independent review, full gates and current preview CI. Scope limited to V3 and its project records. | Verify upstream parents and tree after each merge. No qualification uplift. |
| 2026-12-13 | T01 | 026d8f0 failed anchor, parent chronology and barrier review. f3428ae passed 73 focused checks but both reviewers reproduced contradictory root provenance. Control replay also accepted invalid holds. | Correct and independently recheck live and replay paths. |
| 2026-12-13 | T05 | 9736449 addressed arithmetic and coordinate cases. Independent review found repeated full CSC reads and malformed label handling. 3ee2d2b passed 56 targeted motor tests. | Pending independent reviews and current integration CI. I04 remains open. |
| 2026-12-13 | T01 | 9a6a819 passed 51 provenance checks. Reviewers still reproduced nested producer contradictions and invalid initial parents. a06376d passed 32 lineage checks including anchored replacements. | Recheck replay, full gates and independent verdicts. |
| 2026-12-13 | T05 | 3ee2d2b counted nonzero category codes as positives and dropped valid partner descriptions. b578552 corrected these but admitted virtual fill values. 51d8177 passed 172 motor checks. | Verify backed storage and empty axes. No controlled cohorts or qualification. |
| 2026-12-13 | T01 | a06376d missed historical authorization, dependency revisions and refusal recording. 1c97bae corrected those but failed exposure chronology, source attribution, successor and refusal precedence probes. | Review f0985d2 at the domain event cut. No endurance claim. |
| 2026-12-13 | T05 | 51d8177 admitted candidate-dependent missing marker decisions. 9a90350 bound the stage results to typed independent abstention. The synthetic eligibility oracle was still missing. | 77126a6 passed 1,115 general tests, one browser and four OCI. Independent review and CI pending. |
| 2026-12-13 | Wave 2 · review policy | One sidebar per new implementation. Reuse reviewers for corrections. Additional independent reviews run internally. Primary adjudicates after three routine rounds. | Retain nonblocking notes here. No qualification shortcuts. |
| 2026-12-13 | T01 | f0985d2 missed retrospective input availability. c2e0e04 corrected timing but both reviews identified earlier branch cuts, unknown source, chronological order and lease retention issues. | 11b4281 passed both targeted reviews and 72 primary checks. Verify CI against the merged T05 base. |
| 2026-12-13 | T05 · integration | 77126a6 added synthetic eligibility. 667bf8e corrected blank identities and initial disclosure. f53d6bf rejected repeated cell membership. 5979184 resolved A36 unavailable status and malformed reasons. Independent reviewers confirmed the fixes. | Verified [#18 merge](https://github.com/Vajraaaang/bio-agent-harness/commit/5a181d066e4f09143e9b12cfdbd9762e57f481a7) `5a181d066e4f09143e9b12cfdbd9762e57f481a7` against preview 3103f97. All 55 local checks passed including 1,202 general, one browser and four OCI. A12 and A36 software controls only. D01–D09 and scientific qualification remain NOT_EVALUATED. |
| 2026-12-13 | T01 · integration | 11b4281 passed 36 checks including 1,213 general tests, 388 overlapping custody tests, one browser and four live OCI. Both independent reviewers confirmed corrections. Integrated preview 3c72033 passed Studio and both platforms, each with 1,590 general and one browser. | Verified [#19 merge](https://github.com/Vajraaaang/bio-agent-harness/commit/67d6d86bc0c02aebf610df7c1ffb1cb017699d9e) `67d6d86bc0c02aebf610df7c1ffb1cb017699d9e`. A15 endurance, A38 deployment and independent authority remain open. |
| 2026-12-13 | Wave 3 · dispatch | T02 and T03 started on isolated worktrees at 67d6d86. T01, T05 and T00 bytes rechecked. | T06 depends on T03 and T01. T04 and T09 require both Wave 3 tasks. |
| 2026-12-13 | Wave 3 · architecture | Verified #17 merge at `dd549d37f5c7c59a0a2d8c5fe07de6cb8bcbcb12`. T02 supplies the shared revisioned record port on the single T01 WAL. T03 uses an independent witness double with that port. | No second writable authority. Prevent pending publication and fixture spending from reserving the same ordinal. |
| 2026-12-13 | T02 · round 1 | Independent reviewers found incompatible multi-input version proofs and no path to restore unaffected QC after a donor correction. | Require closed later subsets, exact admission for INPUT_ROOT, and distinct exclusion and withdrawal effects. |
| 2026-12-13 | T03 · round 1 | A23 restart controls passed on the combined ports. Independent review found an intervening exposure could be adopted and delivery missed a current witness check. | Verify spend and first-byte rechecks. A37 fixture commitments do not establish assignment legality or biological independence. |
| 2026-12-13 | T02 · integration | dce8094 resolved joint scope, checkpoint impact and independent restoration. A07 and A28 fixture checks passed. Both reviewers accepted. Local 1,609 general, 19 task, one browser and four OCI. | Verified [#21 merge](https://github.com/Vajraaaang/bio-agent-harness/commit/8fda4429ba9fb5ff48222a9d002e842b676ee731) `8fda4429ba9fb5ff48222a9d002e842b676ee731` against 3b829d4. The authority namespace and pending publication anchors are mutually exclusive. |
| 2026-12-13 | T03 · adjudication | 3b2e62e corrected exposure adoption and key revocation. d651a30 serialized local handoff. Project review reproduced a grant expiring between clock samples. 8c908e4 now rejects it. Both independent reviewers confirmed. | Seven restart boundaries, ten other combined controls and two timing checks passed on the T02 port. 1,662 general, 72 task, one browser and four OCI locally. Deployment and assignment legality remain unqualified. |
| 2026-12-13 | T03 · integration | Verified [#22 merge](https://github.com/Vajraaaang/bio-agent-harness/commit/3e3dc3acd939d34349677f2e38f27a5e7c767760) `3e3dc3acd939d34349677f2e38f27a5e7c767760` against preview 3f32d35, including the combined storage module. No production witness was enabled. | Wave 3 integrated. I02 stays open for independent operational proof. |
| 2026-12-13 | Wave 4 · dispatch | T04 migration, T06 admission and T09 scheduler verified at 3e3dc3a with separate ownership. T06 uses measurement_v3 to preserve legacy measurement.py. Only T09 may extend core transaction files. | T07 awaits T06. T10 awaits T06 and T09. Preserve the A15 endurance hold. |
| 2026-12-13 | T06 · project review | `1da793b` · [CI preview `1ece574`](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49102958302) passed. Local packet 1,721 general and 40 focused. | Sparse H5AD and Parquet admitted explicitly transformed values. Same-unit sums invented specimen or batch identity. Require negative metadata and lineage controls plus valid technical sums. |
| 2026-12-13 | T09 · project review | `6414464` · [CI preview `1513a80`](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49104246384) passed. Local packet 1,776 general and 95 focused. | Dispatch and a correction acquired T02 and SQLite in opposite order. Two roots competing for one retry left a READY task without budget after restart. Require concurrent correction and durable budget controls. |
| 2026-12-13 | T04 · project review | `c60e698` · [CI preview `dda6e7a`](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49103491411) passed. Local packet 1,724 general and 43 focused. | Valid MCP branch, backtrack and approval histories refused. Missing fork history could appear empty. Late witness drift at activation and source drift at rollback escaped until replay. Require fail-closed commit checks and unchanged sources. |
