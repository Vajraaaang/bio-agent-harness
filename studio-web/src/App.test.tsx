import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import EmbeddingDeckGL from "./components/EmbeddingDeckGL";
import ResultsTable from "./components/ResultsTable";
import VolcanoECharts, {
  escapeHtml,
  formatVolcanoTooltip,
} from "./components/VolcanoECharts";
import type { EmbeddingPayload, VolcanoColumns } from "./types";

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
            evidence_tier: "L2",
            evidence_label: "L2 · Calibrated",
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
              claim_tier: "L2",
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
              calibration_status: "calibrated_L2",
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
                evidence_tier: "L2",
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
                evidence_level: "L2",
                epistemic_status: "confirmatory",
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
            highest_evidence_tier: "L2",
            evidence_label: "L2 · Calibrated",
            evidence_provisional: false,
            stopping: { recommended: "seal_e6", reasons: [] },
            abstained_aims: [],
            reviews: [
              {
                review_id: "rev-1",
                aim_id: "aim_1",
                run_id: "run-1",
                verdict: "PASS",
                claim_tier: "L2",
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
    expect(screen.getByTestId("kpi-evidence")).toHaveTextContent("L2 · Calibrated");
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

    // Populate session-scoped inputs on s_1
    fireEvent.change(await screen.findByLabelText("Parameters JSON"), {
      target: { value: '{"expression":"data/s1_private.csv"}' },
    });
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
    fireEvent.change(screen.getByLabelText("New Session ID"), { target: { value: "s_3" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Session" }));

    await screen.findByText("Created session s_3");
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
});
