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
