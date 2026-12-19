# Git, implementation and independent review procedure

All remaining assignments follow the [scientific verification procedure](wave7/corrective/VERIFICATION.md). Use independent expectations and paired public controls, preserve historical evidence and require separate exact-revision reviews. Keep evaluation cases outside author tuning. A code check alone cannot establish scientific validity.

[Project index](README.md) · [Task order](ROADMAP.md) · [Evidence tracker](TRACKER.md)

## Project ownership

The primary architecture and project-management thread owns dispatch, integration sequencing, shared tracker updates and changes to architectural decisions. One implementation chat owns one assigned task, linked worktree, branch and focused draft PR. Independent reviewers inspect the exact candidate and its evidence. Only the user approves merges. Do not merge, enable auto-merge, delete another worktree or start the next task as part of a handoff.

A planned task is not permission to start it. Verify accepted prerequisites on the actual base. Coordinate overlapping files such as registries, package exports, shared schemas and generated assets with the primary thread. Use a dependency PR or an explicit coordination decision for shared prerequisites. Do not import another chat's uncommitted changes or undo its edits.

## Isolated worktree procedure

Start from the existing repository. Resolve paths at execution time and work inside the assigned linked checkout. Inspect tracked, staged, untracked and ignored state without opening private data or credentials. Preserve original work. Never use a blanket reset, clean, stash, force push or branch replacement. Do not stage outside the task's paths.

Example for T00 in a shell started **inside the existing repository**. Use the branch and directory specified by each subsequent handoff. Verify that origin is the intended upstream before fetching. Run each step only after checking its preconditions.

```bash
repo="$(git rev-parse --show-toplevel)"
git -C "$repo" status --short --branch --untracked-files=all
git -C "$repo" diff --stat
git -C "$repo" diff --cached --stat
git -C "$repo" worktree list --porcelain
git -C "$repo" remote get-url origin
git -C "$repo" fetch --no-tags origin refs/heads/main:refs/remotes/origin/main
base=origin/main
branch=vajraang/v3-t00-contracts
checkout="$HOME/.codex/worktrees/v3-t00-contracts/bio-agent-harness"
```

**Base selection.** Prefer current upstream main with the reviewed docs and accepted dependencies. If the documentation PR remains open and the T00 assignment permits stacking, fetch the docs branch and verify its PR head, review scope and files. In that case use the following override and target the documentation branch with the T00 draft. Never push task commits to the documentation branch. If the PR was closed without merging or neither ref contains the required package, report the missing base. Later tasks require accepted prerequisites on main or an explicit approved integration base.

```bash
git -C "$repo" fetch --no-tags origin refs/heads/vajraang/docs-v3-specification:refs/remotes/origin/vajraang/docs-v3-specification
base=origin/vajraang/docs-v3-specification
```

Check for collisions before creating a worktree. If a path, local branch, remote branch or registration already exists, verify identity, assignment and state before resuming. Never overwrite. When free, use the exact verified hash and disable accidental tracking of the base.

```bash
base_sha="$(git -C "$repo" rev-parse --verify "$base^{commit}")"
git -C "$repo" show "$base_sha:docs/v3/README.md"
git -C "$repo" show "$base_sha:docs/v3/handoffs/T00.md"
git -C "$repo" branch --list "$branch"
git -C "$repo" ls-remote --heads origin "refs/heads/$branch"
test ! -e "$checkout"
git -C "$repo" worktree add --no-track -b "$branch" "$checkout" "$base_sha"
git -C "$checkout" status --short --branch
git -C "$checkout" rev-parse HEAD
```

Use the Codex desktop worktree attachment action where available. Record base ref, base SHA and branch. If the base PR merges while a task is open, have the primary thread coordinate retargeting to main. Recheck the diff including squash-merge ancestry, avoid reintroducing predecessor changes, and reverify before requesting review. Never merge the task into an unmerged documentation PR as a shortcut.

## Development conventions

- Read applicable repository guidance, especially [root guidance](../../AGENTS.md) and [skill guidance](../../skills/AGENTS.md) for affected paths. Inspect actual APIs, manifests, dependencies, tests and [V2 disposition](MIGRATION.md).
- Start with a minimal failing acceptance case and a positive control. Document assumptions, alternative methods, expected refusals, numerical tolerances and side effects before observing outcomes. Preserve failures and independent evidence.
- Python 3.13, typed public interfaces, Ruff and strict mypy. Keep public import direction `custody ← bio ← runtime ← interfaces`, avoid cycles, private cross-module access, dynamic bypasses or production imports of tests and evaluators. Do not hide defects with broad exceptions, ignored errors, arbitrary thresholds or weakened tests.
- Use explicit versioned schemas, finite JSON, immutable scientific inputs and bounded I/O. Preserve V2 evidence and wire compatibility as specified. Add migrations and tests for each format change. Generated artifacts must derive from reviewed source.
- Use offline disposable fixtures. No host credentials or private data exposure. No unauthorized staging, networking, downloads, charges or remote operations. `clinical_release_allowed = false` is invariant. Real data, hosted agents, live providers and locked scientific assessments require independent authorization and evidence.
- Keep capability instructions synchronized in `skills/`, `.agents/skills/` and `integrations/codex/devharness/skills/`. Reconcile docs and package assets with actual enabled behavior.
- Write small coherent Conventional Commits such as `test(custody): cover publication takeover`, `feat(custody): fence expired attempts` or `docs(v3): record contract decisions`. Inspect staged paths and patch before each commit. Keep unrelated formatting and user work out of the diff.

## 26. Verification gates

For **implementation** use the repository's full checks and the assigned handoff's independent tests. The commands below describe the baseline, not results. Reconcile with [CI](../../.github/workflows/ci.yml), [OCI verification](../../.github/workflows/ci-tier2-oci.yml) and any accepted changes on the actual base. Use an isolated environment and approved, staged dependencies, images and browsers. Never modify a shared environment or fetch resources implicitly to turn a missing requirement into a pass.

In the verified linked checkout, set `checkout` to its absolute path. Run in fail-fast mode and retain command outcomes independently. Offline installation assumes the required dependencies are already available. An unavailable environment is a recorded gate, not grounds to weaken checks.

```bash
cd "$checkout"
export UV_OFFLINE=1
uv lock --check
uv sync --frozen --extra dev --python 3.13
scope=("$checkout/src" "$checkout/tests" "$checkout/evals" "$checkout/examples" "$checkout/integrations/codex/devharness/scripts")
uv run --frozen ruff format --check "${scope[@]}"
uv run --frozen ruff check "${scope[@]}"
uv run --frozen mypy --strict "$checkout/src/devharness" "${scope[@]:1}"
uv run --frozen pytest "$checkout/tests" -m "not oci and not browser" -W error::RuntimeWarning
uv run --frozen pytest "$checkout/tests" -m browser -W error::RuntimeWarning
DEVHARNESS_REQUIRE_LIVE_OCI=1 uv run --frozen pytest "$checkout/tests" -m oci -W error::RuntimeWarning
uv run --frozen python -c 'from evals.runner import run_eval_suite; sc = run_eval_suite(); print(sc.model_dump_json(indent=2)); assert sc.passed'
uv build --wheel
npm --prefix "$checkout/studio-web" ci --offline
npm --prefix "$checkout/studio-web" run typecheck
npm --prefix "$checkout/studio-web" test
npm --prefix "$checkout/studio-web" run build
git -C "$checkout" diff --check "$base_sha"
git -C "$checkout" status --short --untracked-files=all
```

Use Bash for these examples. Add new test roots where needed. Verify **nonzero case counts and zero unexpected skips** independently for Python, real browser and live offline OCI suites. Confirm the lock, installed-wheel imports, required assets, isolation from tests/evals/examples/experiments, Studio type and component tests, accessibility, package checksums, generated asset parity and initial shell gzip budget below 350 KiB. Include layer/AST tests, relevant compatibility fixtures, applicable migration tests, task-specific gates and [release verdicts](QUALIFICATION.md). Preserve evidence of unavailable cohorts even when the aggregate V2 scorecard passes. Never certify scientific ability from a green software suite.

For a documentation-only change affecting no code or behavior, verify the exact path allowlist, Git whitespace, rendered Markdown, local links, case IDs, task dependencies, branch names and parity across the roadmap, tracker and individual handoffs. Report the checks actually run. These checks cannot substitute for implementation gates.

## Review and return

1. Inspect the entire base-to-head diff. Record base and tested head, scope, commands, environment, failures, skips, numerical results and privacy-safe evidence references. Compare the original checkout against its preflight inventory.
2. Obtain independent review of the exact candidate by a reviewer who did not author the change. Require separate architectural and statistical-methods review for T00, statistical pathways, evidence governance and release. Give reviewers the frozen requirements, diff, tests and evidence, without relying on the author's favorable interpretation. Reviewers do not edit the candidate or self-approve. Keep scientific signatory authority separate from engineering review.
3. Require concrete counterexamples, path and symbol references, severity, missing verification and explicit disposition. Correct confirmed issues in scope. Recheck affected paths, rerun gates and obtain re-review at any changed revision. An unresolved P0 blocks release. Record every residual hold. Review unavailability is not acceptance.
4. Push only the assigned branch under the assignment's explicit authorization. Open a draft PR against the verified base. Attach the PR to its chat. Include the task ID, prerequisites, tested SHA, scope, compatibility, adverse cases, checks, skipped gates, independent findings and outstanding risks. Never publish private evidence or credentials. Do not merge without the user's explicit approval.
5. Return [the tracker evidence packet](TRACKER.md) to the primary project thread. A PR URL or a test count alone does not complete a task. Leave subsequent tasks untouched.
