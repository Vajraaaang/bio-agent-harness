import { useMemo, useState } from "react";
import type { ReportFigureCard } from "../types";
import PlotlyFigureCard from "./PlotlyFigureCard";

interface Props {
  sessionId: string;
  figures: ReportFigureCard[];
  readOnly: boolean;
  resolvedTheme: "light" | "dark";
  resultArtifactId: string;
  onExport: (fmt: "svg" | "pdf" | "png") => Promise<void>;
  exportMessage: string | null;
  onOpenTableInFindings?: (artifactId: string) => void;
}

export default function FiguresGallery({
  sessionId,
  figures,
  readOnly,
  resolvedTheme,
  resultArtifactId,
  onExport,
  exportMessage,
  onOpenTableInFindings,
}: Props) {
  const [filterText, setFilterText] = useState("");
  const [fullWidth, setFullWidth] = useState(false);

  const filtered = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return figures;
    return figures.filter(
      (fig) =>
        fig.title.toLowerCase().includes(q) ||
        (fig.caption ?? "").toLowerCase().includes(q) ||
        fig.chart_type.toLowerCase().includes(q),
    );
  }, [figures, filterText]);

  return (
    <div className="space-y-4">
      {!readOnly && (
        <div className="studio-card flex flex-wrap items-center justify-between gap-2 p-3 text-xs">
          <span className="text-[var(--muted)]">
            Export custody-bound publication figures from active table{" "}
            <strong className="font-mono text-[var(--ink)]">{resultArtifactId || "none"}</strong>
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void onExport("svg")}
              disabled={!resultArtifactId}
              className="studio-btn"
            >
              Export SVG
            </button>
            <button
              type="button"
              onClick={() => void onExport("pdf")}
              disabled={!resultArtifactId}
              className="studio-btn"
            >
              Export PDF
            </button>
            <button
              type="button"
              onClick={() => void onExport("png")}
              disabled={!resultArtifactId}
              className="studio-btn"
            >
              Export PNG (300 DPI)
            </button>
            {exportMessage && <span className="text-[var(--good)]">{exportMessage}</span>}
          </div>
        </div>
      )}

      {figures.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {figures.length >= 2 && (
              <>
                <label htmlFor="figures-filter" className="sr-only">
                  Filter figures
                </label>
                <input
                  id="figures-filter"
                  type="search"
                  value={filterText}
                  onChange={(e) => setFilterText(e.target.value)}
                  placeholder={`Filter ${figures.length} figures...`}
                  className="studio-input w-56 text-xs"
                />
              </>
            )}
            <span className="text-xs text-[var(--muted)]">
              {filterText.trim()
                ? `Showing ${filtered.length} of ${figures.length} figures`
                : `${figures.length} verified ${figures.length === 1 ? "figure" : "figures"}`}
            </span>
          </div>

          {figures.length >= 2 && (
            <div className="flex items-center gap-1.5 text-xs">
              <button
                type="button"
                aria-pressed={!fullWidth}
                onClick={() => setFullWidth(false)}
                className={`studio-btn px-2.5 py-1 text-[11px] ${!fullWidth ? "border-[var(--accent)] font-semibold" : ""}`}
              >
                2-column grid
              </button>
              <button
                type="button"
                aria-pressed={fullWidth}
                onClick={() => setFullWidth(true)}
                className={`studio-btn px-2.5 py-1 text-[11px] ${fullWidth ? "border-[var(--accent)] font-semibold" : ""}`}
              >
                Full width
              </button>
            </div>
          )}
        </div>
      )}

      {figures.length === 0 ? (
        <div className="studio-card p-6 text-center text-sm text-[var(--muted)]">
          No figure artifacts registered in this session yet.
        </div>
      ) : filtered.length === 0 ? (
        <div className="studio-card p-6 text-center text-sm text-[var(--muted)]">
          No figures match “{filterText}”.
        </div>
      ) : (
        <div className={`grid grid-cols-1 gap-4 ${fullWidth ? "" : "xl:grid-cols-2"}`}>
          {filtered.map((fig) => (
            <PlotlyFigureCard
              key={fig.artifact_id}
              sessionId={sessionId}
              figure={fig}
              resolvedTheme={resolvedTheme}
              onOpenTableInFindings={onOpenTableInFindings}
            />
          ))}
        </div>
      )}
    </div>
  );
}
