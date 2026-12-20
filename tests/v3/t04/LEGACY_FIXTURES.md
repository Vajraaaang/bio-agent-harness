# Historical retirement controls

These disposable synthetic captures come from unmodified Git revision
`25811ee3e43d78551d3f6c6d7d448edf0a142c01`. The historical L2 values are
test inputs only. No scientific validation, live approval or replay right
follows from the stored tier, the recorded approvals or successful migration.
The test sources pin the source hashes and verify each ZIP or decompressed
SQLite file by SHA-256 before use.

| File | Baseline capture and continuing check |
| --- | --- |
| `legacy-a.zip`, `legacy-b.zip` | Two calls to `tests/v3/t04/test_history.py::history` after daemon close. Read the original failed, abstained and L2 completed runs, signatures, revoked key and stale review. Swap the DAG with a separately verified unrelated history. |
| `legacy-runtime.zip` | Closed workspace at cleanup of `tests/test_runtime_oci_and_daemon.py::test_p0_1_executor_bulk_de_calibration_gate_and_duplicate_staging`. Verify all six outcomes and approvals, including the three original model and COUNT-1 abstentions. The live test checks refusal before dispatch, the same model diagnostics and the acknowledged L1 receipts. |
| `legacy-ledger.sqlite3.gz` | Output of `tests/test_custody_and_security.py::_seed_chained_custody_db`. Restore a separate verified seven-event copy for each existing tamper vector. |
| `legacy-stale.sqlite3.gz` | Same file, `test_e_abstain_and_aim_invalidation_stale_critic_reviews_and_runtime_downgrade`, immediately before the offline stale-flag edit. Check the original 35 events, invalidate without an explicit review edge and independently test the downgraded run against historical replay. |
| `legacy-e1.sqlite3.gz` | Same file, second E1 prefix in `test_stage2_p2_3_verify_chain_rejects_illegal_epistemic_transition_replay`, before the invalid E5 edit. Replay must detect the missing frozen plan. The corresponding post-cutover edit must fail the retirement check. |

The ZIP members retain original file modes. Each separate `signers.json`
contains only the public plan signers for that workspace. No private key
is retained. All fault injection uses temporary copies. The current MCP
and custody positives create fresh, independently approved L1 plans.
