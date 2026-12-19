# Common instructions for a fresh implementation chat

**Pause at Stage 7.0.** Read the [successor decision](corrective/SUCCESSOR.md), applicable [register](corrective/REGISTER.md) rows, scoped [independent expectations](corrective/controls/README.md), [migration plan](corrective/MIGRATION.md) and [evidence protocol](corrective/VERIFICATION.md). A later child requires an independently verified common upstream SHA containing its dependencies and separate user approval. Existing approvals on historical inputs do not carry forward.

[Index](README.md) · [Task register](PLAN.md) · [Parent verification commands](../WORKFLOW.md#26-verification-gates)

Each [child handoff](PLAN.md#implementation-register) incorporates this document. Read both before acting. The primary chat supplies the child ID, separately authorized full implementation base SHA, reviewed prerequisite revisions and publication permission. No chat history is required. No work has been assigned by this proposal.

## Existing C03 checkout

For the authorized C03 correction only, reuse the registered T13-01 owner, branch and checkout on draft #39. Verify that its original tip `f1a59fb29ceb8ed5f1f751e803631c0baaeca179` descends from `207c18b3a0e953cd43a989abff421abaddc2f98d`, that any subsequent commits and local changes belong to the assigned owner, and that the approved C01/C02 inputs at `62631e54190a7271b2644c61ade25c12468c8c98` and the assigned amendments are present. Verify both remote heads and retain the original vectors. Do not repeat initial branch setup, replace the branch, change a predecessor or treat an unmerged candidate as a later-stage base. Stop on unexpected drift.

## Preflight

1. Verify explicit task authority and the pinned release of this addendum. The architecture reference is `60df9503683e68a0b1f9c30112a03ee987b93594`. The first implementation base must include the approved documentation merge. Later stages also include every required predecessor. Never choose a floating branch head or an arbitrary preview as a substitute.
2. Use the original repository to inventory staged, unstaged, untracked and ignored state, branches, source evidence and registered worktrees without opening private content. Leave them intact. Use a fresh linked checkout in an authorized directory. Never clean, reset, stash, delete another checkout, replace a branch or force push. Do not import another chat's uncommitted work.
3. Verify `origin` is `Vajraaaang/bio-agent-harness`, that all predecessor merges and applicable CI are accepted, and that no role conflict exists. Coordinate a moved base or an existing path with the primary thread. A reused checkout needs an explicit assignment and identity check.

### Bash setup after authorization

Set `BASE_SHA` to the assigned full SHA. Set `SLUG` to the exact child slug given in the handoff. The following snippet deliberately stops on collisions. Run it from the original repository only after preflight.

```bash
set -euo pipefail
repo="$(git rev-parse --show-toplevel)"
base_sha="${BASE_SHA:?missing assigned SHA}"
slug="${SLUG:?missing child slug}"
[[ "$base_sha" =~ ^[0-9a-f]{40}$ ]]
branch="vajraang/v3-t13-$slug"
checkout="$HOME/.codex/worktrees/v3-t13-$slug/bio-agent-harness"
git -C "$repo" status --short --branch --untracked-files=all
git -C "$repo" status --ignored --short
git -C "$repo" diff --stat
git -C "$repo" diff --cached --stat
git -C "$repo" worktree list --porcelain
case "$(git -C "$repo" remote get-url origin)" in
  https://github.com/Vajraaaang/bio-agent-harness.git|git@github.com:Vajraaaang/bio-agent-harness.git) ;;
  *) exit 1 ;;
esac
git -C "$repo" fetch --no-tags origin refs/heads/main:refs/remotes/origin/main
test "$(git -C "$repo" rev-parse --verify "$base_sha^{commit}")" = "$base_sha"
git -C "$repo" merge-base --is-ancestor 60df9503683e68a0b1f9c30112a03ee987b93594 "$base_sha"
git -C "$repo" merge-base --is-ancestor "$base_sha" origin/main
git -C "$repo" cat-file -e "$base_sha:docs/v3/wave7/PLAN.md"
test ! -e "$checkout"
test ! -L "$checkout"
test -z "$(git -C "$repo" branch --list "$branch")"
remote_branch="$(git -C "$repo" ls-remote --heads origin "refs/heads/$branch")"
test -z "$remote_branch"
git -C "$repo" worktree add --no-track -b "$branch" "$checkout" "$base_sha"
test "$(git -C "$checkout" rev-parse HEAD)" = "$base_sha"
git -C "$checkout" status --short --branch
cd "$checkout"
```

Use the worktree attachment action for the assigned chat where available. Keep that branch isolated. If HEAD changes underneath an assessment, stop and re-establish the exact tested revision.

## Required reading

- [AGENTS.md](../../../AGENTS.md), applicable repository instructions and [Git policy](../WORKFLOW.md).
- [R2.1 index](../README.md) and all [specification chapters](../SPECIFICATION.md), especially [science](../SCIENCE.md), [qualification](../QUALIFICATION.md), [acceptance](../ACCEPTANCE.md), [review](../REVIEW.md) and [migration](../MIGRATION.md).
- [T00 source](../../../contracts/v3/README.md), catalog, schemas, transitions, vectors and [decisions](../decisions/wire.md) including encoding, science, state and trust rules. Check [prior T00 review](../reviews/T00-2b6b1e8.md).
- [Tracker](../TRACKER.md), [T13](../handoffs/T13.md), upstream task handoffs and integrated implementation/test evidence. Read the entire [Wave 7 package](README.md), child handoff and named dependencies. The evidence map is a starting point. Check actual files and lock state before deciding.

## Assignment and testing rules

Own only the explicitly named roots. Keep typed interfaces and import direction `custody ← bio ← runtime ← interfaces`, no private or dynamic bypass. No production imports from evaluators or tests. Separate engineering roles and independent reconstruction. Preserve clinical release prohibition, T06 proof 4 with complete logical storage verification, rollback and retention, statistical spending, no self-approval, T18 mock-only, I04/I05 open.

Use disposable offline public development fixtures only. No locked or external cases, real data, biological qualification, live provider, external compute, staging, provisioning, fees, private inputs, host credentials or weakening of existing gates. Frozen controls and analytical counts may exercise arithmetic without conducting a study. Draft expected outputs, refusal codes, side effects, precision and tolerances before observing results. Preserve a failing case and positive control, then implement the minimum assigned surface. Use a documented hold when prerequisites are unavailable. No self-issued scientific authority.

## Verification and review

Run the full [implementation command block](../WORKFLOW.md#26-verification-gates) in Bash with the variables above, `set -euo pipefail`, `UV_OFFLINE=1` and an isolated, pre-staged Python 3.13 environment. The complete commands are binding. Reconcile actual CI and add child-specific checks. When one gate fails, retain it, diagnose, run independently available gates separately and rerun the full affected sequence after correction.

- Check frozen lock and dev installation, Ruff formatting and lint across all roots, strict mypy, general pytest with runtime warnings as errors, real browser fixture and live offline OCI checks with nonzero case counts and zero unexpected skips. Run the independent evaluation suite. State unavailable real cohorts separately. No downloads to turn a missing requirement into success.
- Run targeted child and predecessor compatibility tests, T00 schemas/vectors and signature projections, applicable migration and architecture tests, independent reference import checks, wheel build and installed-wheel asset, import and isolation checks. Verify checksum and generated asset parity.
- Check Studio offline installation, typecheck, tests, accessibility, build, static parity and initial shell below 350 KiB. Run whitespace, path allowlist, docs rendering, link, case ID and handoff checks. Preserve output counts, failures, skips, warnings, host assumptions and approved evidence references.
- Obtain **separate independent architecture and statistical-methods reviews** of the final candidate. Reviewers inspect the entire pinned diff, frozen inputs, counterexamples and outcomes without editing or relying on favorable author conclusions. Record severity, exact paths, revisions, required remedies and residual holds. No P0 acceptance, self-review or missing review as success. Correct confirmed defects, preserve earlier evidence, reverify and request re-review of each changed head. These reviews are separate from independent scientific signatures.

## Git and return

Use small coherent Conventional Commits and inspect exact staged paths and patches before committing. Check `git diff --check "$base_sha"` and the complete three-dot diff. Publish only on the assignment's explicit Git authority. Push `git push -u origin "HEAD:refs/heads/$branch"` and open a focused draft PR against main, attach the PR to the chat and verify its actual preview parents, tree and job checkout logs. If the preview is stale, withhold acceptance. Never merge, enable auto-merge, edit tracker state or start another task.

Return the [evidence packet](../TRACKER.md#return-packet-for-each-task) with exact base, head, branch, worktree, draft URL, dependencies, owned files, command results, CI links and checked-out revision, case-by-case hashes, measured limitations, lost or interrupted attempts, independent findings and dispositions. State which controls are unit, integration, deployment or still unavailable. Include a T14-facing disabled disposition. The primary thread owns sequencing, tracker reconciliation and all future merge requests.
