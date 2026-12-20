import { useEffect, useMemo, useRef, useState } from "react";
import { getFigurePlotlyUrl, getFigureUrl } from "../api";
import type { ReportFigureCard, ReportTablePreview } from "../types";
import {
  recordedLabel,
  downloadRowsAsCsv,
  formatCellValue,
  isProportionColumn,
  shortSha,
  sortRowsNaturally,
} from "./format";

interface Props {
  sessionId: string;
  figure: ReportFigureCard;
  resolvedTheme: "light" | "dark";
  showProvenanceFooter?: boolean;
  onOpenTableInFindings?: (artifactId: string) => void;
}

function resolvePlotlySrc(
  sessionId: string,
  fig: ReportFigureCard,
  theme: "light" | "dark",
): string {
  const raw = fig.plotly_url?.trim();
  if (raw && raw.startsWith("/api/")) {
    try {
      const u = new URL(raw, window.location.origin);
      u.searchParams.set("theme", theme);
      return `${u.pathname}${u.search}`;
    } catch {
      const sep = raw.includes("?") ? "&" : "?";
      return `${raw}${sep}theme=${theme}`;
    }
  }
  return getFigurePlotlyUrl(sessionId, fig.artifact_id, theme);
}

function SidecarPreviewTable({
  preview,
  csvUrl,
  onOpenTableInFindings,
}: {
  preview: ReportTablePreview;
  csvUrl?: string | null;
  onOpenTableInFindings?: (artifactId: string) => void;
}) {
  const [filterText, setFilterText] = useState("");
  const sortedRows = useMemo(
    () => sortRowsNaturally(preview.columns, preview.rows),
    [preview.columns, preview.rows],
  );
  const percentCols = useMemo(() => {
    const out = new Set<string>();
    for (const col of preview.columns) {
      if (
        isProportionColumn(
          col,
          sortedRows.map((r) => r[col]),
        )
      ) {
        out.add(col);
      }
    }
    return out;
  }, [preview.columns, sortedRows]);

  const filteredRows = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) return sortedRows;
    return sortedRows.filter((row) =>
      preview.columns.some((col) =>
        String(row[col] ?? "")
          .toLowerCase()
          .includes(q),
      ),
    );
  }, [filterText, sortedRows, preview.columns]);

  return (
    <div className="mt-2.5 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--muted)]">
        <span>
          {preview.title || preview.name} · {preview.total_rows.toLocaleString()} rows ×{" "}
          {preview.total_columns} cols
          {(preview.truncated_columns ?? 0) > 0 && (
            <span className="ml-1.5 studio-badge">
              +{preview.truncated_columns} more cols
            </span>
          )}
        </span>
        <div className="flex flex-wrap items-center gap-1.5">
          {sortedRows.length > 5 && (
            <input
              type="search"
              aria-label={`Filter ${preview.name}`}
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter rows..."
              className="studio-input py-0.5 text-[11px]"
            />
          )}
          {csvUrl ? (
            <a href={csvUrl} download className="studio-btn px-2 py-0.5 text-[11px]">
              CSV
            </a>
          ) : (
            <button
              type="button"
              onClick={() => downloadRowsAsCsv(preview.name, preview.columns, sortedRows)}
              className="studio-btn px-2 py-0.5 text-[11px]"
            >
              CSV
            </button>
          )}
          {onOpenTableInFindings && preview.artifact_id && (
            <button
              type="button"
              onClick={() => onOpenTableInFindings(preview.artifact_id)}
              className="studio-btn px-2 py-0.5 text-[11px]"
            >
              Open in Findings
            </button>
          )}
        </div>
      </div>

      <div className="report-table-wrap max-h-60">
        <table className="report-table text-left text-xs">
          <thead>
            <tr>
              {preview.columns.map((col) => (
                <th key={col} scope="col">
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredRows.map((row, idx) => (
              <tr key={`${preview.artifact_id}-${idx}`}>
                {preview.columns.map((col) => (
                  <td key={col} className="tabular-num">
                    {formatCellValue(row[col], {
                      asPercent: percentCols.has(col),
                      column: col,
                    })}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function PlotlyFigureCard({
  sessionId,
  figure,
  resolvedTheme,
  showProvenanceFooter = false,
  onOpenTableInFindings,
}: Props) {
  const interactiveAvailable = Boolean(figure.has_interactive_plotly);
  const hasRaster = figure.format === "png" || figure.format === "svg";
  const [viewMode, setViewMode] = useState<"interactive" | "static">(
    interactiveAvailable ? "interactive" : "static",
  );
  const [iframeLoaded, setIframeLoaded] = useState(false);
  const [iframeFailed, setIframeFailed] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const dialogRef = useRef<HTMLDialogElement | null>(null);

  useEffect(() => {
    setViewMode(interactiveAvailable ? "interactive" : "static");
    setIframeFailed(false);
  }, [interactiveAvailable, figure.artifact_id]);

  useEffect(() => {
    setIframeLoaded(false);
  }, [resolvedTheme, figure.artifact_id]);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (expanded) {
      if (typeof dlg.showModal === "function" && !dlg.open) {
        dlg.showModal();
      }
    } else if (typeof dlg.close === "function" && dlg.open) {
      dlg.close();
    }
  }, [expanded]);

  const plotlySrc = useMemo(
    () => resolvePlotlySrc(sessionId, figure, resolvedTheme),
    [sessionId, figure, resolvedTheme],
  );
  const staticImgSrc = useMemo(
    () => getFigureUrl(sessionId, figure.artifact_id),
    [sessionId, figure.artifact_id],
  );
  const downloadSrc = useMemo(
    () => getFigureUrl(sessionId, figure.artifact_id, true),
    [sessionId, figure.artifact_id],
  );

  const showInteractive = interactiveAvailable && viewMode === "interactive" && !iframeFailed;

  const metaBits: string[] = [];
  if (figure.evidence_level) metaBits.push(recordedLabel(figure.evidence_level));
  if (figure.epistemic_status) {
    metaBits.push(figure.epistemic_status === "confirmatory" ? "historical confirmatory status" : figure.epistemic_status);
  }
  if (figure.unit_label) {
    metaBits.push(figure.unit_label);
  } else if (typeof figure.unit === "number" && figure.unit > 0) {
    metaBits.push(`${figure.unit.toLocaleString()} units`);
  }
  if (typeof figure.universe === "number" && figure.universe > 0) {
    metaBits.push(`${figure.universe.toLocaleString()} features`);
  }

  return (
    <figure
      data-testid={`figure-card-${figure.artifact_id}`}
      className="studio-card flex flex-col gap-3 overflow-hidden p-4"
    >
      <figcaption className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-0.5">
          <h4 className="text-sm font-semibold leading-snug text-[var(--ink)]">{figure.title}</h4>
          {metaBits.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--muted)]">
              <span>{metaBits.join(" · ")}</span>
              {showInteractive && (
                <span className="studio-badge studio-badge-info">Interactive · Hover for details</span>
              )}
            </div>
          )}
        </div>

        <div className="no-print flex flex-wrap items-center gap-1.5">
          {interactiveAvailable && hasRaster && (
            <button
              type="button"
              onClick={() => {
                setIframeFailed(false);
                setViewMode((m) => (m === "interactive" ? "static" : "interactive"));
              }}
              className="studio-btn px-2.5 py-1 text-[11px]"
            >
              {showInteractive ? "Static PNG" : "Interactive"}
            </button>
          )}
          {(showInteractive || hasRaster) && (
            <button
              type="button"
              onClick={() => setExpanded(true)}
              className="studio-btn px-2.5 py-1 text-[11px]"
            >
              Expand
            </button>
          )}
          {figure.csv_url && (
            <a href={figure.csv_url} download className="studio-btn px-2.5 py-1 text-[11px]">
              CSV
            </a>
          )}
          {hasRaster && (
            <a href={downloadSrc} download className="studio-btn px-2.5 py-1 text-[11px]">
              Download {figure.format.toUpperCase()}
            </a>
          )}
        </div>
      </figcaption>

      {showInteractive ? (
        <div className="relative overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--surface)]">
          {!iframeLoaded && (
            <div
              role="status"
              className="absolute inset-0 z-10 flex items-center justify-center bg-[var(--surface)]/80 text-xs text-[var(--muted)]"
            >
              Loading interactive Plotly chart...
            </div>
          )}
          <iframe
            key={`${figure.artifact_id}-${resolvedTheme}`}
            src={plotlySrc}
            title={`Interactive ${figure.title}`}
            data-testid={`plotly-iframe-${figure.artifact_id}`}
            sandbox="allow-scripts allow-same-origin"
            referrerPolicy="no-referrer"
            loading="lazy"
            onLoad={() => setIframeLoaded(true)}
            onError={() => setIframeFailed(true)}
            className="studio-plotly-frame"
          />
        </div>
      ) : hasRaster ? (
        <div className="studio-figure-img-wrap">
          <img
            src={staticImgSrc}
            alt={figure.title}
            loading="lazy"
            className="mx-auto max-h-96 w-full object-contain"
          />
        </div>
      ) : (
        <div className="studio-raised flex items-center justify-between p-4 text-xs text-[var(--muted)]">
          <span>Deterministic {figure.format.toUpperCase()} figure ({figure.plot_id})</span>
          <a href={downloadSrc} download className="studio-btn">
            Download {figure.format.toUpperCase()}
          </a>
        </div>
      )}

      {figure.caption && (
        <p className="text-xs leading-relaxed text-[var(--muted)]">{figure.caption}</p>
      )}

      {figure.source_table_preview && figure.source_table_preview.rows.length > 0 && (
        <details className="report-disclosure">
          <summary>
            Data table ({figure.source_table_name || figure.source_table_preview.name} ·{" "}
            {figure.source_table_preview.total_rows.toLocaleString()} rows)
          </summary>
          <SidecarPreviewTable
            preview={figure.source_table_preview}
            csvUrl={figure.csv_url}
            onOpenTableInFindings={onOpenTableInFindings}
          />
        </details>
      )}

      {showProvenanceFooter && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 border-t border-[var(--border)] pt-2 font-mono text-[11px] text-[var(--subtle)]">
          <span>{figure.chart_type}</span>
          <span>artifact: {figure.artifact_id}</span>
          <span>sha256: {shortSha(figure.figure_sha256, 12)}</span>
          {figure.provenance_sha256 && (
            <span>provenance: {shortSha(figure.provenance_sha256, 12)}</span>
          )}
        </div>
      )}

      {expanded && (
        <dialog
          ref={dialogRef}
          aria-label={`Expanded view: ${figure.title}`}
          onClose={() => setExpanded(false)}
          onClick={(e) => {
            if (e.target === dialogRef.current) setExpanded(false);
          }}
          className="studio-dialog"
        >
          <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-5 py-3.5">
            <div className="min-w-0">
              <h3 className="truncate text-sm font-semibold text-[var(--ink)]">{figure.title}</h3>
              {figure.caption && (
                <p className="mt-0.5 truncate text-xs text-[var(--muted)]">{figure.caption}</p>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {hasRaster && (
                <a href={downloadSrc} download className="studio-btn">
                  Download {figure.format.toUpperCase()}
                </a>
              )}
              <button
                type="button"
                onClick={() => setExpanded(false)}
                className="studio-btn-primary"
              >
                Close
              </button>
            </div>
          </div>
          <div className="p-4">
            {showInteractive ? (
              <iframe
                src={plotlySrc}
                title={`Fullscreen ${figure.title}`}
                sandbox="allow-scripts allow-same-origin"
                referrerPolicy="no-referrer"
                className="studio-plotly-frame studio-plotly-frame-tall"
              />
            ) : hasRaster ? (
              <div className="studio-figure-img-wrap">
                <img
                  src={staticImgSrc}
                  alt={figure.title}
                  className="mx-auto max-h-[75vh] w-full object-contain"
                />
              </div>
            ) : null}
          </div>
        </dialog>
      )}
    </figure>
  );
}
