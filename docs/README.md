# Documentation Assets (`docs/`)

Visual documentation assets for DevHarness V2, stored in [`assets/`](assets/).

## Animated Lifecycle Diagrams

| File | Theme | Purpose |
| --- | --- | --- |
| [`assets/harness-lifecycle-light.svg`](assets/harness-lifecycle-light.svg) | Light | Animated DevHarness V2 architectural flow across `E0` Intake (`COUNT-1`), `E1` Design Audit, `E2` Multistep Transforms, `E3`/`E4` Critic Gate, Backtrack & Fork recovery loop via `branch_manage`, `E5` Dual-Signer Sign-Off, and `E6` Custody-Sealed Report (`clinical_release_allowed = false`). |
| [`assets/harness-lifecycle-dark.svg`](assets/harness-lifecycle-dark.svg) | Dark | Dark-mode counterpart with matching layout and `prefers-color-scheme: dark` palette. |

## Embedding in `README.md`

The root [`README.md`](../README.md) renders both assets via a theme-aware `<picture>` element so GitHub automatically selects the light or dark SVG based on the viewer's color scheme:

```html
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/harness-lifecycle-dark.svg" />
  <img alt="Animated DevHarness V2 lifecycle ..." src="docs/assets/harness-lifecycle-light.svg" width="100%" />
</picture>
```

Companion Research Studio renders an interactive React counterpart of this workflow in [`studio-web/src/components/HarnessLifecycleVisual.tsx`](../studio-web/src/components/HarnessLifecycleVisual.tsx).
