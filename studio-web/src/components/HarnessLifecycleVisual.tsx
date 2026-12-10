import { useEffect, useId, useMemo, useState } from "react";
import type { AimRecord, ReportBranchItem, ReportWorkflowGraph } from "../types";

export interface HarnessLifecycleVisualProps {
  graph?: ReportWorkflowGraph | null;
  branches?: ReportBranchItem[];
  aims?: AimRecord[];
  datasetsCount?: number;
  figuresCount?: number;
  verificationCount?: number;
  evidenceTier?: string;
  defaultMode?: "session" | "demo";
  compact?: boolean;
  headingLevel?: "h2" | "h3" | "h4";
}

type BeatId =
  | "intake"
  | "design"
  | "transform"
  | "critic_fail"
  | "backtrack"
  | "revised_pass"
  | "sealed";

interface LifecycleBeat {
  id: BeatId;
  shortCode: string;
  label: string;
  stageBadge: string;
  title: string;
  description: string;
  toolCue: string;
  tone: "info" | "warn" | "good";
}

const DEMO_BEATS: LifecycleBeat[] = [
  {
    id: "intake",
    shortCode: "E0",
    label: "Intake",
    stageBadge: "E0 · Intake & Custody",
    title: "Hash raw RNA-seq matrices & verify COUNT-1 ancestry",
    description:
      "Each input file is fingerprinted into the SHA-256 ExecutionDAG and audited back to raw nonnegative integer counts before any analysis runs.",
    toolCue: "intake_inspect · ExecutionDAG",
    tone: "info",
  },
  {
    id: "design",
    shortCode: "E1",
    label: "Design",
    stageBadge: "E1 · Design & Rank Audit",
    title: "Audit biological units, covariates, and design rank",
    description:
      "Checks whether donor/embryo replicates are independent and whether covariates (stage, batch, capture) leave the target contrast estimable.",
    toolCue: "design_audit · Rank Check",
    tone: "info",
  },
  {
    id: "transform",
    shortCode: "E2",
    label: "Transform",
    stageBadge: "E2 · Multistep Data Transforms",
    title: "Transform & chain derived datasets across frozen steps",
    description:
      "Runs dataset_transform, pseudobulk_aggregate, countsplit, or exploratory scripts, staging verified outputs forward with sticky COUNT-1 lineage.",
    toolCue: "dataset_transform · T1 → T2",
    tone: "info",
  },
  {
    id: "critic_fail",
    shortCode: "E3/E4",
    label: "Gate Hold",
    stageBadge: "E3/E4 · Independent Critic Gate",
    title: "Initial path hits a confounded covariate or failed gate",
    description:
      "When a design is rank-deficient, COUNT-1 is violated, or independent verification fails, the critic blocks progression instead of publishing bad claims.",
    toolCue: "critic_review · Gate Hold / E_ABSTAIN",
    tone: "warn",
  },
  {
    id: "backtrack",
    shortCode: "Backtrack",
    label: "Backtrack & Fork",
    stageBadge: "Backtrack · branch_manage",
    title: "Sweep back to verified checkpoint, retire dead end, and fork",
    description:
      "Retires the dead-end branch monotonically in custody, runs propagate_invalidation on stale aims/reviews, and forks a clean active branch.",
    toolCue: "branch_manage(backtrack) · propagate_invalidation",
    tone: "warn",
  },
  {
    id: "revised_pass",
    shortCode: "E4/E5",
    label: "Revised Pass",
    stageBadge: "E4/E5 · Revised Branch Passes",
    title: "Forked branch passes critic review with clean sensitivity",
    description:
      "The revised estimand or stratified transform runs on the active revised branch, clears independent verification, and gates confirmatory E5.",
    toolCue: "critic_review(PASS) · Ed25519 (E5)",
    tone: "good",
  },
  {
    id: "sealed",
    shortCode: "E6",
    label: "Sealed",
    stageBadge: "E6 · Custody-Sealed Report",
    title: "Seal interactive Plotly figures, tables & signed archive",
    description:
      "Emits custody-bound interactive Plotly charts, verified tables, and a SHA-256 package.zip while keeping clinical_release_allowed=false.",
    toolCue: "aim_transition(E6) · package.zip",
    tone: "good",
  },
];

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

type NodeVisualState = "idle" | "done" | "active" | "warn" | "backtrack" | "retired";

function StatusGlyph({
  state,
  x,
  y,
}: {
  state: NodeVisualState;
  x: number;
  y: number;
}) {
  if (state === "done") {
    return (
      <g aria-hidden="true" transform={`translate(${x}, ${y})`}>
        <circle r={8} className="harness-glyph-good-bg" />
        <path
          d="M -3.4 0.2 L -1 2.7 L 3.7 -2.4"
          fill="none"
          strokeWidth={1.7}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="harness-glyph-fg"
        />
      </g>
    );
  }
  if (state === "warn") {
    return (
      <g aria-hidden="true" transform={`translate(${x}, ${y})`}>
        <circle r={8} className="harness-glyph-warn-bg" />
        <path
          d="M 0 -3.4 L 0 0.8 M 0 3.2 L 0 3.6"
          fill="none"
          strokeWidth={1.8}
          strokeLinecap="round"
          className="harness-glyph-fg"
        />
      </g>
    );
  }
  if (state === "backtrack") {
    return (
      <g aria-hidden="true" transform={`translate(${x}, ${y})`}>
        <circle r={8} className="harness-glyph-warn-bg" />
        <path
          d="M 3 1 A 3.4 3.4 0 1 0 -2.6 -2.3 M -3.6 -0.2 L -2.6 -2.6 L -0.2 -2.0"
          fill="none"
          strokeWidth={1.5}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="harness-glyph-fg"
        />
      </g>
    );
  }
  if (state === "retired") {
    return (
      <g aria-hidden="true" transform={`translate(${x}, ${y})`}>
        <rect x={-7.5} y={-7.5} width={15} height={15} rx={4} className="harness-glyph-muted-bg" />
        <path
          d="M -2.8 -0.6 L -2.8 -2.3 A 2.8 2.8 0 0 1 2.8 -2.3 L 2.8 -0.6 M -3.6 -0.6 H 3.6 V 4.2 H -3.6 Z"
          fill="none"
          strokeWidth={1.3}
          strokeLinecap="round"
          strokeLinejoin="round"
          className="harness-glyph-muted-fg"
        />
      </g>
    );
  }
  if (state === "active") {
    return (
      <g aria-hidden="true" transform={`translate(${x}, ${y})`}>
        <circle r={8} className="harness-glyph-info-bg" />
        <circle r={2.8} className="harness-glyph-fg-fill" />
      </g>
    );
  }
  return null;
}

export default function HarnessLifecycleVisual({
  graph,
  branches = [],
  aims = [],
  datasetsCount = 0,
  figuresCount = 0,
  verificationCount = 0,
  evidenceTier,
  defaultMode,
  compact = false,
  headingLevel = "h3",
}: HarnessLifecycleVisualProps) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const titleId = `harness-svg-title-${uid}`;
  const arrowForwardId = `harness-arrow-fwd-${uid}`;
  const arrowBacktrackId = `harness-arrow-back-${uid}`;
  const arrowRevisedId = `harness-arrow-rev-${uid}`;
  const arrowRetiredId = `harness-arrow-ret-${uid}`;

  const steps = graph?.steps ?? [];
  const lineageEdges = graph?.lineage_edges ?? [];
  const transitions = graph?.transitions ?? [];
  const backtracks = graph?.backtracks ?? [];
  const hasSessionData =
    steps.length > 0 ||
    branches.length > 0 ||
    aims.length > 0 ||
    transitions.length > 0 ||
    datasetsCount > 0;

  const [mode, setMode] = useState<"session" | "demo">(
    defaultMode ?? (hasSessionData ? "session" : "demo"),
  );
  const [beatIndex, setBeatIndex] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(() => !prefersReducedMotion());

  const effectiveMode: "session" | "demo" = hasSessionData ? mode : "demo";

  const sessionBeats = useMemo<LifecycleBeat[]>(() => {
    const primarySteps = steps.filter((s) => !s.is_failed_attempt);
    const failedSteps = steps.filter((s) => s.is_failed_attempt);
    const abstainedAims = aims.filter((a) => a.epistemic_state === "E_ABSTAIN");
    const sealedAims = aims.filter((a) => a.epistemic_state === "E6");
    const retiredBranches = branches.filter((b) => b.status === "retired");
    const activeBranches = branches.filter((b) => b.status === "active");
    const tierLabel = evidenceTier || (sealedAims[0]?.claim_tier ?? "L1");

    const stepNames = primarySteps
      .slice(0, 3)
      .map((s, i) => `Step ${i + 1}: ${s.step_name || s.kernel_id}`)
      .join(" → ");

    return [
      {
        id: "intake",
        shortCode: "E0",
        label: "Intake",
        stageBadge: "E0 · Session Intake",
        title:
          datasetsCount > 0
            ? `Fingerprinted ${datasetsCount} ${datasetsCount === 1 ? "dataset" : "datasets"} into ExecutionDAG`
            : "Session intake & custody ledger initialized",
        description:
          "Input files are SHA-256 hashed in the SQLite WAL ledger and audited for COUNT-1 measurement ancestry before downstream execution.",
        toolCue: `${datasetsCount} inputs · SHA-256 verified`,
        tone: "info",
      },
      {
        id: "design",
        shortCode: "E1",
        label: "Design",
        stageBadge: "E1 · Design & Estimand",
        title: `${aims.length || 1} ${aims.length === 1 ? "aim" : "aims"} audited for biological-unit rank & estimability`,
        description:
          abstainedAims.length > 0
            ? `${abstainedAims[0].aim_id} was checked for rank & biological-unit estimability before model fitting.`
            : "Biological units, covariates, and contrasts were audited prior to freezing execution plans.",
        toolCue: `${aims.length || 1} aims · design_audit`,
        tone: "info",
      },
      {
        id: "transform",
        shortCode: "E2",
        label: "Transform",
        stageBadge: "E2 · Chained Execution",
        title: `${primarySteps.length} completed ${primarySteps.length === 1 ? "step" : "steps"}${lineageEdges.length > 0 ? ` · ${lineageEdges.length} lineage edges` : ""}`,
        description:
          stepNames ||
          "Frozen plans run inside the sandboxed runtime, chaining verified derived tables and matrices forward.",
        toolCue:
          lineageEdges.length > 0
            ? `${lineageEdges.length} artifact_lineage edges`
            : `${primarySteps.length} verified runs`,
        tone: "info",
      },
      {
        id: "critic_fail",
        shortCode: "E3/E4",
        label: "Gate Hold",
        stageBadge: "E3/E4 · Gate Holds & Retries",
        title:
          abstainedAims.length > 0 || failedSteps.length > 0
            ? `${abstainedAims.length} abstained ${abstainedAims.length === 1 ? "aim" : "aims"} · ${failedSteps.length} diagnostic ${failedSteps.length === 1 ? "retry" : "retries"}`
            : "Critic gate evaluated claim boundaries & sensitivity",
        description:
          abstainedAims.length > 0
            ? `${abstainedAims.map((a) => a.aim_id).join(", ")} entered E_ABSTAIN so unsupported causal/embryo claims stayed blocked.`
            : failedSteps.length > 0
              ? `${failedSteps.length} earlier diagnostic ${failedSteps.length === 1 ? "attempt" : "attempts"} failed custody checks and stayed excluded from primary findings.`
              : "Independent critic checks verified measurement scale, multiplicity, and biological-unit scope.",
        toolCue:
          abstainedAims.length > 0
            ? `${abstainedAims[0].aim_id} → E_ABSTAIN`
            : `${failedSteps.length} diagnostic retries`,
        tone: abstainedAims.length > 0 || failedSteps.length > 0 ? "warn" : "info",
      },
      {
        id: "backtrack",
        shortCode: "Backtrack",
        label: "Backtrack & Fork",
        stageBadge: "Backtrack · Branch Recovery",
        title:
          backtracks.length > 0 || retiredBranches.length > 0
            ? `${Math.max(backtracks.length, retiredBranches.length)} recorded ${Math.max(backtracks.length, retiredBranches.length) === 1 ? "backtrack" : "backtracks"} across ${branches.length} branches`
            : "Pivoted to valid descriptive scope while preserving failed attempts",
        description:
          backtracks.length > 0
            ? backtracks
                .map((b) => `${b.title || b.branch_id}: ${b.reason || "Retired and superseded"}`)
                .join("; ")
            : `When an aim or step cannot clear E3/E4, branch_manage sweeps back to the last valid checkpoint, retires dead ends, and advances ${activeBranches.length || 1} active branch.`,
        toolCue:
          backtracks.length > 0
            ? `${backtracks.length} branch_manage backtrack`
            : `${activeBranches.length || 1} active · ${retiredBranches.length} retired`,
        tone: "warn",
      },
      {
        id: "revised_pass",
        shortCode: "E4/E5",
        label: "Revised Pass",
        stageBadge: "E4/E5 · Verification",
        title:
          verificationCount > 0
            ? `${verificationCount} independent verification checks passed (${tierLabel})`
            : `Active branch verified at ${tierLabel}`,
        description:
          "The surviving active branch passed independent verification and critic review within the honest scope supported by the data.",
        toolCue: `${tierLabel} · critic_review PASS`,
        tone: "good",
      },
      {
        id: "sealed",
        shortCode: "E6",
        label: "Sealed",
        stageBadge: "E6 · Custody-Sealed Report",
        title: `Sealed ${sealedAims.length || 1} ${sealedAims.length === 1 ? "aim" : "aims"} · ${figuresCount} interactive figures`,
        description:
          "Verified tables, interactive Plotly figures, and cryptographic receipts are sealed in the workspace ledger with clinical_release_allowed=false.",
        toolCue: `${figuresCount} Plotly figures · E6 (${tierLabel})`,
        tone: "good",
      },
    ];
  }, [aims, backtracks, branches, datasetsCount, evidenceTier, figuresCount, lineageEdges.length, steps, verificationCount]);

  const beats = effectiveMode === "session" ? sessionBeats : DEMO_BEATS;
  const activeBeat = beats[beatIndex] ?? beats[0];

  useEffect(() => {
    if (!isPlaying) return;
    const timer = window.setInterval(() => {
      setBeatIndex((prev) => (prev + 1) % beats.length);
    }, 2800);
    return () => window.clearInterval(timer);
  }, [isPlaying, beats.length]);

  function selectBeat(idx: number) {
    setIsPlaying(false);
    setBeatIndex(((idx % beats.length) + beats.length) % beats.length);
  }

  function stepBeat(delta: number) {
    setIsPlaying(false);
    setBeatIndex((prev) => (prev + delta + beats.length) % beats.length);
  }

  const isBacktrackBeat = activeBeat.id === "backtrack";
  const isGateHold = activeBeat.id === "critic_fail";
  const isRevisedActive =
    activeBeat.id === "backtrack" ||
    activeBeat.id === "revised_pass" ||
    activeBeat.id === "sealed";
  const isRetiredShown =
    activeBeat.id === "critic_fail" ||
    activeBeat.id === "backtrack" ||
    activeBeat.id === "revised_pass" ||
    activeBeat.id === "sealed";

  function nodeState(nodeIdx: number): NodeVisualState {
    if (activeBeat.id === "backtrack") {
      if (nodeIdx === 0) return "done";
      if (nodeIdx === 1 || nodeIdx === 2) return "active";
      if (nodeIdx === 3) return "warn";
      return "idle";
    }
    if (activeBeat.id === "critic_fail") {
      if (nodeIdx < 3) return "done";
      if (nodeIdx === 3) return "warn";
      return "idle";
    }
    const stageMap: Record<BeatId, number> = {
      intake: 0,
      design: 1,
      transform: 2,
      critic_fail: 3,
      backtrack: 2,
      revised_pass: 4,
      sealed: 5,
    };
    const targetIdx = stageMap[activeBeat.id];
    if (nodeIdx < targetIdx) return "done";
    if (nodeIdx === targetIdx) return activeBeat.id === "sealed" ? "done" : "active";
    return "idle";
  }

  const HeadingTag = headingLevel;

  const nodes: Array<{
    idx: number;
    beatTarget: number;
    x: number;
    w: number;
    h: number;
    code: string;
    name: string;
    sub: string;
  }> = [
    { idx: 0, beatTarget: 0, x: 82, w: 112, h: 64, code: "E0", name: "Intake", sub: "SHA-256 · COUNT-1" },
    { idx: 1, beatTarget: 1, x: 236, w: 116, h: 64, code: "E1", name: "Design Audit", sub: "Rank & unit check" },
    { idx: 2, beatTarget: 2, x: 394, w: 124, h: 68, code: "E2", name: "Transform", sub: "T1 → T2 chained" },
    { idx: 3, beatTarget: 3, x: 556, w: 120, h: 64, code: "E3/E4", name: "Critic Gate", sub: "Verify or veto" },
    { idx: 4, beatTarget: 5, x: 716, w: 116, h: 64, code: "E5", name: "Sign-Off", sub: "Ed25519 / L1–L3" },
    { idx: 5, beatTarget: 6, x: 876, w: 116, h: 64, code: "E6", name: "Sealed Report", sub: "Plotly + .zip" },
  ];

  const segments: Array<{
    key: string;
    d: string;
    active: boolean;
  }> = [
    { key: "e0-e1", d: "M 138 104 L 176 104", active: beatIndex >= 1 },
    { key: "e1-e2", d: "M 294 104 L 330 104", active: beatIndex >= 2 },
    { key: "e2-e3", d: "M 456 104 L 494 104", active: beatIndex >= 3 && !isBacktrackBeat },
    { key: "e3-e5", d: "M 616 104 L 656 104", active: beatIndex >= 5 },
    { key: "e5-e6", d: "M 774 104 L 816 104", active: beatIndex >= 6 },
  ];

  return (
    <section
      aria-label="Automated RNA-seq Harness Stages and Backtracking"
      data-testid="harness-lifecycle-visual"
      data-playing={isPlaying ? "true" : "false"}
      data-beat={activeBeat.id}
      className={`harness-stage-shell ${compact ? "harness-stage-compact" : ""}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] px-4 py-2.5">
        <div className="min-w-0 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <HeadingTag className="text-xs font-semibold uppercase tracking-wide text-[var(--ink)]">
              Automated Harness Loop · Stages &amp; Backtracking
            </HeadingTag>
            <span
              className={`studio-badge ${
                activeBeat.tone === "good"
                  ? "studio-badge-good"
                  : activeBeat.tone === "warn"
                    ? "studio-badge-warn"
                    : "studio-badge-info"
              }`}
            >
              {activeBeat.shortCode}
            </span>
          </div>
          <p className="text-[11px] text-[var(--muted)]">
            Multistep transforms chain forward; failed gates sweep back via{" "}
            <code className="font-mono">branch_manage</code> while preserving dead-end branches in custody.
          </p>
        </div>

        <div className="no-print flex flex-wrap items-center gap-1.5">
          {hasSessionData && (
            <div
              role="group"
              aria-label="Diagram mode"
              className="mr-1 inline-flex rounded-lg border border-[var(--border)] bg-[var(--raised)] p-0.5"
            >
              <button
                type="button"
                aria-pressed={effectiveMode === "session"}
                onClick={() => setMode("session")}
                className={`harness-mode-btn ${effectiveMode === "session" ? "is-selected" : ""}`}
              >
                This Session
              </button>
              <button
                type="button"
                aria-pressed={effectiveMode === "demo"}
                onClick={() => setMode("demo")}
                className={`harness-mode-btn ${effectiveMode === "demo" ? "is-selected" : ""}`}
              >
                Harness Loop Demo
              </button>
            </div>
          )}

          <button
            type="button"
            onClick={() => stepBeat(-1)}
            aria-label="Previous stage"
            className="studio-btn min-h-[28px] px-2.5 py-1 text-[11px]"
          >
            Prev
          </button>
          <button
            type="button"
            onClick={() => setIsPlaying((prev) => !prev)}
            data-testid="harness-play-toggle"
            className="studio-btn-primary min-h-[28px] px-2.5 py-1 text-[11px]"
          >
            {isPlaying ? "Pause" : "Play"}
          </button>
          <button
            type="button"
            onClick={() => stepBeat(1)}
            aria-label="Next stage"
            className="studio-btn min-h-[28px] px-2.5 py-1 text-[11px]"
          >
            Next
          </button>
        </div>
      </div>

      <figure className="m-0">
        <div className="harness-stage-canvas px-3 py-3 sm:px-4">
          <svg
            viewBox="0 0 960 302"
            role="img"
            aria-labelledby={titleId}
            className="harness-stage-svg"
          >
            <title id={titleId}>
              DevHarness V2 automated RNA-seq lifecycle from E0 Intake through E1 Design Audit, E2
              Multistep Transform, E3/E4 Critic Gate, Backtrack and Fork recovery loop, E5 Sign-Off,
              and E6 Custody-Sealed Report
            </title>

            <defs>
              <marker
                id={arrowForwardId}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 1 2 L 8 5 L 1 8 z" className="harness-marker-info" />
              </marker>
              <marker
                id={arrowBacktrackId}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 1 2 L 8 5 L 1 8 z" className="harness-marker-warn" />
              </marker>
              <marker
                id={arrowRevisedId}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 1 2 L 8 5 L 1 8 z" className="harness-marker-good" />
              </marker>
              <marker
                id={arrowRetiredId}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 1 2 L 8 5 L 1 8 z" className="harness-marker-muted" />
              </marker>
            </defs>

            {/* Upper Revised Active Branch arc (E2 Transform -> E3/E4 Critic) */}
            <g className={isRevisedActive ? "harness-branch-active" : "harness-branch-idle"}>
              <path
                d="M 412 70 C 434 28, 518 28, 540 70"
                fill="none"
                strokeWidth={isRevisedActive ? 2.4 : 1.5}
                className="harness-track-revised"
                markerEnd={`url(#${arrowRevisedId})`}
              />
              {isRevisedActive && (
                <path
                  d="M 412 70 C 434 28, 518 28, 540 70"
                  fill="none"
                  strokeWidth={2.6}
                  className="harness-anim harness-flow-packet harness-packet-good"
                />
              )}
              <rect
                x={398}
                y={12}
                width={156}
                height={20}
                rx={10}
                className="harness-pill-revised"
              />
              <text x={476} y={25.5} textAnchor="middle" className="harness-pill-text-good">
                Revised active branch
              </text>
            </g>

            {/* Forward Stage Connectors */}
            {segments.map((seg) => (
              <g key={seg.key}>
                <path
                  d={seg.d}
                  fill="none"
                  strokeWidth={seg.active ? 2.4 : 1.6}
                  className={seg.active ? "harness-track-active" : "harness-track-base"}
                  markerEnd={`url(#${arrowForwardId})`}
                />
                {seg.active && (
                  <path
                    d={seg.d}
                    fill="none"
                    strokeWidth={2.6}
                    className="harness-anim harness-flow-packet harness-packet-info"
                  />
                )}
              </g>
            ))}

            {/* Lower Backtrack Return Loop (Critic Gate -> Backtrack Hub -> E1 Design / E2 Transform) */}
            <g
              className={
                isBacktrackBeat || isGateHold ? "harness-backtrack-lit" : "harness-backtrack-dim"
              }
            >
              {/* Return sweep from Critic Gate down to Backtrack & Fork hub */}
              <path
                d="M 538 136 C 534 196, 504 238, 476 238"
                fill="none"
                strokeWidth={isBacktrackBeat ? 2.5 : 1.6}
                className="harness-track-backtrack"
                markerEnd={`url(#${arrowBacktrackId})`}
              />
              {/* Return sweep from Backtrack & Fork hub back to E1 Design checkpoint */}
              <path
                d="M 312 238 C 266 238, 236 198, 236 140"
                fill="none"
                strokeWidth={isBacktrackBeat ? 2.5 : 1.6}
                className="harness-track-backtrack"
                markerEnd={`url(#${arrowBacktrackId})`}
              />
              {/* Checkpoint re-transform link up into E2 Transform */}
              <path
                d="M 394 212 L 394 142"
                fill="none"
                strokeWidth={isBacktrackBeat ? 2.2 : 1.3}
                strokeDasharray="4 4"
                className="harness-track-backtrack"
                markerEnd={`url(#${arrowBacktrackId})`}
              />

              {isBacktrackBeat && (
                <>
                  <path
                    d="M 538 136 C 534 196, 504 238, 476 238"
                    fill="none"
                    strokeWidth={2.8}
                    className="harness-anim harness-backtrack-packet"
                  />
                  <path
                    d="M 312 238 C 266 238, 236 198, 236 140"
                    fill="none"
                    strokeWidth={2.8}
                    className="harness-anim harness-backtrack-packet"
                  />
                </>
              )}

              {/* Backtrack & Fork interactive hub */}
              <g
                onClick={() => selectBeat(4)}
                className="harness-node-interactive"
              >
                {isBacktrackBeat && (
                  <rect
                    x={308}
                    y={208}
                    width={172}
                    height={60}
                    rx={14}
                    className="harness-anim harness-halo-warn"
                  />
                )}
                <rect
                  x={314}
                  y={214}
                  width={160}
                  height={48}
                  rx={10}
                  className={
                    isBacktrackBeat ? "harness-hub-warn-active" : "harness-hub-warn"
                  }
                />
                <StatusGlyph state={isBacktrackBeat ? "backtrack" : "idle"} x={332} y={230} />
                <text x={396} y={234} textAnchor="middle" className="harness-node-title">
                  Backtrack &amp; Fork
                </text>
                <text x={396} y={250} textAnchor="middle" className="harness-node-sub">
                  branch_manage · invalidate
                </text>
              </g>
            </g>

            {/* Retired / E_ABSTAIN Dead-End Custody Stub */}
            <g className={isRetiredShown ? "harness-retired-visible" : "harness-retired-muted"}>
              <path
                d="M 576 136 C 594 196, 620 238, 660 238"
                fill="none"
                strokeWidth={1.6}
                strokeDasharray="5 4"
                className="harness-track-retired"
                markerEnd={`url(#${arrowRetiredId})`}
              />
              <rect
                x={664}
                y={214}
                width={266}
                height={48}
                rx={10}
                className="harness-hub-retired"
              />
              <StatusGlyph state="retired" x={682} y={230} />
              <text x={802} y={234} textAnchor="middle" className="harness-node-title">
                Retired / E_ABSTAIN Branch
              </text>
              <text x={802} y={250} textAnchor="middle" className="harness-node-sub">
                Dead end kept auditable in custody
              </text>
            </g>

            {/* Main Stage Nodes (E0 .. E6) */}
            {nodes.map((node) => {
              const st = nodeState(node.idx);
              const left = node.x - node.w / 2;
              const top = 104 - node.h / 2;
              const isNodeActive = st === "active" || st === "warn";
              return (
                <g
                  key={node.code}
                  onClick={() => selectBeat(node.beatTarget)}
                  className="harness-node-interactive"
                >
                  {isNodeActive && (
                    <rect
                      x={left - 5}
                      y={top - 5}
                      width={node.w + 10}
                      height={node.h + 10}
                      rx={14}
                      className={`harness-anim ${
                        st === "warn" ? "harness-halo-warn" : "harness-halo-info"
                      }`}
                    />
                  )}
                  <rect
                    x={left}
                    y={top}
                    width={node.w}
                    height={node.h}
                    rx={10}
                    className={`harness-node-box harness-node-${st}`}
                  />
                  <text x={left + 12} y={top + 19} className="harness-node-code">
                    {node.code}
                  </text>
                  <StatusGlyph state={st} x={left + node.w - 16} y={top + 16} />
                  <text x={node.x} y={top + 38} textAnchor="middle" className="harness-node-title">
                    {node.name}
                  </text>
                  <text x={node.x} y={top + 53} textAnchor="middle" className="harness-node-sub">
                    {node.sub}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        <figcaption className="space-y-2.5 border-t border-[var(--border)] bg-[var(--surface)] px-4 py-3">
          {/* Interactive Beat Stepper */}
          <ol className="flex flex-wrap items-center gap-1.5" aria-label="Harness lifecycle stages">
            {beats.map((beat, idx) => {
              const current = idx === beatIndex;
              return (
                <li key={beat.id}>
                  <button
                    type="button"
                    aria-current={current ? "step" : undefined}
                    onClick={() => selectBeat(idx)}
                    className={`harness-step-pill ${
                      current
                        ? beat.tone === "warn"
                          ? "is-current-warn"
                          : beat.tone === "good"
                            ? "is-current-good"
                            : "is-current-info"
                        : ""
                    }`}
                  >
                    <span className="font-mono text-[10px] font-semibold">{beat.shortCode}</span>
                    <span>{beat.label}</span>
                  </button>
                </li>
              );
            })}
          </ol>

          {/* Live Stage Narration */}
          <div
            data-testid="harness-lifecycle-narration"
            className="studio-raised flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
          >
            <div className="min-w-0 flex-1 space-y-0.5">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`studio-badge ${
                    activeBeat.tone === "good"
                      ? "studio-badge-good"
                      : activeBeat.tone === "warn"
                        ? "studio-badge-warn"
                        : "studio-badge-info"
                  }`}
                >
                  {activeBeat.stageBadge}
                </span>
                <strong className="text-[var(--ink)]">{activeBeat.title}</strong>
              </div>
              <p className="text-[var(--body)]">{activeBeat.description}</p>
            </div>
            <span className="studio-badge shrink-0 font-mono">{activeBeat.toolCue}</span>
          </div>
        </figcaption>
      </figure>
    </section>
  );
}
