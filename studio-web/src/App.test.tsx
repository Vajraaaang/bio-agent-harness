import { fireEvent, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import EmbeddingDeckGL from "./components/EmbeddingDeckGL";
import ResultsTable from "./components/ResultsTable";
import type { EmbeddingPayload } from "./types";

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
});
