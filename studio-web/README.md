# Companion Research Studio Web Frontend (`studio-web/`)

React 19 + TypeScript + Vite 6 + Tailwind CSS frontend for the offline loopback Companion Research Studio (`devharness studio --workspace <ws>`).

## Features & Views

- **Report-First Tabs (`src/App.tsx`):** `Overview` (`ReportOverview`), `Findings` (`ResultsTable` + `VolcanoECharts` + `EmbeddingDeckGL`), `Workflows` (`WorkflowsPanel` + `WorkflowGraph`), `Figures` (`FiguresGallery` + `PlotlyFigureCard` using offline `plotly-strict`), `Code` (`CodePanel`), and `Evidence` (`EvidencePanel`), paired with `HarnessLifecycleVisual`.
- **Dual Mode Support:** Read-only custody-verified report browsing on `public_only` workspaces (`403 READ_ONLY_STUDIO` on mutations) and full offline interactive session workflows on `private_offline` workspaces.
- **Security & Performance Budget:** Exchanges 30-second single-use bootstrap codes at `POST /api/bootstrap` for an `HttpOnly`, `SameSite=Strict` session cookie, avoids inline eval under strict nonce CSP, lazy-loads ECharts and Deck.gl chunks, and enforces a **`< 350 KB` gzipped initial shell budget** in CI ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)).

## Development & Build Commands

Built output targets [`../src/devharness/interfaces/studio_static/`](../src/devharness/interfaces/README.md) (`vite.config.ts`: `outDir: "../src/devharness/interfaces/studio_static"`, `emptyOutDir: true`).

```sh
cd studio-web
npm ci
npm run dev        # Local Vite dev server
npm run typecheck  # tsc --noEmit
npm test           # Vitest + Testing Library + axe-core accessibility tests
npm run build      # Compiles into ../src/devharness/interfaces/studio_static
```

## RET-04 verification scope

The [retirement contract](../docs/v3/wave7/corrective/RETIREMENT.md) at `25811ee3e43d78551d3f6c6d7d448edf0a142c01` limits new V2 evidence to execution and custody. These are offline software controls. No scientific estimate is accepted by this UI check. The synthetic browser fixture declares eight units in two arms across two batches, 20 features and a single arm contrast with batch adjustment. Neither biological independence nor calibration is inferred. The seeded 30,000-feature display and 100,000-point embedding are separate interaction fixtures.

| Control | Expected positive | Expected refusal or limit |
| --- | --- | --- |
| RET-03/04 · Studio plan and run POSTs, live Playwright | Fresh L1 acknowledgement for each action, dual approval of the plan and revision, receipt, L1 review and seal | No inherited acknowledgement, no single-signer E5, no unacknowledged execution |
| RET-04 · Studio review and export POSTs, private workflow and tuple tests | Linked L1 output and exploratory export, with receipt and session checks | L2/L3 veto with retirement hold, no elevation through a sealed aim or header override |
| RET-04 · Overview, Evidence, figures and package | L1 execution label, linked findings and offline ZIP with clinical release disabled | Historical L2/L3 records retain their original tier without current badges or prospective authority |

The Studio client presents the decision. Custody, runtime and interface services enforce it. Scientific adequacy, failed-family adjudication, trust and historical integrity require separate controls at those boundaries.
