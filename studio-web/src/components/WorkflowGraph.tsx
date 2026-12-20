import { useMemo } from "react";
import type {
  AimRecord,
  ReportArtifactRow,
  ReportBranchItem,
  ReportWorkflowGraph,
} from "../types";
import { recordedLabel, formatIsoShort, humanizeFilename, shortSha } from "./format";
import HarnessLifecycleVisual from "./HarnessLifecycleVisual";

interface Props {
  graph: ReportWorkflowGraph | null | undefined;
  branches?: ReportBranchItem[];
  inventory?: ReportArtifactRow[];
  aims?: AimRecord[];
  datasetsCount?: number;
  figuresCount?: number;
  verificationCount?: number;
  evidenceTier?: string;
  compact?: boolean;
  onInspectReceipt?: (runId: string) => void;
  onNavigateWorkflows?: () => void;
}

export default function WorkflowGraph({
  graph,
  branches = [],
  inventory = [],
  aims = [],
  datasetsCount = 0,
  figuresCount = 0,
  verificationCount = 0,
  evidenceTier,
  compact = false,
  onInspectReceipt,
  onNavigateWorkflows,
}: Props) {
  const artifactLookup = useMemo(() => {
    const map = new Map<string, ReportArtifactRow>();
    for (const item of inventory) {
      map.set(item.artifact_id, item);
    }
    return map;
  }, [inventory]);

  const steps = graph?.steps ?? [];
  const primarySteps = useMemo(() => steps.filter((s) => !s.is_failed_attempt), [steps]);
  const failedSteps = useMemo(() => steps.filter((s) => s.is_failed_attempt), [steps]);
  const lineageEdges = graph?.lineage_edges ?? [];
  const transitions = graph?.transitions ?? [];
  const backtracks = graph?.backtracks ?? [];
  const retiredBranches = branches.filter((b) => b.status === "retired");

  if (steps.length === 0 && branches.length === 0 && transitions.length === 0) {
    return null;
  }

  function artifactLabel(aid: string): string {
    const found = artifactLookup.get(aid);
    return found ? found.name : aid;
  }

  if (compact) {
    return (
      <div
        data-testid="workflow-trajectory-compact"
        className="studio-card space-y-3 p-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="space-y-0.5">
            <h4 className="text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">
              Multistep Analysis Trajectory
            </h4>
            <p className="text-xs text-[var(--muted)]">
              {primarySteps.length} completed{" "}
              {primarySteps.length === 1 ? "step" : "steps"}
              {lineageEdges.length > 0
                ? ` · ${lineageEdges.length} tracked data ${lineageEdges.length === 1 ? "transform" : "transforms"}`
                : ""}
              {backtracks.length > 0 || retiredBranches.length > 0
                ? ` · ${Math.max(backtracks.length, retiredBranches.length)} ${Math.max(backtracks.length, retiredBranches.length) === 1 ? "backtrack" : "backtracks"}`
                : ""}
              {failedSteps.length > 0
                ? ` · ${failedSteps.length} diagnostic ${failedSteps.length === 1 ? "retry" : "retries"}`
                : ""}
            </p>
          </div>
          {onNavigateWorkflows && (
            <button
              type="button"
              onClick={onNavigateWorkflows}
              className="no-print studio-btn px-2.5 py-1 text-[11px]"
            >
              Inspect lineage &amp; branches →
            </button>
          )}
        </div>

        <HarnessLifecycleVisual
          graph={graph}
          branches={branches}
          aims={aims}
          datasetsCount={datasetsCount}
          figuresCount={figuresCount}
          verificationCount={verificationCount}
          evidenceTier={evidenceTier}
          compact
          headingLevel="h4"
        />

        {primarySteps.length > 0 && (
          <ol className="flex flex-wrap items-center gap-2">
            {primarySteps.map((step, idx) => (
              <li key={step.run_id} className="flex items-center gap-2">
                <div className="studio-raised flex flex-col gap-0.5 px-3 py-2 text-xs">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono text-[10px] font-semibold text-[var(--muted)]">
                      Step {idx + 1}
                    </span>
                    <span className="font-semibold text-[var(--ink)]">
                      {step.step_name || humanizeFilename(step.kernel_id)}
                    </span>
                    <span className="studio-badge">{recordedLabel(step.evidence_tier)}</span>
                  </div>
                  <div className="text-[11px] text-[var(--muted)]">
                    {step.input_artifact_ids.length} in → {step.output_artifact_ids.length} out
                    {step.branch_id && !step.branch_id.endsWith(":main")
                      ? ` · branch ${step.branch_id}`
                      : ""}
                  </div>
                </div>
                {idx < primarySteps.length - 1 && (
                  <span aria-hidden="true" className="text-sm text-[var(--muted)]">
                    →
                  </span>
                )}
              </li>
            ))}
          </ol>
        )}

        {(backtracks.length > 0 || retiredBranches.length > 0) && (
          <div className="flex flex-wrap gap-2 border-t border-[var(--border)] pt-2.5 text-xs">
            {backtracks.map((bt) => (
              <div
                key={`${bt.branch_id}-${bt.created_at}`}
                className="studio-badge studio-badge-warn"
              >
                Backtracked {bt.title || bt.branch_id}
                {bt.reason ? `: ${bt.reason}` : ""}
              </div>
            ))}
            {backtracks.length === 0 &&
              retiredBranches.map((rb) => (
                <div key={rb.branch_id} className="studio-badge studio-badge-warn">
                  Retired branch: {rb.title || rb.branch_id}
                </div>
              ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div data-testid="workflow-graph-full" className="space-y-4">
      <HarnessLifecycleVisual
        graph={graph}
        branches={branches}
        aims={aims}
        datasetsCount={datasetsCount}
        figuresCount={figuresCount}
        verificationCount={verificationCount}
        evidenceTier={evidenceTier}
        headingLevel="h3"
      />

      {branches.length > 0 && (
        <div className="studio-card space-y-2.5 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-[var(--ink)]">
              Analysis Branches &amp; Backtracking ({branches.length})
            </h3>
            <span className="text-xs text-[var(--muted)]">
              Active paths stay sealed in custody while backtracked/retired branches remain auditable.
            </span>
          </div>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {branches.map((br) => (
              <div key={br.branch_id} className="studio-raised space-y-1 p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-[var(--ink)]">
                    {br.title || br.branch_id}
                  </span>
                  <span
                    className={`studio-badge ${
                      br.status === "active" ? "studio-badge-good" : "studio-badge-warn"
                    }`}
                  >
                    {br.is_main ? "main · " : ""}
                    {br.status}
                  </span>
                </div>
                <div className="font-mono text-[11px] text-[var(--muted)]">{br.branch_id}</div>
                {br.parent_branch_id && (
                  <div className="text-[11px] text-[var(--muted)]">
                    Forked from <span className="font-mono">{br.parent_branch_id}</span>
                  </div>
                )}
                <div className="text-[11px] text-[var(--muted)]">
                  {br.aim_ids.length} {br.aim_ids.length === 1 ? "aim" : "aims"} · {br.run_ids.length}{" "}
                  {br.run_ids.length === 1 ? "run" : "runs"}
                </div>
              </div>
            ))}
          </div>
          {backtracks.length > 0 && (
            <div className="space-y-1.5 border-t border-[var(--border)] pt-2.5 text-xs">
              <div className="font-semibold text-[var(--ink)]">Recorded Backtracks</div>
              {backtracks.map((bt) => (
                <div
                  key={`${bt.branch_id}-${bt.created_at}`}
                  className="studio-callout py-2 text-xs"
                >
                  <strong className="text-[var(--ink)]">{bt.title || bt.branch_id}</strong>
                  {bt.parent_branch_id ? ` (from ${bt.parent_branch_id})` : ""}:{" "}
                  <span>{bt.reason || "Branch retired and superseded by revised path."}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {primarySteps.length > 0 && (
        <div className="studio-card space-y-3 p-4">
          <h3 className="text-sm font-semibold text-[var(--ink)]">
            Multistep Execution &amp; Data Transformation Pipeline ({primarySteps.length})
          </h3>
          <ol className="space-y-3">
            {primarySteps.map((step, idx) => (
              <li key={step.run_id} className="studio-raised space-y-2 p-3.5 text-xs">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="studio-badge font-mono">Step {idx + 1}</span>
                      <span className="text-sm font-semibold text-[var(--ink)]">
                        {step.step_name || humanizeFilename(step.kernel_id)}
                      </span>
                      <span className="studio-badge studio-badge-good">
                        {step.status} ({recordedLabel(step.evidence_tier)})
                      </span>
                      {step.branch_id && (
                        <span className="studio-badge font-mono">{step.branch_id}</span>
                      )}
                    </div>
                    <div className="font-mono text-[11px] text-[var(--muted)]">
                      {step.kernel_id} · {step.execution_lane} · {step.run_id} ·{" "}
                      {formatIsoShort(step.created_at)}
                    </div>
                  </div>
                  {onInspectReceipt && (
                    <button
                      type="button"
                      onClick={() => onInspectReceipt(step.run_id)}
                      className="studio-btn px-2.5 py-1 text-[11px]"
                    >
                      Inspect Receipt
                    </button>
                  )}
                </div>

                {(step.input_artifact_ids.length > 0 || step.output_artifact_ids.length > 0) && (
                  <div className="grid grid-cols-1 gap-2 border-t border-[var(--border)] pt-2 md:grid-cols-2">
                    <div>
                      <div className="mb-1 text-[11px] font-medium text-[var(--muted)]">
                        Inputs ({step.input_artifact_ids.length})
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {step.input_artifact_ids.length === 0 ? (
                          <span className="text-[11px] text-[var(--subtle)]">None recorded</span>
                        ) : (
                          step.input_artifact_ids.slice(0, 8).map((aid) => {
                            const art = artifactLookup.get(aid);
                            return (
                              <span key={aid} className="studio-badge" title={aid}>
                                {artifactLabel(aid)}
                                {art?.count_1_verified && (
                                  <span className="text-[var(--good)]">COUNT-1</span>
                                )}
                              </span>
                            );
                          })
                        )}
                        {step.input_artifact_ids.length > 8 && (
                          <span className="studio-badge">
                            +{step.input_artifact_ids.length - 8} more
                          </span>
                        )}
                      </div>
                    </div>
                    <div>
                      <div className="mb-1 text-[11px] font-medium text-[var(--muted)]">
                        Derived Outputs ({step.output_artifact_ids.length})
                      </div>
                      <div className="flex flex-wrap gap-1">
                        {step.output_artifact_ids.length === 0 ? (
                          <span className="text-[11px] text-[var(--subtle)]">None recorded</span>
                        ) : (
                          step.output_artifact_ids.slice(0, 8).map((aid) => {
                            const art = artifactLookup.get(aid);
                            return (
                              <span key={aid} className="studio-badge" title={aid}>
                                {artifactLabel(aid)}
                                {art?.count_1_verified && (
                                  <span className="text-[var(--good)]">COUNT-1</span>
                                )}
                              </span>
                            );
                          })
                        )}
                        {step.output_artifact_ids.length > 8 && (
                          <span className="studio-badge">
                            +{step.output_artifact_ids.length - 8} more
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                )}

                {step.parent_run_id && (
                  <div className="text-[11px] text-[var(--muted)]">
                    Chained from parent run{" "}
                    <span className="font-mono text-[var(--ink)]">{step.parent_run_id}</span>
                  </div>
                )}
              </li>
            ))}
          </ol>

          {failedSteps.length > 0 && (
            <details className="report-disclosure">
              <summary>
                Failed or diagnostic attempts ({failedSteps.length})
              </summary>
              <ul className="mt-2.5 space-y-2 text-xs">
                {failedSteps.map((step) => (
                  <li key={step.run_id} className="studio-raised space-y-1 p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-[var(--ink)]">
                        {step.run_id} · {step.kernel_id}
                      </span>
                      <div className="flex items-center gap-2">
                        <span className="studio-badge studio-badge-bad">{step.status}</span>
                        {onInspectReceipt && (
                          <button
                            type="button"
                            onClick={() => onInspectReceipt(step.run_id)}
                            className="studio-btn px-2 py-0.5 text-[11px]"
                          >
                            Inspect Receipt
                          </button>
                        )}
                      </div>
                    </div>
                    {step.error && (
                      <p className="rounded bg-[var(--bad-soft)] px-2.5 py-1.5 font-mono text-[11px] text-[var(--bad)]">
                        {step.error}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}

      {lineageEdges.length > 0 && (
        <details className="report-disclosure">
          <summary>Artifact transformation lineage ({lineageEdges.length} edges)</summary>
          <div className="report-table-wrap mt-2.5 max-h-72">
            <table className="report-table text-left text-xs">
              <thead>
                <tr>
                  <th scope="col">Parent Artifact</th>
                  <th scope="col">Relation</th>
                  <th scope="col">Derived Artifact</th>
                  <th scope="col">COUNT-1 Ancestry</th>
                </tr>
              </thead>
              <tbody>
                {lineageEdges.map((edge, idx) => (
                  <tr key={`${edge.parent_artifact_id}-${edge.child_artifact_id}-${idx}`}>
                    <td className="font-medium text-[var(--ink)]">
                      {artifactLabel(edge.parent_artifact_id)}{" "}
                      <span className="font-mono text-[10px] text-[var(--muted)]">
                        ({edge.parent_artifact_id})
                      </span>
                    </td>
                    <td className="font-mono text-[11px] text-[var(--muted)]">{edge.relation}</td>
                    <td className="font-medium text-[var(--ink)]">
                      {artifactLabel(edge.child_artifact_id)}{" "}
                      <span className="font-mono text-[10px] text-[var(--muted)]">
                        ({edge.child_artifact_id})
                      </span>
                    </td>
                    <td>
                      <span
                        className={`studio-badge ${
                          edge.count_1_verified ? "studio-badge-good" : ""
                        }`}
                      >
                        {edge.count_1_verified ? "COUNT-1 verified" : "non-count / derived"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {transitions.length > 0 && (
        <details className="report-disclosure">
          <summary>Epistemic state transitions ({transitions.length})</summary>
          <div className="report-table-wrap mt-2.5 max-h-72">
            <table className="report-table text-left text-xs">
              <thead>
                <tr>
                  <th scope="col">Aim</th>
                  <th scope="col">Transition</th>
                  <th scope="col">Tier</th>
                  <th scope="col">Reason / Gate</th>
                  <th scope="col">Time</th>
                </tr>
              </thead>
              <tbody>
                {transitions.map((tr) => (
                  <tr key={`${tr.seq}-${tr.aim_id}`}>
                    <td className="font-mono font-medium text-[var(--ink)]">{tr.aim_id}</td>
                    <td className="font-mono">
                      {tr.from_state ? `${tr.from_state} → ` : ""}
                      <strong>{tr.to_state}</strong>
                    </td>
                    <td>
                      <span
                        className={`studio-badge ${
                          tr.to_state === "E6"
                            ? "studio-badge-good"
                            : tr.to_state === "E_ABSTAIN"
                              ? "studio-badge-warn"
                              : ""
                        }`}
                      >
                        {recordedLabel(tr.claim_tier)}
                      </span>
                    </td>
                    <td className="max-w-md text-[var(--body)]">
                      {tr.reason || tr.disposition || "—"}
                      {tr.run_id && (
                        <span className="ml-1 font-mono text-[10px] text-[var(--muted)]">
                          ({shortSha(tr.run_id, 14)})
                        </span>
                      )}
                    </td>
                    <td className="whitespace-nowrap font-mono text-[11px] text-[var(--muted)]">
                      {formatIsoShort(tr.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </div>
  );
}
