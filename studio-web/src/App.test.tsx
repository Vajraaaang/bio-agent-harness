import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import CodePanel from "./components/CodePanel";
import EmbeddingDeckGL from "./components/EmbeddingDeckGL";
import EvidencePanel from "./components/EvidencePanel";
import HarnessLifecycleVisual from "./components/HarnessLifecycleVisual";
import PlotlyFigureCard from "./components/PlotlyFigureCard";
import ReportOverview from "./components/ReportOverview";
import ResultsTable from "./components/ResultsTable";
import VolcanoECharts, {
  escapeHtml,
  formatVolcanoTooltip,
} from "./components/VolcanoECharts";
import WorkflowGraph from "./components/WorkflowGraph";
import type {
  EmbeddingPayload,
  ReportFigureCard,
  ReportMethodItem,
  SessionReportPayload,
  VolcanoColumns,
} from "./types";

const mockSetOption = vi.fn();
const mockOn = vi.fn();
const mockDispose = vi.fn();
const mockResize = vi.fn();

vi.mock("echarts", () => ({
  init: vi.fn(() => ({
    setOption: mockSetOption,
    on: mockOn,
    resize: mockResize,
    dispose: mockDispose,
  })),
}));

afterEach(() => {
  vi.restoreAllMocks();
  mockSetOption.mockClear();
  mockOn.mockClear();
  mockDispose.mockClear();
  mockResize.mockClear();
});

describe("Companion Research Studio", () => {
  it("renders clinical_release_allowed=false banner and accessible bootstrap gate", async () => {
    HTMLCanvasElement.prototype.getContext = (() => null) as unknown as typeof HTMLCanvasElement.prototype.getContext;
    const { container } = render(<App />);
    expect(screen.getByTestId("clinical-banner")).toHaveTextContent(
      "clinical_release_allowed=false",
    );
    expect(screen.getByLabelText("Bootstrap Code")).toBeInTheDocument();

    const results = await axe.run(container);
    const severe = results.violations.filter(
      (v) => v.impact === "serious" || v.impact === "critical",
    );
    expect(severe).toEqual([]);
  });

  it("renders real backend embedding payload via Canvas2D fallback without synthetic generation", () => {
    const fillRect = vi.fn();
    HTMLCanvasElement.prototype.getContext = ((kind: string) =>
      kind === "2d"
        ? {
            clearRect: vi.fn(),
            fillRect,
            fillStyle: "",
          }
        : null) as unknown as typeof HTMLCanvasElement.prototype.getContext;

    const payload: EmbeddingPayload = {
      ok: true,
      artifact_id: "art_umap",
      total_rows: 3,
      returned_rows: 3,
      x_col: "umap_1",
      y_col: "umap_2",
      color_col: "cluster",
      clusters: ["T_cell", "B_cell"],
      x: [-1.2, 0.4, 1.5],
      y: [0.3, -0.8, 0.9],
      cluster_codes: [0, 1, 0],
      clinical_release_allowed: false,
    };

    render(<EmbeddingDeckGL payload={payload} />);
    expect(screen.getByTestId("embedding-renderer")).toHaveTextContent("Renderer: canvas2d");
    expect(screen.getByText(/3 points/i)).toBeInTheDocument();
    expect(fillRect).toHaveBeenCalled();

    render(<EmbeddingDeckGL payload={null} />);
    expect(screen.getByText("No embedding artifact in session")).toBeInTheDocument();
  });

  it("clears Canvas2D when payload transitions to null or empty and guards missing arrays", () => {
    const clearRect = vi.fn();
    const fillRect = vi.fn();
    HTMLCanvasElement.prototype.getContext = ((kind: string) =>
      kind === "2d"
        ? {
            clearRect,
            fillRect,
            fillStyle: "",
          }
        : null) as unknown as typeof HTMLCanvasElement.prototype.getContext;

    const populated: EmbeddingPayload = {
      ok: true,
      artifact_id: "art_umap_s1",
      total_rows: 2,
      returned_rows: 2,
      x_col: "umap_1",
      y_col: "umap_2",
      color_col: "cluster",
      clusters: ["T_cell"],
      x: [0.1, 1.2],
      y: [-0.4, 0.7],
      cluster_codes: [0, 0],
      clinical_release_allowed: false,
    };

    const { rerender } = render(<EmbeddingDeckGL payload={populated} />);
    expect(fillRect).toHaveBeenCalled();

    // Switching payload -> null must clear Canvas2D without drawing points
    clearRect.mockClear();
    fillRect.mockClear();
    rerender(<EmbeddingDeckGL payload={null} />);
    expect(clearRect).toHaveBeenCalledWith(0, 0, 800, 320);
    expect(fillRect).not.toHaveBeenCalled();

    // Switching back to populated then to empty x: [] must clear Canvas2D
    rerender(<EmbeddingDeckGL payload={populated} />);
    clearRect.mockClear();
    fillRect.mockClear();
    rerender(
      <EmbeddingDeckGL
        payload={{ ...populated, total_rows: 0, returned_rows: 0, x: [], y: [], cluster_codes: [] }}
      />,
    );
    expect(clearRect).toHaveBeenCalledWith(0, 0, 800, 320);
    expect(fillRect).not.toHaveBeenCalled();

    // Malformed payload with missing x/y/clusters/cluster_codes must not throw and must clear Canvas2D
    clearRect.mockClear();
    const malformed = {
      ok: true,
      artifact_id: "art_bad",
      total_rows: 1,
      returned_rows: 0,
      x_col: "umap_1",
      y_col: "umap_2",
      color_col: null,
      clinical_release_allowed: false,
    } as unknown as EmbeddingPayload;
    expect(() => rerender(<EmbeddingDeckGL payload={malformed} />)).not.toThrow();
    expect(clearRect).toHaveBeenCalledWith(0, 0, 800, 320);
  });

  it("supports server-backed sorting and pagination callbacks in ResultsTable", () => {
    const onSortChange = vi.fn();
    const onPageChange = vi.fn();
    render(
      <ResultsTable
        rows={[{ feature_id: "TP53", effect: 2.4, p_value: 1e-4, q_value: 4e-4 }]}
        totalRows={300}
        matchedRows={250}
        offset={0}
        limit={100}
        orderBy="q_value"
        desc={false}
        search=""
        onSearchChange={vi.fn()}
        onSortChange={onSortChange}
        onPageChange={onPageChange}
        selectedFeature={null}
        onSelectFeature={vi.fn()}
      />,
    );
    expect(screen.getByTestId("table-total-count")).toHaveTextContent("300 genes (250 matched)");
    fireEvent.click(screen.getByRole("button", { name: "log2FC" }));
    expect(onSortChange).toHaveBeenCalledWith("effect", true);
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(onPageChange).toHaveBeenCalledWith(100);
  });

  it("escapes HTML special characters in VolcanoECharts tooltip and guards missing arrays", async () => {
    const xssFeature = `<img src=x onerror=alert(1)> & "quote" 'single'`;
    expect(escapeHtml(xssFeature)).toBe(
      "&lt;img src=x onerror=alert(1)&gt; &amp; &quot;quote&quot; &#39;single&#39;",
    );

    const formatted = formatVolcanoTooltip({ data: [2.5, 4.0, xssFeature] });
    expect(formatted).toContain(
      "&lt;img src=x onerror=alert(1)&gt; &amp; &quot;quote&quot; &#39;single&#39;",
    );
    expect(formatted).not.toContain("<img");
    expect(formatted).toContain("log2FC: 2.50");
    expect(formatted).toContain("-log10(q): 4.00");
    expect(formatVolcanoTooltip({})).toBe("");

    // Render VolcanoECharts with XSS feature_id and verify actual ECharts tooltip formatter option
    const validCols: VolcanoColumns = {
      total_rows: 1,
      returned_rows: 1,
      feature_id: [xssFeature],
      effect: [1.75],
      q_value: [1e-3],
    };
    const { rerender } = render(
      <VolcanoECharts columns={validCols} selectedFeature={null} onSelectFeature={vi.fn()} />,
    );
    expect(screen.getByTestId("volcano-count")).toHaveTextContent("Plotted genes: 1");
    await waitFor(() => expect(mockSetOption).toHaveBeenCalled());

    const lastOpt = mockSetOption.mock.calls.at(-1)?.[0] as {
      tooltip?: { formatter?: (p: { data?: [number, number, string] }) => string };
    };
    expect(typeof lastOpt.tooltip?.formatter).toBe("function");
    const renderedTip = lastOpt.tooltip?.formatter?.({ data: [1.75, 3.0, xssFeature] }) ?? "";
    expect(renderedTip).toContain("&lt;img src=x onerror=alert(1)&gt;");
    expect(renderedTip).not.toContain("<img");

    // Non-DE artifacts with missing/undefined arrays must never throw
    rerender(
      <VolcanoECharts
        columns={{ total_rows: 5, returned_rows: 5 }}
        selectedFeature={null}
        onSelectFeature={vi.fn()}
      />,
    );
    expect(screen.getByTestId("volcano-count")).toHaveTextContent("Plotted genes: 0");

    rerender(
      <VolcanoECharts
        columns={{ total_rows: 2, returned_rows: 2, feature_id: ["G1", "G2"] }}
        selectedFeature={null}
        onSelectFeature={vi.fn()}
      />,
    );
    expect(screen.getByTestId("volcano-count")).toHaveTextContent("Plotted genes: 0");
  });

  it("resets planParamsJson, newAimId, newAimQuestion, tableOrderBy, and tableDesc across session switch, create, and logout", async () => {
    let isAuthed = true;
    const sessions = [
      { session_id: "s_1", title: "Session 1", workspace_mode: "private_offline", revision: 1 },
      { session_id: "s_2", title: "Session 2", workspace_mode: "private_offline", revision: 1 },
    ];
    const tableRequestUrls: string[] = [];

    const jsonResp = (data: unknown, status = 200) =>
      new Response(JSON.stringify(data), {
        status,
        headers: { "Content-Type": "application/json" },
      });

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const method = (init?.method ?? "GET").toUpperCase();

      if (url === "/api/health") {
        return jsonResp({
          ok: true,
          status: "ok",
          authenticated: isAuthed,
          workspace_mode: "private_offline",
          clinical_release_allowed: false,
        });
      }
      if (url === "/api/bootstrap" && method === "POST") {
        isAuthed = true;
        return jsonResp({ ok: true, authenticated: true, workspace_mode: "private_offline" });
      }
      if (url === "/api/logout" && method === "POST") {
        isAuthed = false;
        return jsonResp({ ok: true });
      }
      if (url === "/api/workspace") {
        return jsonResp({
          ok: true,
          workspace_id: "ws_test",
          workspace_mode: "private_offline",
          ledger_verified: true,
          ledger_events: 4,
          ledger_head_sha256: "a".repeat(64),
          dag_verified: true,
          dag_nodes: 2,
          clinical_release_allowed: false,
        });
      }
      if (url === "/api/sessions" && method === "GET") {
        return jsonResp({ sessions });
      }
      if (url === "/api/sessions" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          session_id: string;
          title?: string;
        };
        const created = {
          session_id: body.session_id,
          title: body.title ?? body.session_id,
          workspace_mode: "private_offline",
          revision: 1,
        };
        sessions.push(created);
        return jsonResp({ ok: true, session: created });
      }
      if (url.includes("/table/") && url.includes("format=volcano_columns")) {
        return jsonResp({
          total_rows: 1,
          returned_rows: 1,
          feature_id: ["TP53"],
          effect: [2.1],
          q_value: [0.001],
        });
      }
      if (url.includes("/table/")) {
        tableRequestUrls.push(url);
        return jsonResp({
          total_rows: 1,
          matched_rows: 1,
          rows: [{ feature_id: "TP53", effect: 2.1, p_value: 0.0005, q_value: 0.001 }],
        });
      }
      if (url.endsWith("/report")) {
        const sid = decodeURIComponent(url.replace("/api/sessions/", "").split("/")[0]);
        const found = sessions.find((s) => s.session_id === sid) ?? sessions[0];
        const historical = sid === "s_2";
        const tier = historical ? "L2" : "L1";
        const label = historical ? "L2 · Calibrated" : "L1 · Execution verified";
        return jsonResp({
          ok: true,
          read_only: false,
          workspace_mode: "private_offline",
          workspace_id: "ws_test",
          session: found,
          headline: `Question for ${sid}`,
          subtitle_datasets: [`counts_${sid}.h5ad`],
          kpis: {
            outcome: "Completed",
            evidence_tier: tier,
            evidence_label: label,
            evidence_provisional: false,
            datasets: 1,
            completed_analyses: 1,
            figures: 1,
            verified_citations: 1,
          },
          data_and_design: {
            datasets: [
              {
                artifact_id: `art_in_${sid}`,
                name: `counts_${sid}.h5ad`,
                format: "H5AD",
                n_obs: 1200,
                n_vars: 2000,
                representation: "Raw integer counts (COUNT-1)",
                measurement_class: "raw_integer_counts",
                count_1_verified: true,
                size_bytes: 2048,
                sha256: "c".repeat(64),
              },
            ],
            design_and_estimand: "Two-arm log2FC across biological donors.",
            artifact_inventory: [
              {
                artifact_id: `art_in_${sid}`,
                name: `counts_${sid}.h5ad`,
                relative_path: `data/counts_${sid}.h5ad`,
                format: "h5ad",
                measurement_class: "raw_integer_counts",
                count_1_verified: true,
                source_lane: "intake",
                size_bytes: 2048,
                sha256: "c".repeat(64),
                created_at: "2026-12-07T00:00:00Z",
              },
            ],
          },
          questions: [
            {
              aim_id: "aim_1",
              kind: "bulk_de",
              question: `Question for ${sid}`,
              estimand: "log2FC",
              claim_type: "differential_expression",
              epistemic_state: "E6",
              claim_tier: tier,
              disposition: "sealed",
              blocking_gates: [],
            },
          ],
          methods: [
            {
              plan_id: "plan-1",
              aim_id: "aim_1",
              kernel_id: "bulk_de",
              purpose: "confirmatory",
              execution_lane: "tier1_curated",
              calibration_status: historical ? "calibrated_L2" : "operator_acknowledged_L1",
              plan_sha256: "d".repeat(64),
              code_sha256: null,
              parameters: { formula: "~ arm + batch" },
              created_at: "2026-12-07T00:00:00Z",
            },
          ],
          findings_and_figures: {
            runs: [
              {
                run_id: "run-1",
                plan_id: "plan-1",
                status: "completed",
                backend: "local_tier1",
                evidence_tier: tier,
                receipt_sha256: "e".repeat(64),
                error: null,
                created_at: "2026-12-07T00:00:00Z",
                updated_at: "2026-12-07T00:00:00Z",
              },
            ],
            figures: [
              {
                artifact_id: "plt_1",
                plot_id: "plt_1",
                title: "DE Volcano Summary",
                chart_type: "volcano",
                format: "png",
                universe: 2000,
                unit: 8,
                evidence_level: tier,
                epistemic_status: historical ? "confirmatory" : "exploratory",
                figure_sha256: "f".repeat(64),
                provenance_sha256: "a".repeat(64),
                url: `/api/sessions/${sid}/figures/plt_1`,
              },
            ],
            tables: [],
            table_previews: [
              {
                artifact_id: `art_de_${sid}`,
                name: `de_${sid}.parquet`,
                total_rows: 1,
                total_columns: 4,
                columns: ["feature_id", "effect", "p_value", "q_value"],
                rows: [{ feature_id: "TP53", effect: 2.1, p_value: 0.0005, q_value: 0.001 }],
              },
            ],
          },
          conclusions_and_uncertainty: {
            highest_evidence_tier: tier,
            evidence_label: label,
            evidence_provisional: false,
            evidence_ladder: [
              { tier, label, current: true, representable: true, description: "Recorded scope" },
            ],
            stopping: { recommended: "seal_e6", reasons: [] },
            abstained_aims: [],
            reviews: [
              {
                review_id: "rev-1",
                aim_id: "aim_1",
                run_id: "run-1",
                verdict: "PASS",
                claim_tier: tier,
                stale: false,
                holds: [],
                report_sha256: "1".repeat(64),
                created_at: "2026-12-07T00:00:00Z",
              },
            ],
            unmet_gates: [],
            clinical_release_allowed: false,
          },
          references: {
            citations: [
              {
                title: "Motor Neuron Reference Atlas",
                authors: "Doe et al.",
                year: "2024",
                journal: "Nature",
                identifier: "10.1000/mn",
                url: "https://doi.org/10.1000/mn",
                provider: "europepmc",
              },
            ],
            custody: {
              ledger_verified: true,
              ledger_events: 4,
              ledger_head_sha256: "a".repeat(64),
              dag_verified: true,
              dag_nodes: 2,
              approvals: [],
            },
          },
          clinical_release_allowed: false,
        });
      }
      if (url.startsWith("/api/sessions/")) {
        const sid = decodeURIComponent(url.replace("/api/sessions/", "").split("/")[0]);
        const found = sessions.find((s) => s.session_id === sid) ?? sessions[0];
        return jsonResp({
          ok: true,
          session: found,
          aims: [],
          artifacts: [
            {
              artifact_id: `art_de_${sid}`,
              relative_path: `data/de_${sid}.parquet`,
              sha256: "b".repeat(64),
              format: "parquet",
              measurement_class: "derived_result",
              count_1_verified: 0,
              source_lane: "tier1_curated",
            },
          ],
          plans: [],
          runs: [],
          reviews: [],
          clinical_release_allowed: false,
        });
      }
      return jsonResp({ error: `Unhandled ${method} ${url}` }, 404);
    });

    const { container } = render(<App />);

    // Default Overview loads report-first with KPI cards, datasets table, Export Package (.zip), and Appearance
    expect(await screen.findByTestId("report-overview")).toBeInTheDocument();
    expect(screen.getByTestId("kpi-outcome")).toHaveTextContent("Completed");
    expect(screen.getByTestId("kpi-evidence")).toHaveTextContent("L1 · Execution verified");
    expect(screen.getByText("Current")).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "counts_s_1.h5ad" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Export Package (.zip)" })).toHaveAttribute(
      "href",
      "/api/sessions/s_1/package.zip",
    );

    // Accessibility check in dark and light Appearance modes
    const appearanceSelect = screen.getByLabelText("Appearance");
    fireEvent.change(appearanceSelect, { target: { value: "dark" } });
    expect(document.documentElement.dataset.theme).toBe("dark");
    const darkAxe = await axe.run(container);
    expect(darkAxe.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);

    fireEvent.change(appearanceSelect, { target: { value: "light" } });
    expect(document.documentElement.dataset.theme).toBe("light");
    const lightAxe = await axe.run(container);
    expect(lightAxe.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);

    // Open Sessions drawer and Workflows tab
    fireEvent.click(screen.getByRole("button", { name: /Sessions/ }));
    const sessionSelect = await screen.findByLabelText("Active Session");
    await waitFor(() => expect(sessionSelect).toHaveValue("s_1"));

    const workflowsTab = screen.getByRole("tab", { name: "Workflows" });
    fireEvent.mouseDown(workflowsTab, { button: 0 });
    fireEvent.click(workflowsTab);

    const freezeAck = await screen.findByLabelText("I acknowledge L1 only for this freeze");
    const runAck = screen.getByLabelText("I acknowledge L1 only for this run");
    expect(freezeAck).not.toBeChecked();
    expect(runAck).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Freeze Plan" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Submit Kernel Run" })).toBeDisabled();
    fireEvent.click(freezeAck);
    expect(screen.getByRole("button", { name: "Freeze Plan" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Submit Kernel Run" })).toBeDisabled();

    // Populate session-scoped inputs on s_1
    fireEvent.change(await screen.findByLabelText("Parameters JSON"), {
      target: { value: '{"expression":"data/s1_private.csv"}' },
    });
    expect(freezeAck).not.toBeChecked();
    fireEvent.click(runAck);
    expect(runAck).toBeChecked();
    fireEvent.change(screen.getByLabelText("Plan ID (for run)"), { target: { value: "other" } });
    expect(runAck).not.toBeChecked();
    fireEvent.change(screen.getByLabelText("Aim ID"), {
      target: { value: "aim_s1_draft" },
    });
    fireEvent.change(screen.getByLabelText("Research Question"), {
      target: { value: "Private s1 question?" },
    });

    // Switch to Findings tab and change table sort order to effect DESC
    const findingsTab = screen.getByRole("tab", { name: "Findings" });
    fireEvent.mouseDown(findingsTab, { button: 0 });
    fireEvent.click(findingsTab);
    const sortBtn = await screen.findByRole("button", { name: "log2FC" });
    fireEvent.click(sortBtn);

    await waitFor(() => {
      expect(
        tableRequestUrls.some(
          (u) =>
            u.includes("/api/sessions/s_1/table/art_de_s_1") &&
            u.includes("order_by=effect") &&
            u.includes("desc=true"),
        ),
      ).toBe(true);
    });

    // Switch to s_2: must clear table sort state and session form inputs
    fireEvent.change(sessionSelect, { target: { value: "s_2" } });
    await waitFor(() => {
      expect(
        tableRequestUrls.some(
          (u) =>
            u.includes("/api/sessions/s_2/table/art_de_s_2") &&
            u.includes("order_by=q_value") &&
            !u.includes("desc=true"),
        ),
      ).toBe(true);
    });

    fireEvent.mouseDown(workflowsTab, { button: 0 });
    fireEvent.click(workflowsTab);
    expect(await screen.findByLabelText("Parameters JSON")).toHaveValue("{}");
    expect(screen.getByLabelText("Aim ID")).toHaveValue("");
    expect(screen.getByLabelText("Research Question")).toHaveValue("");

    const overview = screen.getByRole("tab", { name: "Overview" });
    fireEvent.mouseDown(overview, { button: 0 });
    fireEvent.click(overview);
    expect(await screen.findByTestId("kpi-evidence")).toHaveTextContent("Historical only · L2 · Calibrated");
    expect(screen.queryByText("Current")).not.toBeInTheDocument();
    expect(screen.queryByText(/Highest supported tier/)).not.toBeInTheDocument();
    expect(screen.getByText(/Historical only · calibrated_L2/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Export Package (.zip)" })).not.toBeInTheDocument();
    fireEvent.mouseDown(workflowsTab, { button: 0 });
    fireEvent.click(workflowsTab);

    // Populate inputs on s_2, then create s_3: must reset all form inputs
    fireEvent.change(screen.getByLabelText("Parameters JSON"), {
      target: { value: '{"expression":"data/s2_leak.csv"}' },
    });
    fireEvent.change(screen.getByLabelText("Aim ID"), {
      target: { value: "aim_s2_draft" },
    });
    fireEvent.change(screen.getByLabelText("Research Question"), {
      target: { value: "Private s2 question?" },
    });
    fireEvent.click(screen.getByLabelText("I acknowledge L1 only for this freeze"));
    fireEvent.change(screen.getByLabelText("New Session ID"), { target: { value: "s_3" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Session" }));

    await screen.findByText("Created session s_3");
    expect(screen.getByLabelText("I acknowledge L1 only for this freeze")).not.toBeChecked();
    expect(screen.getByLabelText("Parameters JSON")).toHaveValue("{}");
    expect(screen.getByLabelText("Aim ID")).toHaveValue("");
    expect(screen.getByLabelText("Research Question")).toHaveValue("");

    // Populate inputs on s_3, logout, then re-authenticate: must stay cleanly reset
    fireEvent.change(screen.getByLabelText("Parameters JSON"), {
      target: { value: '{"expression":"data/s3_logout_leak.csv"}' },
    });
    fireEvent.change(screen.getByLabelText("Aim ID"), {
      target: { value: "aim_s3_logout" },
    });
    fireEvent.change(screen.getByLabelText("Research Question"), {
      target: { value: "Logout leak question?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Logout" }));

    const codeInput = await screen.findByLabelText("Bootstrap Code");
    fireEvent.change(codeInput, { target: { value: "boot-123" } });
    fireEvent.click(screen.getByRole("button", { name: "Verify & Open Studio" }));

    await screen.findByTestId("report-overview");
    const workflowsTabAfterLogin = screen.getByRole("tab", { name: "Workflows" });
    fireEvent.mouseDown(workflowsTabAfterLogin, { button: 0 });
    fireEvent.click(workflowsTabAfterLogin);
    expect(await screen.findByLabelText("Parameters JSON")).toHaveValue("{}");
    expect(screen.getByLabelText("Aim ID")).toHaveValue("");
    expect(screen.getByLabelText("Research Question")).toHaveValue("");
  });

  it("renders ReportOverview with key findings, natural stage sorting, percentages, Plotly figures, trajectory, clickable DOIs, and zero axe violations", async () => {
    const richReport: SessionReportPayload = {
      ok: true,
      read_only: true,
      workspace_mode: "public_only",
      workspace_id: "ws_mn",
      session: {
        session_id: "mouse-motor-neuron-e09-e11",
        title: "Mouse motor-neuron transcription across E9, E10 and E11",
        workspace_mode: "public_only",
        revision: 41,
      },
      headline: "How does detected transcription in mouse motor-neuron lineage cells change across E9, E10 and E11?",
      subtitle_datasets: ["e10_integrated.h5ad", "e09_integrated.h5ad", "e11_integrated.h5ad"],
      executive_summary: {
        lead: "Cholinergic and synaptic marker detection rose across E9, E10, and E11 while early differentiation declined.",
        scope_note: "Exploratory L1 descriptive execution evidence only; embryo identities were unavailable.",
        specification_note: "User supplied three public H5ADs and E9/E10/E11 question.",
        seal_summary: "Sealed at E6/L1 after independent critic pass.",
      },
      key_findings: [
        {
          id: "kf-1",
          label: "Cholinergic machinery",
          headline_value: "15.0% → 30.1% → 62.9%",
          detail: "Capture-weighted positive detection of Chat, Slc18a3, and Slc5a7.",
          category: "primary",
          evidence_level: "L1",
          source_artifact_id: "t2_findings",
        },
        {
          id: "kf-2",
          label: "E10 to E11 matched neuroblasts",
          headline_value: "+14.6 pp cholinergic",
          detail: "2 E10 and 2 E11 captures overlap in chemistry, flowcell, and depth strata.",
          category: "sensitivity",
          evidence_level: "L1",
          source_artifact_id: "t2_findings",
        },
      ],
      verification_checks: [
        {
          check: "Stage marker crosswalk",
          outcome: "PASS",
          detail: "All 15 markers matched unique Ensembl IDs across E9, E10, and E11.",
          source_artifact_id: "t2_verif",
        },
      ],
      branches: [
        {
          branch_id: "mouse-motor-neuron-e09-e11:main",
          parent_branch_id: null,
          title: "Main descriptive trajectory",
          status: "active",
          created_at: "2026-12-08T04:08:41Z",
          is_main: true,
          aim_ids: ["motor-neuron-stage-detection"],
          run_ids: ["run-1"],
        },
        {
          branch_id: "mouse-motor-neuron-e09-e11:embryo-de",
          parent_branch_id: "mouse-motor-neuron-e09-e11:main",
          title: "Embryo-level DE attempt",
          status: "retired",
          created_at: "2026-12-08T04:09:00Z",
          is_main: false,
          aim_ids: ["motor-neuron-embryo-level-de"],
          run_ids: [],
        },
      ],
      workflow_graph: {
        steps: [
          {
            step_index: 1,
            run_id: "run-1",
            plan_id: "plan-1",
            step_name: "Stage marker detection",
            branch_id: "mouse-motor-neuron-e09-e11:main",
            parent_run_id: null,
            aim_id: "motor-neuron-stage-detection",
            kernel_id: "exploratory_python",
            execution_lane: "tier2_exploratory",
            purpose: "exploratory",
            status: "completed",
            evidence_tier: "L1",
            is_failed_attempt: false,
            input_artifact_ids: ["motor_e09", "motor_e10", "motor_e11"],
            output_artifact_ids: ["t2_stage"],
            code_sha256: "a".repeat(64),
            receipt_sha256: "b".repeat(64),
            error: null,
            created_at: "2026-12-08T04:10:15Z",
          },
          {
            step_index: 2,
            run_id: "run-fail",
            plan_id: "plan-fail",
            step_name: "Failed retry",
            branch_id: "mouse-motor-neuron-e09-e11:main",
            parent_run_id: "run-1",
            aim_id: null,
            kernel_id: "exploratory_python",
            execution_lane: "tier2_exploratory",
            purpose: "exploratory",
            status: "failed",
            evidence_tier: "none",
            is_failed_attempt: true,
            input_artifact_ids: ["t2_stage"],
            output_artifact_ids: [],
            code_sha256: "c".repeat(64),
            receipt_sha256: "d".repeat(64),
            error: "PermissionError: blocked",
            created_at: "2026-12-08T04:11:00Z",
          },
        ],
        lineage_edges: [
          {
            parent_artifact_id: "motor_e09",
            child_artifact_id: "t2_stage",
            relation: "derived_from",
            count_1_verified: false,
          },
        ],
        dependency_edges: [],
        transitions: [
          {
            seq: 10,
            aim_id: "motor-neuron-stage-detection",
            from_state: "E2",
            to_state: "E6",
            claim_tier: "L1",
            disposition: "sealed",
            reason: "Critic passed L1 scope",
            run_id: "run-1",
            review_id: "rev-1",
            created_at: "2026-12-08T04:11:37Z",
          },
        ],
        backtracks: [
          {
            branch_id: "mouse-motor-neuron-e09-e11:embryo-de",
            parent_branch_id: "mouse-motor-neuron-e09-e11:main",
            title: "Embryo-level DE attempt",
            reason: "Stage-plus-capture design rank deficient (27/29)",
            created_at: "2026-12-08T04:09:10Z",
          },
        ],
      },
      kpis: {
        outcome: "Completed",
        evidence_tier: "L1",
        evidence_label: "L1 · Execution verified",
        evidence_tier_label: "Exploratory (L1 of 4)",
        evidence_provisional: false,
        datasets: 3,
        completed_analyses: 1,
        failed_runs: 1,
        branches: 2,
        backtracks: 1,
        figures: 1,
        verified_citations: 1,
      },
      data_and_design: {
        datasets: [
          {
            artifact_id: "motor_e10",
            name: "e10_integrated.h5ad",
            format: "H5AD",
            n_obs: 29409,
            n_vars: 27295,
            representation: "Stored counts layer (unverified ancestry)",
            selected_layer: "layers/counts",
            measurement_class: "continuous_normalized",
            count_1_verified: false,
            size_bytes: 3258819518,
            sha256: "1".repeat(64),
          },
          {
            artifact_id: "motor_e09",
            name: "e09_integrated.h5ad",
            format: "H5AD",
            n_obs: 20821,
            n_vars: 27027,
            representation: "Stored counts layer (unverified ancestry)",
            selected_layer: "layers/counts",
            measurement_class: "continuous_normalized",
            count_1_verified: false,
            size_bytes: 2232964761,
            sha256: "2".repeat(64),
          },
        ],
        design_and_estimand: "Full untruncated design note covering capture weighting and sensitivity rules.",
        artifact_inventory: [
          {
            artifact_id: "motor_e09",
            name: "e09_integrated.h5ad",
            relative_path: "public_motor_neuron/e09_integrated.h5ad",
            format: "h5ad",
            measurement_class: "continuous_normalized",
            count_1_verified: false,
            source_lane: "intake",
            role: "input",
            size_bytes: 2232964761,
            sha256: "2".repeat(64),
            created_at: "2026-12-08T04:08:51Z",
          },
          {
            artifact_id: "t2_stage",
            name: "stage_summary.csv",
            relative_path: ".devharness-daemon/tier2_outputs/run-1/stage_summary.csv",
            format: "csv",
            measurement_class: "derived_result",
            count_1_verified: false,
            source_lane: "tier2_exploratory",
            role: "table",
            size_bytes: 920,
            sha256: "3".repeat(64),
            created_at: "2026-12-08T04:10:15Z",
          },
        ],
      },
      questions: [
        {
          aim_id: "motor-neuron-stage-detection",
          kind: "descriptive",
          question: "How does detected transcription change across E9, E10 and E11?",
          estimand: "Capture-weighted marker panel detection.",
          claim_type: "correlative_program",
          epistemic_state: "E6",
          claim_tier: "L1",
          disposition: "sealed",
          blocking_gates: [],
        },
      ],
      methods: [
        {
          plan_id: "plan-1",
          aim_id: "motor-neuron-stage-detection",
          kernel_id: "exploratory_python",
          step_index: 1,
          step_name: "Stage marker detection",
          purpose: "exploratory",
          execution_lane: "tier2_exploratory",
          calibration_status: "uncalibrated_L1",
          plan_sha256: "a".repeat(64),
          code_sha256: "b".repeat(64),
          parameters: {},
          inline_code_preview: "import pandas as pd\nprint('hello stage summary')\n",
          inline_code_truncated: false,
          run_id: "run-1",
          run_status: "completed",
          is_failed_attempt: false,
          created_at: "2026-12-08T04:10:15Z",
        },
      ],
      findings_and_figures: {
        runs: [],
        primary_runs: [],
        execution_diagnostics: [
          {
            run_id: "run-fail",
            plan_id: "plan-fail",
            status: "failed",
            backend: "oci:docker",
            evidence_tier: "none",
            receipt_sha256: null,
            error: "PermissionError: blocked",
            is_failed_attempt: true,
            created_at: "2026-12-08T04:11:00Z",
            updated_at: "2026-12-08T04:11:00Z",
          },
        ],
        figures: [
          {
            artifact_id: "plt_stage",
            plot_id: "plt_stage",
            title: "Marker panel detection by stage (%)",
            caption: "Equal-capture mean detection across E9, E10, and E11.",
            chart_type: "line",
            format: "png",
            universe: 4,
            unit: 26,
            unit_label: "26 technical captures",
            evidence_level: "L1",
            epistemic_status: "exploratory",
            figure_sha256: "4".repeat(64),
            provenance_sha256: "5".repeat(64),
            url: "/api/sessions/mouse-motor-neuron-e09-e11/figures/plt_stage",
            plotly_url: "/api/sessions/mouse-motor-neuron-e09-e11/figures/plt_stage/plotly?theme=light",
            has_interactive_plotly: true,
            source_artifact_id: "t2_stage",
            source_table_name: "stage_summary.csv",
            csv_url: "/api/sessions/mouse-motor-neuron-e09-e11/table/t2_stage?format=csv",
            source_table_preview: {
              artifact_id: "t2_stage",
              name: "stage_summary.csv",
              total_rows: 3,
              total_columns: 2,
              columns: ["stage", "Cholinergic machinery"],
              rows: [
                { stage: "E11", "Cholinergic machinery": 0.6286 },
                { stage: "E9", "Cholinergic machinery": 0.1505 },
                { stage: "E10", "Cholinergic machinery": 0.3015 },
              ],
            },
          },
        ],
        tables: [],
        table_previews: [
          {
            artifact_id: "t2_stage",
            name: "stage_summary.csv",
            title: "Stage marker summary",
            total_rows: 3,
            total_columns: 2,
            columns: ["stage", "Cholinergic machinery"],
            rows: [
              { stage: "E11", "Cholinergic machinery": 0.6286 },
              { stage: "E9", "Cholinergic machinery": 0.1505 },
              { stage: "E10", "Cholinergic machinery": 0.3015 },
            ],
          },
        ],
      },
      conclusions_and_uncertainty: {
        highest_evidence_tier: "L1",
        evidence_label: "L1 · Execution verified",
        evidence_tier_label: "Exploratory (L1 of 4)",
        evidence_provisional: false,
        conclusions_summary: "Detected cholinergic and synaptic markers increased across developmental stages.",
        competing_explanations: ["Technical capture nested within developmental stage."],
        stopping: { ready_to_seal: true, aims: [] },
        abstained_aims: [],
        reviews: [
          {
            review_id: "rev-1",
            aim_id: "motor-neuron-stage-detection",
            run_id: "run-1",
            verdict: "PASS",
            claim_tier: "L1",
            stale: false,
            holds: [],
            report_sha256: "6".repeat(64),
            created_at: "2026-12-08T04:11:37Z",
          },
        ],
        unmet_gates: ["Embryo identities unavailable."],
        clinical_release_allowed: false,
      },
      references: {
        citations: [
          {
            title: "Single cell transcriptomics reveals spatial and temporal dynamics of gene expression in the developing mouse spinal cord",
            authors: "Delile et al.",
            year: "2019",
            journal: "Development",
            identifier: "10.1242/dev.173807",
            url: "https://doi.org/10.1242/dev.173807",
            provider: "openalex",
          },
        ],
        custody: {
          ledger_verified: true,
          ledger_events: 112,
          ledger_head_sha256: "7".repeat(64),
          dag_verified: true,
          dag_nodes: 55,
          approvals: [],
        },
      },
      clinical_release_allowed: false,
    };

    const { container } = render(
      <ReportOverview
        report={richReport}
        sessionId="mouse-motor-neuron-e09-e11"
        resolvedTheme="light"
        onNavigateTab={vi.fn()}
        onOpenTableInFindings={vi.fn()}
      />,
    );

    // Key biological finding card & executive summary rendered
    expect(screen.getByText("15.0% → 30.1% → 62.9%")).toBeInTheDocument();
    expect(screen.getByText(/Cholinergic and synaptic marker detection rose/)).toBeInTheDocument();
    // Natural dataset sorting puts e09 before e10
    const rowHeaders = screen.getAllByRole("rowheader");
    const e09Idx = rowHeaders.findIndex((el) => el.textContent === "e09_integrated.h5ad");
    const e10Idx = rowHeaders.findIndex((el) => el.textContent === "e10_integrated.h5ad");
    expect(e09Idx).toBeGreaterThanOrEqual(0);
    expect(e09Idx).toBeLessThan(e10Idx);
    // Percentage formatting on proportion column (0.1505 -> 15.0%, 0.6286 -> 62.9%)
    expect(screen.getAllByText("15.0%").length).toBeGreaterThan(0);
    expect(screen.getAllByText("62.9%").length).toBeGreaterThan(0);
    // Interactive Plotly iframe mounted with human title
    const iframe = screen.getByTestId("plotly-iframe-plt_stage");
    expect(iframe).toHaveAttribute(
      "src",
      "/api/sessions/mouse-motor-neuron-e09-e11/figures/plt_stage/plotly?theme=light",
    );
    // Clickable DOI citation link
    const doiLink = screen.getByRole("link", {
      name: /Single cell transcriptomics reveals spatial and temporal dynamics/,
    });
    expect(doiLink).toHaveAttribute("href", "https://doi.org/10.1242/dev.173807");
    // Compact trajectory & backtrack visible
    expect(screen.getByTestId("workflow-trajectory-compact")).toHaveTextContent(
      "Backtracked Embryo-level DE attempt",
    );

    const axeRes = await axe.run(container, { iframes: false });
    expect(axeRes.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
  });

  it("renders PlotlyFigureCard theme switch, CodePanel actual scripts, WorkflowGraph, EvidencePanel, and non-DE ResultsTable", async () => {
    const fig: ReportFigureCard = {
      artifact_id: "plt_1",
      plot_id: "plt_1",
      title: "Stage trajectory",
      caption: "Hover for stage values.",
      chart_type: "line",
      format: "png",
      universe: 4,
      unit: 26,
      unit_label: "26 captures",
      evidence_level: "L1",
      epistemic_status: "exploratory",
      figure_sha256: "a".repeat(64),
      provenance_sha256: "b".repeat(64),
      url: "/api/sessions/s1/figures/plt_1",
      plotly_url: "/api/sessions/s1/figures/plt_1/plotly?theme=light",
      has_interactive_plotly: true,
    };
    const { rerender } = render(
      <PlotlyFigureCard sessionId="s1" figure={fig} resolvedTheme="light" />,
    );
    expect(screen.getByTestId("plotly-iframe-plt_1")).toHaveAttribute(
      "src",
      "/api/sessions/s1/figures/plt_1/plotly?theme=light",
    );
    rerender(<PlotlyFigureCard sessionId="s1" figure={fig} resolvedTheme="dark" />);
    expect(screen.getByTestId("plotly-iframe-plt_1")).toHaveAttribute(
      "src",
      "/api/sessions/s1/figures/plt_1/plotly?theme=dark",
    );

    // CodePanel renders actual script source (never empty {})
    const methods: ReportMethodItem[] = [
      {
        plan_id: "p1",
        aim_id: "aim_1",
        kernel_id: "exploratory_python",
        step_index: 1,
        step_name: "Compute panel summaries",
        purpose: "exploratory",
        execution_lane: "tier2_exploratory",
        calibration_status: "uncalibrated_L1",
        plan_sha256: "c".repeat(64),
        code_sha256: "d".repeat(64),
        parameters: {},
        inline_code_preview: "def summarize_panels(df):\n    return df.mean()\n",
        inline_code_truncated: false,
        run_id: "run_1",
        run_status: "completed",
        is_failed_attempt: false,
        created_at: "2026-12-08T04:10:15Z",
      },
    ];
    render(<CodePanel sessionId="s1" methods={methods} />);
    expect(screen.getByTestId("code-source-p1")).toHaveTextContent("def summarize_panels(df):");

    // Non-DE ResultsTable uses "rows" copy and preserves explicit CSV column order over sorted JSON keys
    render(
      <ResultsTable
        rows={[{ Chat: 0.113, "Cholinergic machinery": 0.15, stage: "E9" } as unknown as never]}
        columns={["stage", "Cholinergic machinery", "Chat"]}
        totalRows={3}
        matchedRows={3}
        offset={0}
        limit={100}
        orderBy=""
        desc={false}
        search=""
        isDeTable={false}
        tableName="stage_summary.csv"
        onSearchChange={vi.fn()}
        onSortChange={vi.fn()}
        onPageChange={vi.fn()}
        selectedFeature={null}
        onSelectFeature={vi.fn()}
      />,
    );
    expect(screen.getByText("3 rows (3 matched)")).toBeInTheDocument();
    expect(screen.getByLabelText("Filter rows")).toBeInTheDocument();
    const tableHeaders = screen.getAllByRole("columnheader").map((el) => el.textContent?.trim());
    expect(tableHeaders).toEqual(["stage", "Cholinergic machinery", "Chat"]);

    // Deferred large H5AD card avoids blocking Findings load
    const onLoad = vi.fn();
    render(
      <EmbeddingDeckGL
        payload={null}
        deferredLabel="e09_integrated.h5ad · 2.08 GB"
        onRequestLoad={onLoad}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Load Embedding Scatter" }));
    expect(onLoad).toHaveBeenCalledTimes(1);

    // WorkflowGraph full mode & EvidencePanel render cleanly without throwing
    render(
      <WorkflowGraph
        graph={{
          steps: [],
          lineage_edges: [],
          dependency_edges: [],
          transitions: [],
          backtracks: [
            {
              branch_id: "b2",
              parent_branch_id: "b1",
              title: "Alt branch",
              reason: "Confounded batch",
              created_at: "2026-12-08T04:10:00Z",
            },
          ],
        }}
        branches={[
          {
            branch_id: "b1",
            parent_branch_id: null,
            title: "Main",
            status: "active",
            created_at: "2026-12-08T04:08:00Z",
            is_main: true,
            aim_ids: [],
            run_ids: [],
          },
        ]}
      />,
    );
    expect(screen.getByText(/Confounded batch/)).toBeInTheDocument();

    const minimalReport: SessionReportPayload = {
      ok: true,
      read_only: true,
      workspace_mode: "public_only",
      workspace_id: "ws1",
      session: { session_id: "s1", title: "S1", workspace_mode: "public_only", revision: 1 },
      headline: "H",
      subtitle_datasets: [],
      kpis: {
        outcome: "Completed",
        evidence_tier: "L1",
        evidence_label: "L1 · Execution verified",
        evidence_provisional: false,
        datasets: 0,
        completed_analyses: 0,
        figures: 0,
        verified_citations: 0,
      },
      data_and_design: { datasets: [], design_and_estimand: null, artifact_inventory: [] },
      questions: [],
      methods: [],
      findings_and_figures: { runs: [], figures: [], tables: [], table_previews: [] },
      conclusions_and_uncertainty: {
        highest_evidence_tier: "L1",
        evidence_label: "L1 · Execution verified",
        evidence_provisional: false,
        stopping: { ready_to_seal: true, aims: [] },
        abstained_aims: [],
        reviews: [],
        unmet_gates: [],
        clinical_release_allowed: false,
      },
      references: {
        citations: [],
        custody: {
          ledger_verified: true,
          ledger_events: 1,
          ledger_head_sha256: "a".repeat(64),
          dag_verified: true,
          dag_nodes: 1,
          approvals: [],
        },
      },
      clinical_release_allowed: false,
    };
    const evidence = render(<EvidencePanel report={minimalReport} />);
    expect(screen.getByText("Ready to seal")).toBeInTheDocument();

    const legacy: SessionReportPayload = {
      ...minimalReport,
      kpis: { ...minimalReport.kpis, evidence_tier: "L3", evidence_label: "L3 · Corroborated" },
      conclusions_and_uncertainty: {
        ...minimalReport.conclusions_and_uncertainty,
        highest_evidence_tier: "L3",
        evidence_label: "L3 · Corroborated",
        evidence_ladder: [
          { tier: "L3", label: "L3", current: true, representable: true, description: "Legacy" },
        ],
      },
    };
    evidence.rerender(<EvidencePanel report={legacy} />);
    expect(screen.queryByText("Ready to seal")).not.toBeInTheDocument();
    expect(screen.getByText("Historical only")).toBeInTheDocument();
    evidence.rerender(
      <ReportOverview
        report={legacy}
        sessionId="s1"
        resolvedTheme="light"
        onNavigateTab={vi.fn()}
        onOpenTableInFindings={vi.fn()}
      />,
    );
    expect(screen.getByTestId("kpi-evidence")).toHaveTextContent("Historical only · L3 · Corroborated");
    expect(screen.queryByText("Current")).not.toBeInTheDocument();
  });

  it("animates harness stages & backtracking, respects reduced motion, and passes axe-core", async () => {
    const { container } = render(
      <HarnessLifecycleVisual
        defaultMode="demo"
        datasetsCount={3}
        figuresCount={4}
        verificationCount={7}
        evidenceTier="L1"
        aims={[
          {
            aim_id: "aim-embryo",
            kind: "primary",
            question: "Embryo DE",
            estimand: "stage",
            claim_type: "differential_expression",
            epistemic_state: "E_ABSTAIN",
            claim_tier: "none",
            disposition: "abstained",
          },
          {
            aim_id: "aim-stage",
            kind: "primary",
            question: "Stage markers",
            estimand: "equal capture",
            claim_type: "correlative_program",
            epistemic_state: "E6",
            claim_tier: "L1",
            disposition: "accepted",
          },
        ]}
        branches={[
          {
            branch_id: "s1:main",
            parent_branch_id: null,
            title: "main",
            status: "retired",
            created_at: "2026-12-08T04:08:00Z",
            is_main: true,
            aim_ids: ["aim-embryo"],
            run_ids: ["run-1"],
          },
          {
            branch_id: "s1:revised",
            parent_branch_id: "s1:main",
            title: "Revised capture-matched branch",
            status: "active",
            created_at: "2026-12-08T04:10:00Z",
            is_main: false,
            aim_ids: ["aim-stage"],
            run_ids: ["run-2"],
          },
        ]}
        graph={{
          steps: [
            {
              step_index: 1,
              run_id: "run-2",
              plan_id: "p-2",
              step_name: "Descriptive stage contrasts",
              branch_id: "s1:revised",
              parent_run_id: null,
              aim_id: "aim-stage",
              kernel_id: "exploratory_python",
              execution_lane: "tier2_exploratory",
              purpose: "exploratory",
              status: "completed",
              evidence_tier: "L1",
              is_failed_attempt: false,
              input_artifact_ids: ["in-1"],
              output_artifact_ids: ["out-1"],
              code_sha256: null,
              receipt_sha256: null,
              error: null,
              created_at: "2026-12-08T04:10:15Z",
            },
          ],
          lineage_edges: [
            {
              parent_artifact_id: "in-1",
              child_artifact_id: "out-1",
              relation: "tier2_input",
              count_1_verified: false,
            },
          ],
          dependency_edges: [],
          transitions: [],
          backtracks: [
            {
              branch_id: "s1:revised",
              parent_branch_id: "s1:main",
              title: "Revised capture-matched branch",
              reason: "Embryo ID unavailable; pivoted to equal-capture contrast",
              created_at: "2026-12-08T04:10:00Z",
            },
          ],
        }}
      />,
    );

    const visual = screen.getByTestId("harness-lifecycle-visual");
    expect(visual).toHaveAttribute("data-playing", "true");
    const playToggle = screen.getByTestId("harness-play-toggle");
    expect(playToggle).toHaveTextContent("Pause");
    expect(playToggle).not.toHaveAttribute("aria-pressed");

    // Click Backtrack & Fork step pill
    fireEvent.click(screen.getByRole("button", { name: /Backtrack & Fork/i }));
    expect(visual).toHaveAttribute("data-beat", "backtrack");
    expect(visual).toHaveAttribute("data-playing", "false");
    expect(playToggle).toHaveTextContent("Play");
    expect(screen.getByTestId("harness-lifecycle-narration")).toHaveTextContent(
      /propagate_invalidation/,
    );

    // Switch to This Session mode and inspect recorded backtrack narration
    fireEvent.click(screen.getByRole("button", { name: "This Session" }));
    expect(screen.getByTestId("harness-lifecycle-narration")).toHaveTextContent(
      /Embryo ID unavailable; pivoted to equal-capture contrast/,
    );

    // Verify Pause/Play toggles cleanly
    fireEvent.click(playToggle);
    expect(visual).toHaveAttribute("data-playing", "true");
    expect(playToggle).toHaveTextContent("Pause");

    // Verify axe-core accessibility (0 serious/critical)
    const axeLight = await axe.run(container);
    expect(
      axeLight.violations.filter((v) => v.impact === "serious" || v.impact === "critical"),
    ).toEqual([]);

    // Verify reduced-motion preference starts paused and allows manual stepping
    const origMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    try {
      const { container: reducedContainer } = render(<HarnessLifecycleVisual defaultMode="demo" />);
      const reducedToggle = reducedContainer.querySelector('[data-testid="harness-play-toggle"]');
      expect(reducedToggle).toHaveTextContent("Play");
    } finally {
      window.matchMedia = origMatchMedia;
    }
  });
});
