# Documentation Assets (`docs/`)

Visual documentation assets for DevHarness V2, stored in [`assets/`](assets/).

## Historical workflow maps

The maps preserve the original V2 workflow. Their L2 and L3 paths have been retired under the [V2 evidence policy](v3/wave7/corrective/RETIREMENT.md). Current exploration and explicitly acknowledged, dual-approved confirmatory runs are limited to L1 execution and custody.

| File | Theme | Purpose |
| --- | --- | --- |
| [`assets/workflow-map.gif`](assets/workflow-map.gif) | Light | Monochrome animated DevHarness V2 Epistemic Investigation Graph from `E0` Scope (`design_audit`) and `E1` Intake & DAG (`COUNT-1`, `intake_inspect`) through `E2` Isolated OCI Sandbox / `E4` Calibrated Plan (`plan_freeze`), `GATE 1` Outcome-Blind Design Critic, `E5` Ed25519 Dual-Signer Confirmatory (`kernel_run`), `E3` Falsification probes (`FP-LODO`, `FP-DEPTH`, `FP-NULL`, `FP-AMBIENT`, `FP-COMP`), `GATE 2` Claim Critic + `L3`, `E6` Sealed Synthesis (`package.zip`), `E_ABSTAIN` scientific refusal, and SQLite WAL backtracking (`branch_manage`) & atomic transitive invalidation. |
| [`assets/workflow-map-dark.gif`](assets/workflow-map-dark.gif) | Dark | Dark-mode animated counterpart with identical geometry and timing. |
| [`assets/workflow-map.png`](assets/workflow-map.png) | Light | High-DPI static snapshot of the light workflow map. |
| [`assets/workflow-map-dark.png`](assets/workflow-map-dark.png) | Dark | High-DPI static snapshot of the dark workflow map. |

## Embedding in `README.md`

The root [`README.md`](../README.md) groups the historical G8 animations and static PNGs under a disclosure. Retain the historical label when embedding them.

```html
<details>
<summary>Historical V2 workflow maps · L2 and L3 paths retired</summary>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflow-map-g8-dark.gif" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/workflow-map-g8.gif" />
  <img alt="Historical V2 investigation workflow" src="docs/assets/workflow-map-g8.gif" width="100%" />
</picture>

<sub>Static maps: [Light PNG](docs/assets/workflow-map.png) · [Dark PNG](docs/assets/workflow-map-dark.png)</sub>
</details>
```

Companion Research Studio also renders an interactive React lifecycle & branch backtracking view in [`studio-web/src/components/HarnessLifecycleVisual.tsx`](../studio-web/src/components/HarnessLifecycleVisual.tsx).
