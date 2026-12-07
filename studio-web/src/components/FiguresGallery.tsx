import { getFigureUrl } from "../api";
import type { ReportFigureCard } from "../types";
import { shortSha } from "./format";

interface Props {
  sessionId: string;
  figures: ReportFigureCard[];
  readOnly: boolean;
  resultArtifactId: string;
  onExport: (fmt: "svg" | "pdf" | "png") => Promise<void>;
  exportMessage: string | null;
}

export default function FiguresGallery({
  sessionId,
  figures,
  readOnly,
  resultArtifactId,
  onExport,
  exportMessage,
}: Props) {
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

      {figures.length === 0 ? (
        <div className="studio-card p-6 text-center text-sm text-[var(--muted)]">
          No figure artifacts registered in this session yet.
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {figures.map((fig) => (
            <figure key={fig.artifact_id} className="studio-card space-y-3 p-4">
              <figcaption className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-[var(--ink)]">{fig.title}</h2>
                  <p className="mt-0.5 font-mono text-xs text-[var(--muted)]">
                    {fig.chart_type} · {fig.format.toUpperCase()} · universe={fig.universe ?? "—"} ·
                    unit={fig.unit ?? "—"}
                    {fig.evidence_level ? ` · ${fig.evidence_level}` : ""}
                  </p>
                </div>
                <a
                  href={getFigureUrl(sessionId, fig.artifact_id, true)}
                  download
                  className="studio-btn"
                >
                  Download
                </a>
              </figcaption>

              {fig.format === "png" || fig.format === "svg" ? (
                <div className="overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--paper)]">
                  <img
                    src={getFigureUrl(sessionId, fig.artifact_id)}
                    alt={fig.title}
                    loading="lazy"
                    className="mx-auto max-h-96 w-full object-contain"
                  />
                </div>
              ) : (
                <div className="studio-raised p-4 text-xs text-[var(--muted)]">
                  Deterministic PDF figure ready for download ({fig.plot_id}).
                </div>
              )}

              <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-[var(--muted)]">
                <span>artifact: {fig.artifact_id}</span>
                <span>sha256: {shortSha(fig.figure_sha256, 16)}</span>
                {fig.provenance_sha256 && (
                  <span>provenance: {shortSha(fig.provenance_sha256, 16)}</span>
                )}
              </div>
            </figure>
          ))}
        </div>
      )}
    </div>
  );
}
