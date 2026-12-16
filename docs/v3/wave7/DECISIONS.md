# Integration evidence and adjudication

[Index](README.md) · [Roadmap](PLAN.md) · [Case register](ACCEPTANCE.md)

## Integrated revision

The [tracker PR](https://github.com/Vajraaaang/bio-agent-harness/pull/29) changed only `docs/v3/TRACKER.md`. Reject the [earlier green run](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49409427719) over an obsolete base. All three jobs in the [reconciled preview](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49492678318) checked out `70d7c648989a383166e56fbe1de744502a9eb2c8`. Its parents and tree matched the history-preserving merge.

| Identity | Full Git object |
|---|---|
| Main after #35 | `fc627b2816a8f56a416d72c9bb92d0c9adba7220` |
| Reconciled tracker | `eee9ebd9dc7b2b013ca2a13954ca2fe11532dad6` |
| Main after #29 and Wave 7 reference | `60df9503683e68a0b1f9c30112a03ee987b93594` |
| Both trees | `21549ec60ef688dea6074dee15cae6758f7075fc` |

[Main CI](https://github.com/Vajraaaang/bio-agent-harness/actions/runs/49495954618) checked out the merge in all three jobs. Studio passed nine tests. Each Python runner passed 2,750 general and one browser test. These are software checks. The separate OCI workflow was outside the PR and push workflows. See [earlier implementation evidence](../TRACKER.md#t06-correction-and-revalidation). The seven implementation merges cover 129 distinct paths with one byte-identical shared marker. No changes to T00 contracts or decisions.

## Dispatch decisions

| ID | Adjudication | Consequence |
|---|---|---|
| B01 | Base verified above. Count 17 of 25 parent tasks merged. | Pin fresh child cohorts to later approved integration heads descended from this SHA. Revalidate any intervening change. |
| B02 | T06 current admission requires `measurement.proof/4` and per-node logical type evidence. | Correct the stale T11 host instruction. Annotate the historical T12c baseline without rewriting past trials. Preserve all historical bytes, aliases, refusals, exposure, impact assessments and charges. |
| B03 | Accept the [recorded-hold exit](../handoffs/T13.md) as the only Wave 7 exit. | Development and arithmetic evidence only. The qualification catalog stays empty. T14 must be able to consume a hold. A successful implementation does not close I04/I05. |
| B04 | Adopt bounded external **development** evidence. A production locked partition and witnessed attempt need a new negotiated wire revision. | No dummy membership, partition shims, larger codec limits or retroactive reinterpretation of T00. See [migration](CONTRACTS.md#production-migration). |
| B05 | Complete accounting is mandatory. Prespecified observed failures are scored. Missing required evidence blocks adjudication. | Preserve T05's stricter fixture screen unchanged. Apply [separate T13 rules](STATISTICS.md). Post-access ties preserve the result and debit. |
| B06 | Assign independent responsibilities for fixture trust, applicability, statistics, oracle, execution, verification and assembly. | Keep existing T03 role rules, T08 grants, T10 execution restrictions and T11 identities intact. Require separate authorization for production prerequisites. |

## Four independent reviews

Each review inspected the integrated Git object above. These were architecture and methods reviews by separate AI chats, without scientific signatory authority. The primary review checked the disputed paths and numerical examples separately. Scientific citations appear beside the corresponding decisions in [science](SCIENCE.md) and [statistics](STATISTICS.md).

| Review | Finding retained | Qualification or disagreement resolved |
|---|---|---|
| A • statistics | The small-slot assurance shortfall is real. A fixed sample size must satisfy the **joint** plan. | 84,697 is a first individual crossing. Rounding to 85,000 loses it. Use the sum of actual miss probabilities at the proposed common N. Equal shortfall allocation is optional. Freeze K again if intervals are added. |
| B • custody | Two or more assessors fit the T00 signature format, but the existing enrollment logic cannot register that roster. A separate witnessed attempt is missing. | A benchmark can exist without a qualification. It does not confer locked access. A raw artifact can carry many bytes, but cannot replace required membership. Keep v1 unchanged and defer production wire evolution. |
| C • execution | A shared live executor is excluded by several checks. T11 start records and archives cannot prove atomic publication or recovery. | Use one original-context serialized disposable public candidate store per plan, an independently retained development journal floor and a separately tested T08 control. Preserve every exclusion. Defer production orchestration. |
| D • validity | Require imputable measured endpoints, exact consumed design and evidence independent of the candidate. | Paired coding agrees on the arm basis. Independent designs differ. Require invariant true-null component statistics under nuisance perturbations, while permitting legitimate changes to Holm decisions. Singleton families cannot demonstrate a simultaneous partial null. |

## Adversarial review of the consolidated draft

The first consolidated head `9d64d7cdb31b62f7e2e412913d2922107532aa33` received two independent requests for changes. The following corrections are required before dispatch. The draft PR carries the exact subsequent review revisions and dispositions.

| Review | Defect | Required correction |
|---|---|---|
| Architecture | Duplicate writable domain or mismatched candidate identities | One serialized original-context candidate store, Q29 |
| Architecture | Future comparisons included in an earlier seal | Separate observation and adjudication commitments, Q30 |
| Architecture | No attempt predecessor when generation fails | Reserve before generation and support a partial aborted closure, Q31 |
| Architecture | Rollback after access or winner despite a retained debit | Independently retained floor double throughout recovery, Q32 |
| Architecture | Unresolved authority placeholders in a real fixture capture | Closed detached-edge role and separately resolved facts, Q33 |
| Architecture | Parent source scope narrower than child 03 | Explicitly extend the proposed parent allowlist to the new fixture-only custody package |
| Statistical | Correlation across studies contradicts binomial sampling | Independent studies with within-study correlation and refusal of copied units, A32 |
| Statistical | Easiest powered subset could determine K | Mandatory externally fixed cell coverage per allocation, Q34 |
| Statistical | A generator could authenticate its own truth error | Separate primitive-schedule reconstruction by 07, Q35 |
| Statistical | Rounded joint planning assurance | Certified total and a common-N reversal control, Q36 |

## Evidence map for the previous assessment

All paths are pinned to the Wave 7 reference. `B/` means `src/devharness/bio/`, `R/` means `src/devharness/runtime/`, `C/` means `src/devharness/custody/v3/` and `E/` means `evals/reference/`. The references describe the baseline. Proposed files are listed separately in the [plan](PLAN.md).

| Concern | Reproducible evidence | Decision |
|---|---|---|
| Q01 • fabricated success | `E/trials.py:207–254,365–403` and `tests/v3/evaluation/test_trials.py:51–79,233–245` pass a constructed table. | Require actual invocation and result evidence plus independent reconstruction. |
| Q02 • attempt omission | `E/protocol.py:153–163,241–311,347–375` accepts supplied histories for development and calibration. It refuses populated locked cases. | Do not infer freshness from a list of unique identifiers. |
| Q03 • roster | `C/authority/trust.py:19–53`, `R/authority/policy.py:81–90`, `contracts/v3/materialize.py:137,227` and [authority rules](../decisions/threat-model.md#independent-authority). | Separate exact-set roster and current-use checks. |
| Q04 • premises | `B/methods/fisher/candidate.py:17–49`, `tests/v3/t11/test_fisher.py:44–51,109–138`. The observed target is generated from arm labels. | Insensitivity in that example supplies no potential-outcome schedule. |
| Q05 • execution | `C/graph.py:233,594`, `C/reduce.py:200–202,683–686`, `R/storage/access.py:119–125`, `R/investigations/template.py:27–54,208–221` and `R/backends/expression/pins.py:35–67`. | Different templates, environments, verified outputs and authority domains. No direct connection. |
| Q06 • capacity | `contracts/v3/catalog.json:2694–2710,3168–3239,4374–4399`, `C/codec.py:22–24`, `C/graph.py:30–31,54–103`, `C/domain.py:35–38`. | Index immutable objects in bounded slices. Never hide omitted references. |
| Q07 • precision | [R2.1 numerical proposals](../QUALIFICATION.md#proposed-numerical-gates), `E/protocol.py:96–135`, `E/trials.py:80–89`. | Plan separately for statistical confidence and qualification assurance. |
| Q08 • design | `E/design.py:219–262`, `B/estimands/design/matrix.py:60–85,110–139`, `B/design.py:54–80`. | Rebuild exact basis and treatment reference from enrollment. |
| Q09 • ties | `B/estimands/support.py:39–70,82–104`, `B/methods/fisher/statistic.py:44–52`, `E/randomization.py:245–280`. | Blind optimism is a necessary screen. Retain a later valid non-rejection even when the reference grader refuses a wholly unattainable case. |
| Q10 • identity | `B/methods/registry.py:77–100,119–146,161–202`, `R/backends/expression/pins.py:16–65`. | Current registration pins selected modules and a fixture environment. A new native dependency or transitive change requires independent verification. |
| Q11 • missingness | `E/trials.py:246–321,325–362`. Its sentinel is in the first slot. | Do not infer power for a later slot. Count every eligible opportunity. |
| Q12 • reference | `tests/v3/t11/test_reference.py:34–113`, `B/methods/bulk/fit.py:49–92` and [T11 protocol](../tasks/T11/PROTOCOL.md). | Separate upstream conformance, independent equations and scientific truth. |
| Q13 • practical ceiling | `B/estimands/support.py:15–16`, `B/estimands/design/opened.py:95–110`, `B/methods/pseudobulk/membership.py:132–155`. | Do not claim general transcriptome-wide support or silently subset a measured matrix. |
| Q14 • migration | [T06 instructions](../tasks/T06/README.md#revision-4-migration), `B/measurement_v3/model.py:10–16` and `B/measurement_v3/verify.py:19–42`. | Reject pre-v4 and incomplete v4 evidence for current consumption. |

These decisions specify engineering work. They do not authorize deployment, trials, assessment keys or merging a future implementation.
