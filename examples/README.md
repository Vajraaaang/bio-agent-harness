# Runnable Examples (`examples/`)

End-to-end RNA-seq walkthroughs driven strictly over the `devharness mcp` STDIO control plane inside isolated temporary `public_only` workspaces.

| Example | Script | Summary |
| --- | --- | --- |
| [`bulk-rnaseq/`](bulk-rnaseq/README.md) | [`run_bulk_example.py`](bulk-rnaseq/run_bulk_example.py) | Confirmatory bulk differential expression (`E0` -> `E1` -> acknowledged L1 `plan_freeze` -> dual Ed25519 `E5` -> `bulk_de` -> `E3` -> `query_table` + `plot_render` + `critic_review(L2)` refusal followed by `critic_review(L1)` -> `E6`). |
| [`single-cell-rnaseq/`](single-cell-rnaseq/README.md) | [`run_scrna_example.py`](single-cell-rnaseq/run_scrna_example.py) | H5AD `layers/counts` auto-discovery, `COUNT-1` custody verification, exploratory `scrna_pseudobulk_dreamlet` run (`operator_acknowledged_l1=True`), and bounded `query_table` readback. |

Both walkthroughs are executed and verified in [`tests/test_examples_and_cli.py`](../tests/test_examples_and_cli.py).
