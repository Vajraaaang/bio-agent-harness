import type React from "react";
import type { RunReceiptDetail, SessionDetail } from "../types";

interface Props {
  detail: SessionDetail | null;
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
  onFreezePlan: (e: React.FormEvent) => Promise<void>;
  onSubmitRun: (e: React.FormEvent) => Promise<void>;
  transitionAimId: string;
  setTransitionAimId: (v: string) => void;
  transitionTarget: string;
  setTransitionTarget: (v: string) => void;
  transitionTier: "none" | "L1" | "L2" | "L3";
  setTransitionTier: (v: "none" | "L1" | "L2" | "L3") => void;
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
  reviewTier: "L1" | "L2" | "L3";
  setReviewTier: (v: "L1" | "L2" | "L3") => void;
  reviewClaimType: string;
  setReviewClaimType: (v: string) => void;
  onSubmitReview: (e: React.FormEvent) => Promise<void>;
  workflowMessage: string | null;
  onInspectReceipt: (runId: string) => Promise<void>;
  inspectedReceipt: RunReceiptDetail | null;
}

export default function WorkflowsPanel(props: Props) {
  const {
    detail,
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
    reviewTier,
    setReviewTier,
    reviewClaimType,
    setReviewClaimType,
    onSubmitReview,
    workflowMessage,
    onInspectReceipt,
    inspectedReceipt,
  } = props;

  return (
    <div className="space-y-4">
      {readOnly && (
        <div data-testid="read-only-notice" className="studio-callout text-xs">
          <strong className="font-semibold text-[var(--ink)]">Read-only report view</strong>{" "}
          <span>
            ({workspaceMode} workspace) — workflow inspection and receipt verification are active;
            mutations are blocked with 403 READ_ONLY_STUDIO.
          </span>
        </div>
      )}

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
              className="studio-raised flex items-center justify-between gap-2 px-3 py-2"
            >
              <span>
                <strong className="text-[var(--ink)]">{aim.aim_id}</strong>: {aim.question}
              </span>
              <span className="studio-badge font-mono shrink-0">
                {aim.epistemic_state} / {aim.claim_tier}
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

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <div className="studio-card p-4 text-xs">
          <h3 className="mb-2 font-semibold text-[var(--ink)]">
            Registered Artifacts ({detail?.artifacts.length ?? 0})
          </h3>
          <ul className="space-y-1.5">
            {(detail?.artifacts ?? []).map((art) => (
              <li
                key={art.artifact_id}
                className="studio-raised flex items-center justify-between gap-2 px-2.5 py-1.5"
              >
                <span className="font-mono text-[var(--ink)]">{art.artifact_id}</span>
                <span className="text-[var(--muted)]">
                  {art.measurement_class} · {art.format}
                </span>
              </li>
            ))}
          </ul>
        </div>

        <div className="studio-card space-y-3 p-4 text-xs">
          <h3 className="font-semibold text-[var(--ink)]">Plans, Runs &amp; Critic Reviews</h3>
          <p className="text-[var(--muted)]">
            Frozen Plans: {detail?.plans?.length ?? 0} · Runs: {detail?.runs?.length ?? 0} ·
            Reviews: {detail?.reviews?.length ?? 0}
          </p>

          {!readOnly && (
            <>
              <form
                onSubmit={(e) => void onFreezePlan(e)}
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
                  <button type="submit" className="studio-btn">
                    Freeze Plan
                  </button>
                  <button
                    type="button"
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
                        setTransitionTier(e.target.value as "none" | "L1" | "L2" | "L3")
                      }
                      className="studio-input mt-1 w-full"
                    >
                      <option value="none">none</option>
                      <option value="L1">L1</option>
                      <option value="L2">L2</option>
                      <option value="L3">L3</option>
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
                      value={reviewTier}
                      onChange={(e) => setReviewTier(e.target.value as "L1" | "L2" | "L3")}
                      className="studio-input mt-1 w-full"
                    >
                      <option value="L1">L1</option>
                      <option value="L2">L2</option>
                      <option value="L3">L3</option>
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
            </>
          )}

          {(detail?.runs ?? []).length > 0 && (
            <ul className="space-y-1.5 border-t border-[var(--border)] pt-2">
              {(detail?.runs ?? []).map((r) => (
                <li
                  key={r.run_id}
                  className="studio-raised flex items-center justify-between gap-2 px-2.5 py-1.5"
                >
                  <span className="font-mono text-[var(--ink)]">
                    {r.run_id} · {r.status} ({r.evidence_tier})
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
          {inspectedReceipt && (
            <pre
              data-testid="run-receipt-viewer"
              className="studio-raised max-h-48 overflow-auto p-2.5 font-mono text-[11px] text-[var(--ink)]"
            >
              {JSON.stringify(inspectedReceipt, null, 2)}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}
