import type React from "react";
import { useEffect, useMemo } from "react";
import type {
  ReportArtifactRow,
  ReportBranchItem,
  ReportWorkflowGraph,
  RunReceiptDetail,
  SessionDetail,
} from "../types";
import { recordedLabel, basename, formatBytes, formatIsoShort, naturalCompare, shortSha } from "./format";
import WorkflowGraph from "./WorkflowGraph";

interface Props {
  detail: SessionDetail | null;
  inventory?: ReportArtifactRow[];
  workflowGraph?: ReportWorkflowGraph | null;
  branches?: ReportBranchItem[];
  readOnly: boolean;
  workspaceMode: string;
  uploadMessage: string | null;
  onFileUpload: (e: React.ChangeEvent<HTMLInputElement>) => Promise<void>;
  newAimId: string;
  setNewAimId: (v: string) => void;
  newAimQuestion: string;
  setNewAimQuestion: (v: string) => void;
  newAimClaimType: string;
  setNewAimClaimType: (v: string) => void;
  onProposeAim: (e: React.FormEvent) => Promise<void>;
  aimMessage: string | null;
  planAimId: string;
  setPlanAimId: (v: string) => void;
  planKernelId: string;
  setPlanKernelId: (v: string) => void;
  planPurpose: "confirmatory" | "exploratory" | "benchmark";
  setPlanPurpose: (v: "confirmatory" | "exploratory" | "benchmark") => void;
  planIdInput: string;
  setPlanIdInput: (v: string) => void;
  planParamsJson: string;
  setPlanParamsJson: (v: string) => void;
  l1Action: "freeze" | "run" | null;
  setL1Action: (action: "freeze" | "run" | null) => void;
  onFreezePlan: (e: React.FormEvent) => Promise<void>;
  onSubmitRun: (e: React.FormEvent) => Promise<void>;
  transitionAimId: string;
  setTransitionAimId: (v: string) => void;
  transitionTarget: string;
  setTransitionTarget: (v: string) => void;
  transitionTier: "none" | "L1";
  setTransitionTier: (v: "none" | "L1") => void;
  transitionReviewId: string;
  setTransitionReviewId: (v: string) => void;
  transitionReason: string;
  setTransitionReason: (v: string) => void;
  approvalsJson: string;
  setApprovalsJson: (v: string) => void;
  onTransitionAim: (e: React.FormEvent) => Promise<void>;
  reviewAimId: string;
  setReviewAimId: (v: string) => void;
  reviewRunId: string;
  setReviewRunId: (v: string) => void;
  reviewClaimType: string;
  setReviewClaimType: (v: string) => void;
  onSubmitReview: (e: React.FormEvent) => Promise<void>;
  workflowMessage: string | null;
  onInspectReceipt: (runId: string) => Promise<void>;
  inspectedReceipt: RunReceiptDetail | null;
  onCloseReceipt?: () => void;
}

export default function WorkflowsPanel(props: Props) {
  const {
    detail,
    inventory = [],
    workflowGraph,
    branches = [],
    readOnly,
    workspaceMode,
    uploadMessage,
    onFileUpload,
    newAimId,
    setNewAimId,
    newAimQuestion,
    setNewAimQuestion,
    newAimClaimType,
    setNewAimClaimType,
    onProposeAim,
    aimMessage,
    planAimId,
    setPlanAimId,
    planKernelId,
    setPlanKernelId,
    planPurpose,
    setPlanPurpose,
    planIdInput,
    setPlanIdInput,
    planParamsJson,
    setPlanParamsJson,
    l1Action,
    setL1Action,
    onFreezePlan,
    onSubmitRun,
    transitionAimId,
    setTransitionAimId,
    transitionTarget,
    setTransitionTarget,
    transitionTier,
    setTransitionTier,
    transitionReviewId,
    setTransitionReviewId,
    transitionReason,
    setTransitionReason,
    approvalsJson,
    setApprovalsJson,
    onTransitionAim,
    reviewAimId,
    setReviewAimId,
    reviewRunId,
    setReviewRunId,
    reviewClaimType,
    setReviewClaimType,
    onSubmitReview,
    workflowMessage,
    onInspectReceipt,
    inspectedReceipt,
    onCloseReceipt,
  } = props;

  useEffect(() => {
    if (!inspectedReceipt || !onCloseReceipt) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onCloseReceipt();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [inspectedReceipt, onCloseReceipt]);

  const inventoryMap = useMemo(() => {
    const m = new Map<string, ReportArtifactRow>();
    for (const item of inventory) m.set(item.artifact_id, item);
    return m;
  }, [inventory]);

  const groupedArtifacts = useMemo(() => {
    const groups: Record<string, Array<{ id: string; name: string; meta: string; size?: number | null }>> = {
      Inputs: [],
      Tables: [],
      Figures: [],
      "Scripts & Metadata": [],
    };
    for (const art of detail?.artifacts ?? []) {
      const inv = inventoryMap.get(art.artifact_id);
      const name = inv?.name || basename(art.relative_path) || art.artifact_id;
      const role = inv?.role;
      const fmt = art.format.toLowerCase();
      const entry = {
        id: art.artifact_id,
        name,
        meta: `${art.measurement_class} · ${fmt}`,
        size: inv?.size_bytes ?? null,
      };
      if (role === "input" || art.source_lane === "intake") {
        groups.Inputs.push(entry);
      } else if (role === "figure" || art.measurement_class === "plot_spec" || ["png", "svg", "pdf", "plotly_json"].includes(fmt)) {
        groups.Figures.push(entry);
      } else if (role === "table" || ["csv", "tsv", "parquet", "pq", "arrow", "ipc"].includes(fmt)) {
        groups.Tables.push(entry);
      } else {
        groups["Scripts & Metadata"].push(entry);
      }
    }
    groups.Inputs.sort((a, b) => naturalCompare(a.name, b.name));
    return groups;
  }, [detail?.artifacts, inventoryMap]);

  const runs = detail?.runs ?? [];

  return (
    <div className="space-y-5">
      {readOnly && (
        <div data-testid="read-only-notice" className="studio-callout text-xs">
          <strong className="font-semibold text-[var(--ink)]">Read-only report workspace</strong>{" "}
          <span>
            ({workspaceMode}) — multistep workflow lineage, branch history, and cryptographic run
            receipts are live for inspection while write actions remain disabled.
          </span>
        </div>
      )}

      {/* Aims (E0–E6) & Intake */}
      <div className="studio-card p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-sm font-semibold text-[var(--ink)]">Aims (E0–E6) &amp; Intake</h2>
          {!readOnly && (
            <label className="text-xs text-[var(--muted)]">
              Upload artifact:{" "}
              <input
                aria-label="Upload artifact"
                type="file"
                onChange={(e) => void onFileUpload(e)}
                className="ml-2 text-xs text-[var(--body)]"
              />
            </label>
          )}
        </div>
        {uploadMessage && (
          <p className="mb-2 text-xs font-medium text-[var(--good)]">{uploadMessage}</p>
        )}
        <ul className="space-y-2 text-xs">
          {(detail?.aims ?? []).map((aim) => (
            <li
              key={aim.aim_id}
              className="studio-raised flex flex-wrap items-start justify-between gap-2 px-3.5 py-2.5"
            >
              <div className="min-w-0 flex-1 space-y-0.5">
                <div>
                  <strong className="font-mono text-[var(--ink)]">{aim.aim_id}</strong>:{" "}
                  <span className="text-[var(--body)]">{aim.question}</span>
                </div>
                {aim.estimand && (
                  <div className="text-[11px] text-[var(--muted)]">Estimand: {aim.estimand}</div>
                )}
              </div>
              <span
                className={`studio-badge shrink-0 font-mono ${
                  aim.epistemic_state === "E6" && aim.claim_tier === "L1"
                    ? "studio-badge-good"
                    : aim.epistemic_state === "E_ABSTAIN"
                      ? "studio-badge-warn"
                      : ""
                }`}
              >
                {aim.epistemic_state} / {recordedLabel(aim.claim_tier)}
              </span>
            </li>
          ))}
        </ul>

        {!readOnly && (
          <form
            onSubmit={(e) => void onProposeAim(e)}
            className="mt-4 flex flex-wrap items-end gap-2 border-t border-[var(--border)] pt-3 text-xs"
          >
            <div>
              <label htmlFor="new-aim-id" className="block text-[var(--muted)]">
                Aim ID
              </label>
              <input
                id="new-aim-id"
                value={newAimId}
                onChange={(e) => setNewAimId(e.target.value)}
                placeholder="aim_2"
                className="studio-input mt-1"
              />
            </div>
            <div className="min-w-56 flex-1">
              <label htmlFor="new-aim-question" className="block text-[var(--muted)]">
                Research Question
              </label>
              <input
                id="new-aim-question"
                value={newAimQuestion}
                onChange={(e) => setNewAimQuestion(e.target.value)}
                placeholder="Is expression altered across donors?"
                className="studio-input mt-1 w-full"
              />
            </div>
            <div>
              <label htmlFor="new-aim-claim-type" className="block text-[var(--muted)]">
                Claim Type
              </label>
              <select
                id="new-aim-claim-type"
                value={newAimClaimType}
                onChange={(e) => setNewAimClaimType(e.target.value)}
                className="studio-input mt-1"
              >
                <option value="differential_expression">differential_expression</option>
                <option value="correlative_program">correlative_program</option>
                <option value="inferred_pseudotime">inferred_pseudotime</option>
                <option value="perturbation_causal">perturbation_causal</option>
                <option value="composition_shift">composition_shift</option>
                <option value="spatial_pattern">spatial_pattern</option>
                <option value="cell_communication">cell_communication</option>
                <option value="null_finding">null_finding</option>
              </select>
            </div>
            <button type="submit" className="studio-btn-primary">
              Propose Aim
            </button>
          </form>
        )}
        {aimMessage && <p className="mt-2 text-xs text-[var(--ink)]">{aimMessage}</p>}
      </div>

      {/* Full Multistep Analysis, Data Transformation & Backtracking Tree */}
      <WorkflowGraph
        graph={workflowGraph}
        branches={branches}
        inventory={inventory}
        aims={detail?.aims}
        datasetsCount={groupedArtifacts.Inputs.length}
        figuresCount={groupedArtifacts.Figures.length}
        onInspectReceipt={(runId) => void onInspectReceipt(runId)}
      />

      {/* Interactive Controls (private_offline) OR Balanced Grouped Artifact Directory (read_only) */}
      {!readOnly ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div className="studio-card space-y-3 p-4 text-xs">
            <h3 className="font-semibold text-[var(--ink)]">
              Registered Artifacts ({detail?.artifacts.length ?? 0})
            </h3>
            {Object.entries(groupedArtifacts).map(([groupName, items]) =>
              items.length > 0 ? (
                <div key={groupName} className="space-y-1">
                  <div className="text-[11px] font-semibold text-[var(--muted)]">
                    {groupName} ({items.length})
                  </div>
                  <ul className="space-y-1">
                    {items.map((art) => (
                      <li
                        key={art.id}
                        className="studio-raised flex items-center justify-between gap-2 px-2.5 py-1.5"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-medium text-[var(--ink)]">{art.name}</div>
                          {art.name !== art.id && (
                            <div className="font-mono text-[10px] text-[var(--subtle)]">{art.id}</div>
                          )}
                        </div>
                        <span className="shrink-0 text-[11px] text-[var(--muted)]">{art.meta}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null,
            )}
          </div>

          <div className="studio-card space-y-3 p-4 text-xs">
            <h3 className="font-semibold text-[var(--ink)]">Plans, Runs &amp; Critic Reviews</h3>
            <p className="text-[var(--muted)]">
              Frozen Plans: {detail?.plans?.length ?? 0} · Runs: {runs.length} · Reviews:{" "}
              {detail?.reviews?.length ?? 0}
            </p>

            <form
              onSubmit={(e) => void onFreezePlan(e)}
              onChangeCapture={(e) => {
                const target = e.target;
                if (!(target instanceof HTMLInputElement && target.type === "checkbox")) {
                  setL1Action(null);
                }
              }}
              className="space-y-2 border-t border-[var(--border)] pt-2"
            >
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label htmlFor="plan-aim-id" className="block text-[var(--muted)]">
                    Plan Aim ID
                  </label>
                  <input
                    id="plan-aim-id"
                    value={planAimId}
                    onChange={(e) => setPlanAimId(e.target.value)}
                    placeholder="aim_1"
                    className="studio-input mt-1 w-full"
                  />
                </div>
                <div>
                  <label htmlFor="plan-kernel-id" className="block text-[var(--muted)]">
                    Kernel
                  </label>
                  <select
                    id="plan-kernel-id"
                    value={planKernelId}
                    onChange={(e) => setPlanKernelId(e.target.value)}
                    className="studio-input mt-1 w-full"
                  >
                    <option value="bulk_de">bulk_de</option>
                    <option value="matrix_audit">matrix_audit</option>
                    <option value="dataset_transform">dataset_transform</option>
                    <option value="pseudobulk_aggregate">pseudobulk_aggregate</option>
                    <option value="scrna_pseudobulk_dreamlet">scrna_pseudobulk_dreamlet</option>
                    <option value="scrna_nb_countsplit">scrna_nb_countsplit</option>
                    <option value="spatial_svg">spatial_svg</option>
                    <option value="scrna_ccc">scrna_ccc</option>
                    <option value="scrna_propeller">scrna_propeller</option>
                    <option value="meta_analysis">meta_analysis</option>
                    <option value="pathways_ulm">pathways_ulm</option>
                  </select>
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label htmlFor="plan-purpose" className="block text-[var(--muted)]">
                    Purpose
                  </label>
                  <select
                    id="plan-purpose"
                    value={planPurpose}
                    onChange={(e) =>
                      setPlanPurpose(e.target.value as "confirmatory" | "exploratory" | "benchmark")
                    }
                    className="studio-input mt-1 w-full"
                  >
                    <option value="confirmatory">confirmatory</option>
                    <option value="exploratory">exploratory</option>
                    <option value="benchmark">benchmark</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="plan-id-input" className="block text-[var(--muted)]">
                    Plan ID (for run)
                  </label>
                  <input
                    id="plan-id-input"
                    value={planIdInput}
                    onChange={(e) => setPlanIdInput(e.target.value)}
                    placeholder="pln_..."
                    className="studio-input mt-1 w-full"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="plan-params-json" className="block text-[var(--muted)]">
                  Parameters JSON
                </label>
                <textarea
                  id="plan-params-json"
                  rows={2}
                  value={planParamsJson}
                  onChange={(e) => setPlanParamsJson(e.target.value)}
                  className="studio-input mt-1 w-full font-mono"
                />
              </div>
              <div className="flex flex-wrap gap-2">
                {planPurpose === "confirmatory" && (
                  <fieldset className="w-full space-y-2 rounded-lg border border-[var(--border)] p-3">
                    <legend className="px-1 font-semibold">L1 execution only</legend>
                    <p>
                      E5 requires two distinct signed approvals of the frozen plan.
                      V2 refuses L2 and L3 claims even after approval. Acknowledge each action separately.
                    </p>
                    {(["freeze", "run"] as const).map((action) => (
                      <label key={action} className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={l1Action === action}
                          onChange={(e) => setL1Action(e.target.checked ? action : null)}
                        />
                        I acknowledge L1 only for this {action}
                      </label>
                    ))}
                  </fieldset>
                )}
                <button
                  type="submit"
                  disabled={planPurpose === "confirmatory" && l1Action !== "freeze"}
                  className="studio-btn"
                >
                  Freeze Plan
                </button>
                <button
                  type="button"
                  disabled={planPurpose === "confirmatory" && (l1Action !== "run" || !planIdInput.trim())}
                  onClick={(e) => void onSubmitRun(e)}
                  className="studio-btn-primary"
                >
                  Submit Kernel Run
                </button>
              </div>
            </form>

            <form
              onSubmit={(e) => void onTransitionAim(e)}
              className="space-y-2 border-t border-[var(--border)] pt-2"
            >
              <div className="grid grid-cols-3 gap-2">
                <div>
                  <label htmlFor="trans-aim-id" className="block text-[var(--muted)]">
                    Transition Aim
                  </label>
                  <input
                    id="trans-aim-id"
                    value={transitionAimId}
                    onChange={(e) => setTransitionAimId(e.target.value)}
                    placeholder="aim_1"
                    className="studio-input mt-1 w-full"
                  />
                </div>
                <div>
                  <label htmlFor="trans-state" className="block text-[var(--muted)]">
                    Target State
                  </label>
                  <select
                    id="trans-state"
                    value={transitionTarget}
                    onChange={(e) => setTransitionTarget(e.target.value)}
                    className="studio-input mt-1 w-full"
                  >
                    <option value="E1">E1</option>
                    <option value="E2">E2</option>
                    <option value="E5">E5</option>
                    <option value="E3">E3</option>
                    <option value="E4">E4</option>
                    <option value="E6">E6</option>
                    <option value="E_ABSTAIN">E_ABSTAIN</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="trans-tier" className="block text-[var(--muted)]">
                    Tier
                  </label>
                  <select
                    id="trans-tier"
                    value={transitionTier}
                    onChange={(e) =>
                      setTransitionTier(e.target.value as "none" | "L1")
                    }
                    className="studio-input mt-1 w-full"
                  >
                    <option value="none">none</option>
                    <option value="L1">L1</option>
                  </select>
                </div>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label htmlFor="trans-review-id" className="block text-[var(--muted)]">
                    Review ID (for E6)
                  </label>
                  <input
                    id="trans-review-id"
                    value={transitionReviewId}
                    onChange={(e) => setTransitionReviewId(e.target.value)}
                    placeholder="rev-..."
                    className="studio-input mt-1 w-full"
                  />
                </div>
                <div>
                  <label htmlFor="trans-reason" className="block text-[var(--muted)]">
                    Reason
                  </label>
                  <input
                    id="trans-reason"
                    value={transitionReason}
                    onChange={(e) => setTransitionReason(e.target.value)}
                    placeholder="Optional transition rationale"
                    className="studio-input mt-1 w-full"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="approvals-json" className="block text-[var(--muted)]">
                  Ed25519 Approvals JSON
                </label>
                <textarea
                  id="approvals-json"
                  rows={2}
                  value={approvalsJson}
                  onChange={(e) => setApprovalsJson(e.target.value)}
                  className="studio-input mt-1 w-full font-mono"
                />
              </div>
              <button type="submit" className="studio-btn">
                Transition Aim
              </button>
            </form>

            <form
              onSubmit={(e) => void onSubmitReview(e)}
              className="space-y-2 border-t border-[var(--border)] pt-2"
            >
              <div className="grid grid-cols-3 gap-2">
                <div>
                  <label htmlFor="rev-aim-id" className="block text-[var(--muted)]">
                    Review Aim
                  </label>
                  <input
                    id="rev-aim-id"
                    value={reviewAimId}
                    onChange={(e) => setReviewAimId(e.target.value)}
                    placeholder="aim_1"
                    className="studio-input mt-1 w-full"
                  />
                </div>
                <div>
                  <label htmlFor="rev-run-id" className="block text-[var(--muted)]">
                    Run ID
                  </label>
                  <input
                    id="rev-run-id"
                    value={reviewRunId}
                    onChange={(e) => setReviewRunId(e.target.value)}
                    placeholder="run_..."
                    className="studio-input mt-1 w-full"
                  />
                </div>
                <div>
                  <label htmlFor="rev-tier" className="block text-[var(--muted)]">
                    Requested Tier
                  </label>
                  <select
                    id="rev-tier"
                    defaultValue="L1"
                    className="studio-input mt-1 w-full"
                  >
                    <option value="L1">L1</option>
                  </select>
                </div>
              </div>
              <div className="flex items-end gap-2">
                <div className="flex-1">
                  <label htmlFor="rev-claim-type" className="block text-[var(--muted)]">
                    Review Claim Type
                  </label>
                  <select
                    id="rev-claim-type"
                    value={reviewClaimType}
                    onChange={(e) => setReviewClaimType(e.target.value)}
                    className="studio-input mt-1 w-full"
                  >
                    <option value="differential_expression">differential_expression</option>
                    <option value="correlative_program">correlative_program</option>
                    <option value="inferred_pseudotime">inferred_pseudotime</option>
                    <option value="perturbation_causal">perturbation_causal</option>
                    <option value="composition_shift">composition_shift</option>
                    <option value="spatial_pattern">spatial_pattern</option>
                    <option value="cell_communication">cell_communication</option>
                    <option value="null_finding">null_finding</option>
                  </select>
                </div>
                <button type="submit" className="studio-btn">
                  Run Critic Review
                </button>
              </div>
            </form>

            {runs.length > 0 && (
              <ul className="space-y-1.5 border-t border-[var(--border)] pt-2">
                {runs.map((r) => (
                  <li
                    key={r.run_id}
                    className="studio-raised flex items-center justify-between gap-2 px-2.5 py-1.5"
                  >
                    <span className="font-mono text-[var(--ink)]">
                      {r.run_id} · {r.status} ({recordedLabel(r.evidence_tier)})
                    </span>
                    <button
                      type="button"
                      onClick={() => void onInspectReceipt(r.run_id)}
                      className="studio-btn px-2 py-0.5 text-[11px]"
                    >
                      Inspect Receipt
                    </button>
                  </li>
                ))}
              </ul>
            )}

            {workflowMessage && <p className="text-[var(--ink)]">{workflowMessage}</p>}
          </div>
        </div>
      ) : (
        <div className="studio-card space-y-3 p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-[var(--ink)]">
              Session Artifacts by Role ({detail?.artifacts.length ?? 0})
            </h3>
            <span className="text-[var(--muted)]">
              Plans: {detail?.plans?.length ?? 0} · Runs: {runs.length} · Reviews:{" "}
              {detail?.reviews?.length ?? 0}
            </span>
          </div>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            {Object.entries(groupedArtifacts).map(([groupName, items]) =>
              items.length > 0 ? (
                <div key={groupName} className="space-y-1.5">
                  <div className="text-xs font-semibold text-[var(--ink)]">
                    {groupName} ({items.length})
                  </div>
                  <ul className="max-h-64 space-y-1 overflow-auto pr-1">
                    {items.map((art) => (
                      <li
                        key={art.id}
                        className="studio-raised flex items-center justify-between gap-2 px-2.5 py-1.5"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-medium text-[var(--ink)]">{art.name}</div>
                          <div className="font-mono text-[10px] text-[var(--subtle)]">{art.id}</div>
                        </div>
                        <span className="shrink-0 tabular-num text-[11px] text-[var(--muted)]">
                          {art.size != null ? formatBytes(art.size) : art.meta}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null,
            )}
          </div>
          {workflowMessage && <p className="text-[var(--ink)]">{workflowMessage}</p>}
        </div>
      )}

      {/* Slide-over Receipt Inspector Drawer */}
      {inspectedReceipt && (
        <div
          role="dialog"
          aria-label={`Execution receipt for ${inspectedReceipt.run.run_id}`}
          className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-[1px]"
          onClick={(e) => {
            if (e.target === e.currentTarget) onCloseReceipt?.();
          }}
        >
          <div className="flex h-full w-full max-w-xl flex-col border-l border-[var(--border-strong)] bg-[var(--surface)] shadow-2xl">
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-5 py-3.5">
              <div className="min-w-0">
                <h3 className="truncate text-sm font-semibold text-[var(--ink)]">
                  Execution Receipt · {inspectedReceipt.run.run_id}
                </h3>
                <div className="mt-0.5 font-mono text-[11px] text-[var(--muted)]">
                  {inspectedReceipt.run.status} ({recordedLabel(inspectedReceipt.run.evidence_tier)}) ·{" "}
                  {inspectedReceipt.run.backend} · {formatIsoShort(inspectedReceipt.run.created_at)}
                </div>
              </div>
              {onCloseReceipt && (
                <button type="button" onClick={onCloseReceipt} className="studio-btn">
                  Close
                </button>
              )}
            </div>

            <div className="flex-1 space-y-3 overflow-auto p-5 text-xs">
              <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <div className="studio-raised p-2.5">
                  <dt className="text-[11px] text-[var(--muted)]">Plan SHA-256</dt>
                  <dd className="mt-0.5 break-all font-mono text-[11px] text-[var(--ink)]">
                    {shortSha(inspectedReceipt.run.plan_sha256, 28)}
                  </dd>
                </div>
                <div className="studio-raised p-2.5">
                  <dt className="text-[11px] text-[var(--muted)]">Receipt SHA-256</dt>
                  <dd className="mt-0.5 break-all font-mono text-[11px] text-[var(--ink)]">
                    {shortSha(inspectedReceipt.run.receipt_sha256, 28)}
                  </dd>
                </div>
              </dl>

              <pre
                data-testid="run-receipt-viewer"
                className="studio-code-block max-h-[65vh]"
              >
                {JSON.stringify(inspectedReceipt, null, 2)}
              </pre>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
