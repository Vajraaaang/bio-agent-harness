import { getFigureUrl } from "../api";
import type { SessionReportPayload, StudioView } from "../types";
import { formatBytes, formatCellValue, formatCount, shortSha } from "./format";

interface Props {
  report: SessionReportPayload;
  sessionId: string;
  onNavigateTab: (view: StudioView) => void;
  onOpenTableInFindings: (artifactId: string) => void;
}

export default function ReportOverview({
  report,
  sessionId,
  onNavigateTab,
  onOpenTableInFindings,
}: Props) {
  const { kpis, data_and_design, questions, methods, findings_and_figures, conclusions_and_uncertainty, references } =
    report;
  const datasets = data_and_design.datasets;
  const inventory = data_and_design.artifact_inventory;
  const figures = findings_and_figures.figures;
  const runs = findings_and_figures.runs;
  const tablePreviews = findings_and_figures.table_previews;
  const custody = references.custody;

  return (
    <div data-testid="report-overview" className="space-y-7">
      <div className="space-y-3">
        <h2 className="text-base font-semibold tracking-tight text-[var(--ink)]">Research summary</h2>

        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <div className="studio-card p-3.5" data-testid="kpi-outcome">
            <div className="text-[11px] font-medium text-[var(--muted)]">Outcome</div>
            <div className="mt-1.5 text-lg font-semibold leading-snug text-[var(--ink)]">
              {kpis.outcome}
            </div>
          </div>

          <div className="studio-card p-3.5" data-testid="kpi-evidence">
            <div className="text-[11px] font-medium text-[var(--muted)]">Evidence level</div>
            <div className="mt-1.5 text-base font-semibold leading-snug text-[var(--ink)]">
              {kpis.evidence_label}
            </div>
          </div>

          <div className="studio-card p-3.5" data-testid="kpi-datasets">
            <div className="text-[11px] font-medium text-[var(--muted)]">Datasets</div>
            <div className="mt-1.5 text-lg font-semibold leading-snug tabular-num text-[var(--ink)]">
              {kpis.datasets.toLocaleString()}
            </div>
          </div>

          <div className="studio-card p-3.5" data-testid="kpi-analyses">
            <div className="text-[11px] font-medium text-[var(--muted)]">Completed analyses</div>
            <div className="mt-1.5 text-lg font-semibold leading-snug tabular-num text-[var(--ink)]">
              {kpis.completed_analyses.toLocaleString()}
            </div>
          </div>

          <div className="studio-card p-3.5" data-testid="kpi-figures">
            <div className="text-[11px] font-medium text-[var(--muted)]">Figures</div>
            <div className="mt-1.5 text-lg font-semibold leading-snug tabular-num text-[var(--ink)]">
              {kpis.figures.toLocaleString()}
            </div>
          </div>

          <div className="studio-card p-3.5" data-testid="kpi-citations">
            <div className="text-[11px] font-medium text-[var(--muted)]">Verified citations</div>
            <div className="mt-1.5 text-lg font-semibold leading-snug tabular-num text-[var(--ink)]">
              {kpis.verified_citations.toLocaleString()}
            </div>
          </div>
        </div>
      </div>

      <div className="no-print flex flex-wrap items-center justify-between gap-2 border-y border-[var(--border)] py-2.5">
        <nav aria-label="Report sections" className="flex flex-wrap items-center gap-2">
          <a href="#sec-data-design" className="studio-pill-link">
            Data &amp; Design
          </a>
          <a href="#sec-methods" className="studio-pill-link">
            Methods
          </a>
          <a href="#sec-findings-figures" className="studio-pill-link">
            Findings &amp; Figures
          </a>
          <a href="#sec-conclusions" className="studio-pill-link">
            Conclusions &amp; Uncertainty
          </a>
          <a href="#sec-references" className="studio-pill-link">
            References
          </a>
        </nav>
        <button
          type="button"
          onClick={() => window.print()}
          className="studio-btn rounded-full px-3.5 py-1"
        >
          Print / Save PDF
        </button>
      </div>

      {/* Section 1: What data do I have? */}
      <section id="sec-data-design" aria-labelledby="heading-data-design" className="space-y-3">
        <h3 id="heading-data-design" className="text-sm font-semibold text-[var(--ink)]">
          What data do I have?
        </h3>

        {datasets.length === 0 ? (
          <div className="studio-callout text-[var(--muted)]">
            No intake datasets registered in this session yet.
          </div>
        ) : (
          <div
            tabIndex={0}
            role="region"
            aria-labelledby="heading-data-design"
            className="report-table-wrap"
          >
            <table className="report-table text-left">
              <caption className="sr-only">Session intake datasets and representation</caption>
              <thead>
                <tr>
                  <th scope="col">Dataset</th>
                  <th scope="col">Format</th>
                  <th scope="col" className="text-right">
                    Cells / Observations
                  </th>
                  <th scope="col" className="text-right">
                    Features
                  </th>
                  <th scope="col">Representation</th>
                  <th scope="col" className="text-right">
                    Size
                  </th>
                </tr>
              </thead>
              <tbody>
                {datasets.map((ds) => (
                  <tr key={ds.artifact_id}>
                    <th scope="row" className="font-semibold text-[var(--ink)]">
                      {ds.name}
                    </th>
                    <td className="font-mono text-xs">{ds.format}</td>
                    <td className="text-right tabular-num">{formatCount(ds.n_obs)}</td>
                    <td className="text-right tabular-num">{formatCount(ds.n_vars)}</td>
                    <td>{ds.representation}</td>
                    <td className="text-right tabular-num">{formatBytes(ds.size_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {data_and_design.design_and_estimand && (
          <div className="studio-callout">
            <strong className="font-semibold text-[var(--ink)]">Design &amp; estimand:</strong>{" "}
            <span>{data_and_design.design_and_estimand}</span>
          </div>
        )}

        <details className="report-disclosure">
          <summary>Data inventory &amp; artifact IDs ({inventory.length})</summary>
          <div className="mt-3 overflow-x-auto">
            <table className="report-table text-left text-xs">
              <thead>
                <tr>
                  <th scope="col">Artifact ID</th>
                  <th scope="col">Name</th>
                  <th scope="col">Lane</th>
                  <th scope="col">Class</th>
                  <th scope="col">COUNT-1</th>
                  <th scope="col">SHA-256</th>
                  <th scope="col" className="text-right">
                    Size
                  </th>
                </tr>
              </thead>
              <tbody>
                {inventory.map((art) => (
                  <tr key={art.artifact_id}>
                    <td className="font-mono text-[var(--ink)]">{art.artifact_id}</td>
                    <td>{art.name}</td>
                    <td className="font-mono">{art.source_lane}</td>
                    <td>{art.measurement_class}</td>
                    <td>{art.count_1_verified ? "verified" : "false"}</td>
                    <td className="font-mono">{shortSha(art.sha256, 16)}</td>
                    <td className="text-right tabular-num">{formatBytes(art.size_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      </section>

      {/* Section 2: What question am I investigating? */}
      <section aria-labelledby="heading-question" className="space-y-3">
        <h3 id="heading-question" className="text-sm font-semibold text-[var(--ink)]">
          What question am I investigating?
        </h3>
        {questions.length === 0 ? (
          <p className="text-sm leading-relaxed text-[var(--muted)]">
            No formal research aims have been proposed for this session yet.
          </p>
        ) : (
          <div className="space-y-2.5">
            {questions.map((aim) => (
              <div key={aim.aim_id} className="studio-card p-3.5 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-xs font-semibold text-[var(--ink)]">
                    {aim.aim_id} · {aim.claim_type}
                  </span>
                  <span
                    className={`studio-badge ${
                      aim.epistemic_state === "E6"
                        ? "studio-badge-good"
                        : aim.epistemic_state === "E_ABSTAIN"
                          ? "studio-badge-warn"
                          : ""
                    }`}
                  >
                    {aim.epistemic_state} / {aim.claim_tier}
                  </span>
                </div>
                <p className="mt-1.5 leading-relaxed text-[var(--body)]">{aim.question}</p>
                {aim.estimand && (
                  <p className="mt-1 text-xs text-[var(--muted)]">Estimand: {aim.estimand}</p>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Section 3: Which methods are appropriate, and why? */}
      <section id="sec-methods" aria-labelledby="heading-methods" className="space-y-2.5">
        <h3 id="heading-methods" className="text-sm font-semibold text-[var(--ink)]">
          Which methods are appropriate, and why?
        </h3>
        <p className="text-sm text-[var(--muted)]">
          The versioned methods describe the recorded procedures.
        </p>
        {methods.length === 0 ? (
          <div className="studio-callout text-[var(--muted)]">
            No frozen analysis plans recorded yet.
          </div>
        ) : (
          <ul className="list-disc space-y-2 pl-5 text-sm leading-relaxed text-[var(--body)]">
            {methods.map((m) => (
              <li key={m.plan_id}>
                <span className="font-semibold text-[var(--ink)]">{m.kernel_id}</span>{" "}
                <span className="font-mono text-xs text-[var(--muted)]">
                  ({m.execution_lane} · {m.purpose} · {m.calibration_status} · plan{" "}
                  {shortSha(m.plan_sha256, 12)})
                </span>
                {m.aim_id ? ` — bound to ${m.aim_id}.` : "."}
                {m.code_sha256 ? (
                  <span className="ml-1 font-mono text-xs text-[var(--muted)]">
                    code {shortSha(m.code_sha256, 12)}
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Section 4: What happened? */}
      <section id="sec-findings-figures" aria-labelledby="heading-findings" className="space-y-4">
        <h3 id="heading-findings" className="text-sm font-semibold text-[var(--ink)]">
          What happened?
        </h3>

        {runs.length > 0 && (
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            {runs.map((run) => (
              <div key={run.run_id} className="studio-card p-3.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono font-semibold text-[var(--ink)]">{run.run_id}</span>
                  <span
                    className={`studio-badge ${
                      run.status === "completed"
                        ? "studio-badge-good"
                        : run.status === "failed"
                          ? "studio-badge-bad"
                          : ""
                    }`}
                  >
                    {run.status} ({run.evidence_tier})
                  </span>
                </div>
                <div className="mt-1.5 text-[var(--muted)]">
                  Backend: <span className="font-mono">{run.backend}</span> · Plan:{" "}
                  <span className="font-mono">{run.plan_id}</span>
                </div>
                {run.receipt_sha256 && (
                  <div className="mt-1 font-mono text-[11px] text-[var(--muted)]">
                    Receipt SHA-256: {shortSha(run.receipt_sha256, 20)}
                  </div>
                )}
                {run.error && (
                  <p className="mt-1.5 rounded bg-[var(--bad-soft)] px-2 py-1 font-mono text-[11px] text-[var(--bad)]">
                    {run.error}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}

        {figures.length > 0 ? (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {figures.map((fig) => (
              <figure key={fig.artifact_id} className="studio-card overflow-hidden p-4">
                <figcaption className="mb-3 flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-semibold text-[var(--ink)]">{fig.title}</div>
                    <div className="mt-0.5 font-mono text-xs text-[var(--muted)]">
                      universe={fig.universe ?? "—"} · unit={fig.unit ?? "—"}
                      {fig.evidence_level ? ` · ${fig.evidence_level}` : ""}
                    </div>
                  </div>
                  <div className="no-print flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => onNavigateTab("figures")}
                      className="studio-btn px-2.5 py-1 text-[11px]"
                    >
                      Figures
                    </button>
                    <a
                      href={getFigureUrl(sessionId, fig.artifact_id, true)}
                      download
                      className="studio-btn px-2.5 py-1 text-[11px]"
                    >
                      Download
                    </a>
                  </div>
                </figcaption>
                {fig.format === "png" || fig.format === "svg" ? (
                  <div className="overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--paper)]">
                    <img
                      src={getFigureUrl(sessionId, fig.artifact_id)}
                      alt={fig.title}
                      loading="lazy"
                      className="mx-auto max-h-80 w-full object-contain"
                    />
                  </div>
                ) : (
                  <div className="studio-raised flex items-center justify-between p-4 text-xs text-[var(--muted)]">
                    <span>Deterministic PDF figure ({fig.plot_id})</span>
                    <a
                      href={getFigureUrl(sessionId, fig.artifact_id, true)}
                      download
                      className="studio-btn"
                    >
                      Download PDF
                    </a>
                  </div>
                )}
              </figure>
            ))}
          </div>
        ) : (
          <div className="studio-callout flex flex-wrap items-center justify-between gap-2 text-[var(--muted)]">
            <span>No exported figure artifacts registered in this session yet.</span>
            <button
              type="button"
              onClick={() => onNavigateTab("findings")}
              className="no-print studio-btn"
            >
              Inspect Tables &amp; Plots in Findings
            </button>
          </div>
        )}

        {tablePreviews.map((tbl) => (
          <div key={tbl.artifact_id} className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-semibold text-[var(--ink)]">
                Verified output: <span className="font-mono">{tbl.name}</span>{" "}
                <span className="font-normal text-[var(--muted)]">
                  ({tbl.total_rows.toLocaleString()} rows · {tbl.total_columns} columns)
                </span>
              </div>
              <button
                type="button"
                onClick={() => onOpenTableInFindings(tbl.artifact_id)}
                className="no-print studio-btn px-2.5 py-1 text-[11px]"
              >
                Open full table
              </button>
            </div>
            <div className="report-table-wrap">
              <table className="report-table text-left text-xs">
                <thead>
                  <tr>
                    {tbl.columns.map((col) => (
                      <th key={col} scope="col">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {tbl.rows.map((row, idx) => (
                    <tr key={`${tbl.artifact_id}-${idx}`}>
                      {tbl.columns.map((col) => (
                        <td key={col} className="tabular-num">
                          {formatCellValue(row[col])}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ))}
      </section>

      {/* Section 5: What can I conclude, and what remains uncertain? */}
      <section id="sec-conclusions" aria-labelledby="heading-conclusions" className="space-y-3">
        <h3 id="heading-conclusions" className="text-sm font-semibold text-[var(--ink)]">
          What can I conclude, and what remains uncertain?
        </h3>

        <div className="studio-card space-y-3 p-4 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <span className="font-semibold text-[var(--ink)]">Highest supported tier: </span>
              <span>{conclusions_and_uncertainty.evidence_label}</span>
            </div>
            <span className="font-mono text-xs text-[var(--muted)]">
              clinical_release_allowed=false
            </span>
          </div>

          {conclusions_and_uncertainty.abstained_aims.length > 0 && (
            <div className="space-y-1.5 border-t border-[var(--border)] pt-3 text-xs">
              <div className="font-semibold text-[var(--ink)]">Abstained aims (E_ABSTAIN):</div>
              {conclusions_and_uncertainty.abstained_aims.map((ab) => (
                <div key={ab.aim_id} className="studio-raised p-2.5">
                  <div className="font-mono font-semibold text-[var(--ink)]">{ab.aim_id}</div>
                  <p className="mt-0.5 text-[var(--body)]">{ab.question}</p>
                  {ab.blocking_gates.length > 0 && (
                    <p className="mt-1 text-[var(--muted)]">
                      Gates: {ab.blocking_gates.join(" ")}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}

          {conclusions_and_uncertainty.reviews.length > 0 && (
            <div className="space-y-1.5 border-t border-[var(--border)] pt-3 text-xs">
              <div className="font-semibold text-[var(--ink)]">Critic reviews:</div>
              <div className="flex flex-wrap gap-2">
                {conclusions_and_uncertainty.reviews.map((rev) => (
                  <span
                    key={rev.review_id}
                    className={`studio-badge ${
                      rev.verdict === "PASS" && !rev.stale ? "studio-badge-good" : "studio-badge-warn"
                    }`}
                  >
                    {rev.aim_id}: {rev.verdict} ({rev.claim_tier}
                    {rev.stale ? ", stale" : ""})
                  </span>
                ))}
              </div>
            </div>
          )}

          {conclusions_and_uncertainty.unmet_gates.length > 0 && (
            <div className="space-y-1 border-t border-[var(--border)] pt-3 text-xs text-[var(--muted)]">
              <div className="font-semibold text-[var(--ink)]">Open gates &amp; uncertainties:</div>
              <ul className="list-disc space-y-1 pl-5">
                {conclusions_and_uncertainty.unmet_gates.map((gate) => (
                  <li key={gate}>{gate}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </section>

      {/* Section 6: References & Custody */}
      <section id="sec-references" aria-labelledby="heading-references" className="space-y-3">
        <h3 id="heading-references" className="text-sm font-semibold text-[var(--ink)]">
          References
        </h3>
        {references.citations.length === 0 ? (
          <p className="text-xs text-[var(--muted)]">
            0 verified literature citations recorded in this session.
          </p>
        ) : (
          <ol className="list-decimal space-y-1.5 pl-5 text-xs text-[var(--body)]">
            {references.citations.map((cit, idx) => (
              <li key={`${cit.identifier || cit.title}-${idx}`}>
                <span className="font-medium text-[var(--ink)]">{cit.title}</span>
                {cit.year ? ` (${cit.year})` : ""}
                {cit.identifier ? ` · ${cit.identifier}` : ""}
              </li>
            ))}
          </ol>
        )}

        <div className="studio-raised flex flex-wrap items-center justify-between gap-2 p-3 text-xs text-[var(--muted)]">
          <span>
            Ledger:{" "}
            <strong className="text-[var(--ink)]">
              {custody.ledger_verified ? "Verified" : "Unverified"}
            </strong>{" "}
            ({custody.ledger_events} events) · DAG:{" "}
            <strong className="text-[var(--ink)]">
              {custody.dag_verified ? "Verified" : "Unverified"}
            </strong>{" "}
            ({custody.dag_nodes} nodes)
          </span>
          <span className="font-mono">Head SHA-256: {shortSha(custody.ledger_head_sha256, 20)}</span>
        </div>
      </section>
    </div>
  );
}
