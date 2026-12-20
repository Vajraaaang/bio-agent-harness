import { useMemo } from "react";
import type { SessionReportPayload, StudioView } from "../types";
import {
  recordedLabel,
  historicalReportTier,
  isHistoricalTier,
  describeEvidenceTier,
  EVIDENCE_LADDER,
  formatBytes,
  formatCellValue,
  formatCount,
  humanizeFilename,
  isProportionColumn,
  naturalCompare,
  safeCitationHref,
  shortSha,
  sortRowsNaturally,
} from "./format";
import PlotlyFigureCard from "./PlotlyFigureCard";
import WorkflowGraph from "./WorkflowGraph";

interface Props {
  report: SessionReportPayload;
  sessionId: string;
  resolvedTheme: "light" | "dark";
  onNavigateTab: (view: StudioView) => void;
  onOpenTableInFindings: (artifactId: string) => void;
}

export default function ReportOverview({
  report,
  sessionId,
  resolvedTheme,
  onNavigateTab,
  onOpenTableInFindings,
}: Props) {
  const {
    kpis,
    data_and_design,
    questions,
    methods,
    findings_and_figures,
    conclusions_and_uncertainty,
    references,
  } = report;

  const datasets = useMemo(
    () => [...data_and_design.datasets].sort((a, b) => naturalCompare(a.name, b.name)),
    [data_and_design.datasets],
  );
  const inventory = data_and_design.artifact_inventory;
  const figures = findings_and_figures.figures;
  const tablePreviews = findings_and_figures.table_previews;
  const custody = references.custody;

  const keyFindings = report.key_findings ?? [];
  const primaryFindings = useMemo(
    () => keyFindings.filter((f) => f.category === "primary").slice(0, 4),
    [keyFindings],
  );
  const secondaryFindings = useMemo(() => {
    const primaryIds = new Set(primaryFindings.map((f) => f.id));
    return keyFindings.filter((f) => !primaryIds.has(f.id));
  }, [keyFindings, primaryFindings]);
  const verificationChecks = report.verification_checks ?? [];
  const primaryMethods = useMemo(
    () => methods.filter((m) => !m.is_failed_attempt),
    [methods],
  );
  const failedRuns = useMemo(
    () =>
      findings_and_figures.execution_diagnostics ??
      findings_and_figures.runs.filter((r) => r.is_failed_attempt || r.status === "failed"),
    [findings_and_figures.execution_diagnostics, findings_and_figures.runs],
  );

  const historical = historicalReportTier(report);
  const tierInfo = describeEvidenceTier(historical || kpis.evidence_tier);
  const evidenceLabel = recordedLabel(kpis.evidence_label);
  const humanTierLabel = historical
    ? tierInfo.humanLabel
    : recordedLabel(kpis.evidence_tier_label || conclusions_and_uncertainty.evidence_tier_label ||
        tierInfo.humanLabel);

  // A legacy report can carry its own "current" flags. Only L1 can be current now.
  const evidenceLadder = EVIDENCE_LADDER.map((entry) => ({
    tier: entry.code,
    label: entry.heading,
    description: entry.detail,
    current: !historical && entry.code === "L1" && tierInfo.code === "L1",
  }));

  const leadSummary =
    report.executive_summary?.lead ||
    conclusions_and_uncertainty.conclusions_summary ||
    null;

  return (
    <div data-testid="report-overview" className="space-y-7">
      {/* Editorial Hero Banner */}
      <section className="studio-hero space-y-3" aria-label="Research summary banner">
        <div className="studio-hero-meta flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>Companion Research Studio</span>
          <span aria-hidden="true">·</span>
          <span>
            {report.workspace_mode === "public_only"
              ? "Public RNA research"
              : "Offline private studio"}
          </span>
          <span aria-hidden="true">·</span>
          <span>{humanTierLabel}</span>
        </div>

        <h2 className="text-xl font-semibold tracking-tight sm:text-2xl">{report.headline}</h2>

        {leadSummary && <p className="studio-hero-lead text-sm sm:text-base">{leadSummary}</p>}

        {report.executive_summary?.scope_note && (
          <p className="text-xs leading-relaxed text-[var(--hero-muted)]">
            {report.executive_summary.scope_note}
          </p>
        )}

        <div className="no-print flex flex-wrap items-center justify-between gap-3 pt-1">
          <nav aria-label="Report sections" className="studio-hero-nav flex flex-wrap items-center gap-x-4 gap-y-1.5">
            {keyFindings.length > 0 && <a href="#sec-key-findings">Key Findings</a>}
            <a href="#sec-findings-figures">Figures &amp; Tables</a>
            <a href="#sec-data-design">Data &amp; Design</a>
            <a href="#sec-methods">Methods</a>
            <a href="#sec-conclusions">Conclusions &amp; Uncertainty</a>
            <a href="#sec-references">References</a>
          </nav>
          <button
            type="button"
            onClick={() => window.print()}
            className="rounded-full border border-white/25 bg-white/10 px-3.5 py-1 text-xs font-medium text-white transition hover:bg-white/20"
          >
            Print / Save PDF
          </button>
        </div>
      </section>

      {/* Compact Study Status Strip */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="studio-card p-3.5" data-testid="kpi-outcome">
          <div className="text-[11px] font-medium text-[var(--muted)]">Outcome</div>
          <div className="mt-1 text-base font-semibold leading-snug text-[var(--ink)]">
            {historical && "Historical only · "}{kpis.outcome}
          </div>
        </div>

        <div
          className="studio-card p-3.5"
          data-testid="kpi-evidence"
          title={tierInfo.scopeSummary}
        >
          <div className="text-[11px] font-medium text-[var(--muted)]">Evidence level</div>
          <div className="mt-1 text-sm font-semibold leading-snug text-[var(--ink)]">
            {evidenceLabel}
          </div>
          {humanTierLabel !== evidenceLabel && (
            <div className="mt-0.5 text-[11px] text-[var(--muted)]">{humanTierLabel}</div>
          )}
        </div>

        <div className="studio-card p-3.5" data-testid="kpi-datasets">
          <div className="text-[11px] font-medium text-[var(--muted)]">Datasets</div>
          <div className="mt-1 text-base font-semibold leading-snug tabular-num text-[var(--ink)]">
            {kpis.datasets.toLocaleString()}
          </div>
        </div>

        <div className="studio-card p-3.5" data-testid="kpi-analyses">
          <div className="text-[11px] font-medium text-[var(--muted)]">Completed analyses</div>
          <div className="mt-1 text-base font-semibold leading-snug tabular-num text-[var(--ink)]">
            {kpis.completed_analyses.toLocaleString()}
          </div>
        </div>

        <div className="studio-card p-3.5" data-testid="kpi-figures">
          <div className="text-[11px] font-medium text-[var(--muted)]">Figures</div>
          <div className="mt-1 text-base font-semibold leading-snug tabular-num text-[var(--ink)]">
            {kpis.figures.toLocaleString()}
          </div>
        </div>

        <div className="studio-card p-3.5" data-testid="kpi-citations">
          <div className="text-[11px] font-medium text-[var(--muted)]">Verified citations</div>
          <div className="mt-1 text-base font-semibold leading-snug tabular-num text-[var(--ink)]">
            {kpis.verified_citations.toLocaleString()}
          </div>
        </div>
      </div>

      {/* Primary Key Biological Findings */}
      {keyFindings.length > 0 && (
        <section
          id="sec-key-findings"
          aria-labelledby="heading-key-findings"
          className="studio-section-anchor space-y-3"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 id="heading-key-findings" className="text-base font-semibold text-[var(--ink)]">
              Key findings
            </h3>
            <span className="text-xs text-[var(--muted)]">
              Derived directly from custody-verified output tables
            </span>
          </div>

          {primaryFindings.length > 0 && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {primaryFindings.map((item) => (
                <article
                  key={item.id}
                  data-testid="key-finding-card"
                  className="studio-highlight-card flex flex-col justify-between gap-2"
                >
                  <div>
                    <div className="text-xs font-semibold text-[var(--ink)]">
                      {isHistoricalTier(item.evidence_level) && `${recordedLabel(item.evidence_level)} · `}
                      {item.label}
                    </div>
                    <div className="mt-1.5 text-base font-bold leading-snug tabular-num text-[var(--ink)]">
                      {item.headline_value}
                    </div>
                  </div>
                  <p className="text-xs leading-relaxed text-[var(--muted)]">{item.detail}</p>
                </article>
              ))}
            </div>
          )}

          {secondaryFindings.length > 0 && (
            <div className="studio-card p-4">
              <div className="mb-2.5 text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">
                Sensitivity, Composition &amp; Quality Context
              </div>
              <ul className="grid grid-cols-1 gap-3 md:grid-cols-2">
                {secondaryFindings.map((item) => (
                  <li key={item.id} className="studio-raised p-3 text-xs">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <span className="font-semibold text-[var(--ink)]">
                        {isHistoricalTier(item.evidence_level) && `${recordedLabel(item.evidence_level)} · `}
                        {item.label}
                      </span>
                      <span className="font-mono text-[11px] font-semibold tabular-num text-[var(--accent)]">
                        {item.headline_value}
                      </span>
                    </div>
                    <p className="mt-1 text-[var(--muted)]">{item.detail}</p>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>
      )}

      {/* Figures & Verified Tables */}
      <section
        id="sec-findings-figures"
        aria-labelledby="heading-findings"
        className="studio-section-anchor space-y-5"
      >
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 id="heading-findings" className="text-base font-semibold text-[var(--ink)]">
            What happened? — Figures &amp; verified tables
          </h3>
          {figures.length > 0 && (
            <button
              type="button"
              onClick={() => onNavigateTab("figures")}
              className="no-print studio-btn px-2.5 py-1 text-[11px]"
            >
              Open Figures gallery ({figures.length})
            </button>
          )}
        </div>

        {figures.length > 0 ? (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            {figures.map((fig) => (
              <PlotlyFigureCard
                key={fig.artifact_id}
                sessionId={sessionId}
                figure={fig}
                resolvedTheme={resolvedTheme}
                onOpenTableInFindings={onOpenTableInFindings}
              />
            ))}
          </div>
        ) : (
          <div className="studio-callout flex flex-wrap items-center justify-between gap-2 text-[var(--muted)]">
            <span>No figure artifacts registered in this session yet.</span>
            <button
              type="button"
              onClick={() => onNavigateTab("findings")}
              className="no-print studio-btn"
            >
              Inspect Tables &amp; Plots in Findings
            </button>
          </div>
        )}

        {tablePreviews.map((tbl) => {
          const sortedRows = sortRowsNaturally(tbl.columns, tbl.rows);
          const pctCols = new Set(
            tbl.columns.filter((c) =>
              isProportionColumn(
                c,
                sortedRows.map((r) => r[c]),
              ),
            ),
          );
          return (
            <div key={tbl.artifact_id} className="studio-card space-y-2.5 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="space-y-0.5">
                  <div className="text-sm font-semibold text-[var(--ink)]">
                    {tbl.title || humanizeFilename(tbl.name)}
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--muted)]">
                    <span className="font-mono text-[11px]">{tbl.name}</span>
                    <span>
                      {tbl.total_rows.toLocaleString()} rows × {tbl.total_columns} columns
                    </span>
                    {(tbl.truncated_columns ?? 0) > 0 && (
                      <span className="studio-badge">
                        Showing {tbl.columns.length} of {tbl.total_columns} cols
                      </span>
                    )}
                    {(tbl.truncated_rows ?? 0) > 0 && (
                      <span className="studio-badge">
                        Showing {sortedRows.length} of {tbl.total_rows.toLocaleString()} rows
                      </span>
                    )}
                  </div>
                </div>
                <div className="no-print flex items-center gap-1.5">
                  {tbl.csv_url && (
                    <a href={tbl.csv_url} download className="studio-btn px-2.5 py-1 text-[11px]">
                      Download CSV
                    </a>
                  )}
                  <button
                    type="button"
                    onClick={() => onOpenTableInFindings(tbl.artifact_id)}
                    className="studio-btn px-2.5 py-1 text-[11px]"
                  >
                    Open full table
                  </button>
                </div>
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
                    {sortedRows.map((row, idx) => (
                      <tr key={`${tbl.artifact_id}-${idx}`}>
                        {tbl.columns.map((col) => (
                          <td key={col} className="tabular-num">
                            {formatCellValue(row[col], {
                              asPercent: pctCols.has(col),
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
        })}

        {verificationChecks.length > 0 && (
          <div className="studio-card space-y-2.5 p-4">
            <h4 className="text-sm font-semibold text-[var(--ink)]">
              Independent Verification Checks ({verificationChecks.length})
            </h4>
            <div className="report-table-wrap">
              <table className="report-table text-left text-xs">
                <thead>
                  <tr>
                    <th scope="col">Check</th>
                    <th scope="col">Status</th>
                    <th scope="col">Observed Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {verificationChecks.map((vc, idx) => {
                    const ok = /pass|match|verified|ok|true/i.test(vc.outcome);
                    return (
                      <tr key={`${vc.check}-${idx}`}>
                        <th scope="row" className="font-medium text-[var(--ink)]">
                          {vc.check}
                        </th>
                        <td>
                          <span
                            className={`studio-badge ${ok ? "studio-badge-good" : "studio-badge-warn"}`}
                          >
                            {vc.outcome}
                          </span>
                        </td>
                        <td className="text-[var(--body)]">{vc.detail}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* Compact Multistep Trajectory & Backtrack Strip */}
        <WorkflowGraph
          graph={report.workflow_graph}
          branches={report.branches}
          inventory={inventory}
          aims={questions}
          datasetsCount={datasets.length}
          figuresCount={figures.length}
          verificationCount={verificationChecks.length}
          evidenceTier={kpis.evidence_tier}
          compact
          onNavigateWorkflows={() => onNavigateTab("workflows")}
        />

        {failedRuns.length > 0 && (
          <details className="report-disclosure">
            <summary>
              Execution diagnostics ({failedRuns.length} failed{" "}
              {failedRuns.length === 1 ? "attempt" : "attempts"} — excluded from primary findings)
            </summary>
            <div className="mt-2.5 space-y-2 text-xs">
              {failedRuns.map((run) => (
                <div key={run.run_id} className="studio-raised space-y-1 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono font-semibold text-[var(--ink)]">{run.run_id}</span>
                    <span className="studio-badge studio-badge-bad">{run.status}</span>
                  </div>
                  {run.error && (
                    <p className="font-mono text-[11px] text-[var(--bad)]">{run.error}</p>
                  )}
                </div>
              ))}
              <button
                type="button"
                onClick={() => onNavigateTab("workflows")}
                className="no-print studio-btn text-[11px]"
              >
                Inspect full workflow diagnostics →
              </button>
            </div>
          </details>
        )}
      </section>

      {/* Section: What data do I have? */}
      <section
        id="sec-data-design"
        aria-labelledby="heading-data-design"
        className="studio-section-anchor space-y-3"
      >
        <h3 id="heading-data-design" className="text-base font-semibold text-[var(--ink)]">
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
                    <td>
                      <span>{ds.representation}</span>
                      {ds.selected_layer && (
                        <span className="ml-1.5 font-mono text-[11px] text-[var(--muted)]">
                          ({ds.selected_layer})
                        </span>
                      )}
                    </td>
                    <td className="text-right tabular-num">{formatBytes(ds.size_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {data_and_design.design_and_estimand && (
          <div className="studio-callout space-y-1.5">
            <div>
              <strong className="font-semibold text-[var(--ink)]">Design &amp; estimand:</strong>{" "}
              <span>{data_and_design.design_and_estimand}</span>
            </div>
            {report.executive_summary?.specification_note && (
              <div className="text-xs text-[var(--muted)]">
                <strong className="font-medium text-[var(--ink)]">Specification attribution:</strong>{" "}
                {report.executive_summary.specification_note}
              </div>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--muted)]">
          <span>
            Full SHA-256 provenance for all {inventory.length} session artifacts is recorded in the
            Evidence tab.
          </span>
          <button
            type="button"
            onClick={() => onNavigateTab("evidence")}
            className="no-print studio-btn px-2.5 py-1 text-[11px]"
          >
            Inspect in Evidence →
          </button>
        </div>
      </section>

      {/* Section: What question am I investigating? */}
      <section aria-labelledby="heading-question" className="space-y-3">
        <h3 id="heading-question" className="text-base font-semibold text-[var(--ink)]">
          What question am I investigating?
        </h3>
        {questions.length === 0 ? (
          <p className="text-sm leading-relaxed text-[var(--muted)]">
            No formal research aims have been proposed for this session yet.
          </p>
        ) : (
          <div className="space-y-2.5">
            {questions.map((aim) => (
              <div key={aim.aim_id} className="studio-card p-4 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-xs font-semibold text-[var(--ink)]">
                    {aim.aim_id} · {aim.claim_type}
                  </span>
                  <span
                    className={`studio-badge ${
                      aim.epistemic_state === "E6" && aim.claim_tier === "L1"
                        ? "studio-badge-good"
                        : aim.epistemic_state === "E_ABSTAIN"
                          ? "studio-badge-warn"
                          : ""
                    }`}
                  >
                    {aim.epistemic_state} / {recordedLabel(aim.claim_tier)}
                  </span>
                </div>
                <p className="mt-1.5 font-medium leading-relaxed text-[var(--ink)]">
                  {aim.question}
                </p>
                {aim.estimand && (
                  <p className="mt-1 text-xs leading-relaxed text-[var(--muted)]">
                    <strong className="font-medium text-[var(--body)]">Estimand:</strong>{" "}
                    {aim.estimand}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Section: Which methods are appropriate, and why? */}
      <section
        id="sec-methods"
        aria-labelledby="heading-methods"
        className="studio-section-anchor space-y-3"
      >
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 id="heading-methods" className="text-base font-semibold text-[var(--ink)]">
            Which methods are appropriate, and why?
          </h3>
          {primaryMethods.length > 0 && (
            <button
              type="button"
              onClick={() => onNavigateTab("code")}
              className="no-print studio-btn px-2.5 py-1 text-[11px]"
            >
              Inspect executed code →
            </button>
          )}
        </div>

        {primaryMethods.length === 0 ? (
          <div className="studio-callout text-[var(--muted)]">
            No completed analysis plans recorded yet.
          </div>
        ) : (
          <div className="space-y-2.5">
            {primaryMethods.map((m, idx) => (
              <div key={m.plan_id} className="studio-card p-3.5 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="studio-badge font-mono">Step {m.step_index ?? idx + 1}</span>
                    <span className="font-semibold text-[var(--ink)]">
                      {m.step_name || humanizeFilename(m.kernel_id)}
                    </span>
                    <span className="font-mono text-xs text-[var(--muted)]">({m.kernel_id})</span>
                  </div>
                  <span className="studio-badge">
                    {m.execution_lane} · {m.purpose}
                  </span>
                </div>
                <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--muted)]">
                  {m.aim_id && <span>Aim: {m.aim_id}</span>}
                  <span>Calibration: {recordedLabel(m.calibration_status)}</span>
                  {(m.input_artifact_ids?.length ?? 0) > 0 && (
                    <span>{m.input_artifact_ids?.length} inputs</span>
                  )}
                  {(m.output_artifacts?.length ?? 0) > 0 && (
                    <span>{m.output_artifacts?.length} verified outputs</span>
                  )}
                  <span className="font-mono">plan {shortSha(m.plan_sha256, 10)}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Section: What can I conclude, and what remains uncertain? */}
      <section
        id="sec-conclusions"
        aria-labelledby="heading-conclusions"
        className="studio-section-anchor space-y-3"
      >
        <h3 id="heading-conclusions" className="text-base font-semibold text-[var(--ink)]">
          What can I conclude, and what remains uncertain?
        </h3>

        <div className="studio-card space-y-4 p-5 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <span className="font-semibold text-[var(--ink)]">
                {historical ? "Recorded tier" : "Highest supported tier"}{" "}
              </span>
              <span className="font-semibold text-[var(--accent)]">{humanTierLabel}</span>
              <span className="ml-1.5 text-xs text-[var(--muted)]">
                ({recordedLabel(conclusions_and_uncertainty.evidence_label)})
              </span>
            </div>
            <span className="studio-clinical-banner">clinical_release_allowed=false</span>
          </div>

          {conclusions_and_uncertainty.conclusions_summary && (
            <p className="leading-relaxed text-[var(--body)]">
              {conclusions_and_uncertainty.conclusions_summary}
            </p>
          )}

          <p className="text-xs leading-relaxed text-[var(--muted)]">{tierInfo.scopeSummary}</p>

          <details className="report-disclosure">
            <summary>About evidence levels (L1–L4)</summary>
            <ol className="mt-2.5 space-y-2 text-xs">
              {evidenceLadder.map((lvl) => (
                <li
                  key={lvl.tier}
                  className={`rounded-lg border p-2.5 ${
                    lvl.current
                      ? "border-[var(--accent)] bg-[var(--highlight-bg)]"
                      : "border-[var(--border)] bg-[var(--raised)]"
                  }`}
                >
                  <div className="font-semibold text-[var(--ink)]">
                    {lvl.label}
                    {lvl.current && (
                      <span className="ml-2 studio-badge studio-badge-good">Current</span>
                    )}
                  </div>
                  <p className="mt-0.5 text-[var(--muted)]">{lvl.description}</p>
                </li>
              ))}
            </ol>
          </details>

          {(conclusions_and_uncertainty.competing_explanations?.length ?? 0) > 0 && (
            <div className="space-y-1.5 border-t border-[var(--border)] pt-3 text-xs">
              <div className="font-semibold text-[var(--ink)]">
                Competing explanations &amp; study limits:
              </div>
              <ul className="list-disc space-y-1 pl-5 text-[var(--body)]">
                {conclusions_and_uncertainty.competing_explanations?.map((ex) => (
                  <li key={ex}>{ex}</li>
                ))}
              </ul>
            </div>
          )}

          {conclusions_and_uncertainty.abstained_aims.length > 0 && (
            <div className="space-y-1.5 border-t border-[var(--border)] pt-3 text-xs">
              <div className="font-semibold text-[var(--ink)]">Abstained aims (E_ABSTAIN):</div>
              {conclusions_and_uncertainty.abstained_aims.map((ab) => (
                <div key={ab.aim_id} className="studio-raised p-3">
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
                      rev.verdict === "PASS" && rev.claim_tier === "L1" && !rev.stale ? "studio-badge-good" : "studio-badge-warn"
                    }`}
                  >
                    {rev.aim_id}: {rev.verdict} ({recordedLabel(rev.claim_tier)}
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

      {/* Section: References & Custody */}
      <section
        id="sec-references"
        aria-labelledby="heading-references"
        className="studio-section-anchor space-y-3"
      >
        <h3 id="heading-references" className="text-base font-semibold text-[var(--ink)]">
          References &amp; custody
        </h3>
        {references.citations.length === 0 ? (
          <p className="text-xs text-[var(--muted)]">
            0 verified literature citations recorded in this session.
          </p>
        ) : (
          <ol className="list-decimal space-y-2 pl-5 text-xs leading-relaxed text-[var(--body)]">
            {references.citations.map((cit, idx) => {
              const href = safeCitationHref(cit.url, cit.identifier);
              return (
                <li key={`${cit.identifier || cit.title}-${idx}`}>
                  {href ? (
                    <a
                      href={href}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="studio-link font-medium"
                    >
                      {cit.title || cit.identifier}
                    </a>
                  ) : (
                    <span className="font-medium text-[var(--ink)]">{cit.title}</span>
                  )}
                  {cit.authors ? ` — ${cit.authors}` : ""}
                  {cit.journal ? `, ${cit.journal}` : ""}
                  {cit.year ? ` (${cit.year})` : ""}
                  {cit.identifier ? (
                    <span className="ml-1 font-mono text-[11px] text-[var(--muted)]">
                      · {cit.identifier}
                    </span>
                  ) : null}
                </li>
              );
            })}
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
