export type StudioView = "overview" | "findings" | "workflows" | "figures" | "code" | "evidence";
export type AppearancePreference = "system" | "dark" | "light";

export interface HealthStatus {
  ok: boolean;
  status: string;
  authenticated: boolean;
  workspace_mode: "public_only" | "private_offline";
  read_only?: boolean;
  clinical_release_allowed: false;
}

export interface WorkspaceStatus {
  ok: boolean;
  workspace_id: string;
  workspace_mode: "public_only" | "private_offline";
  read_only?: boolean;
  ledger_verified: boolean;
  ledger_events: number;
  ledger_head_sha256: string;
  dag_verified: boolean;
  dag_nodes: number;
  clinical_release_allowed: false;
}

export interface SessionSummary {
  session_id: string;
  title: string;
  workspace_mode: string;
  revision: number;
  created_at?: string;
  updated_at?: string;
}

export interface AimRecord {
  aim_id: string;
  kind: string;
  question: string;
  estimand: string;
  claim_type: string;
  epistemic_state: string;
  claim_tier: string;
  disposition: string;
  blocking_gates?: string[];
  branch_id?: string | null;
}

export interface ArtifactRecord {
  artifact_id: string;
  relative_path: string;
  sha256: string;
  format: string;
  measurement_class: string;
  count_1_verified: number;
  source_lane: string;
  metadata_json?: string;
}

export interface PlanRecord {
  plan_id: string;
  aim_id: string | null;
  kernel_id: string;
  purpose: string;
  calibration_status: string;
  plan_sha256: string;
  created_at: string;
}

export interface RunRecord {
  run_id: string;
  plan_id: string;
  status: string;
  evidence_tier: string;
  receipt_sha256: string | null;
  created_at: string;
  updated_at: string;
}

export interface ReviewRecord {
  review_id: string;
  aim_id: string;
  run_id: string;
  verdict: string;
  claim_tier: string;
  stale: number;
  report_sha256: string;
  created_at: string;
}

export interface SessionDetail {
  ok: boolean;
  session: SessionSummary;
  aims: AimRecord[];
  artifacts: ArtifactRecord[];
  plans?: PlanRecord[];
  runs?: RunRecord[];
  reviews?: ReviewRecord[];
  clinical_release_allowed: false;
}

export interface ReportDatasetRow {
  artifact_id: string;
  name: string;
  format: string;
  n_obs: number | null;
  n_vars: number | null;
  representation: string;
  selected_layer?: string | null;
  measurement_class: string;
  count_1_verified: boolean;
  size_bytes: number | null;
  sha256: string;
}

export interface ReportArtifactRow {
  artifact_id: string;
  name: string;
  relative_path: string;
  format: string;
  measurement_class: string;
  count_1_verified: boolean;
  source_lane: string;
  size_bytes: number | null;
  sha256: string;
  created_at: string;
  role?: "input" | "table" | "figure" | "code" | "metadata";
  run_id?: string | null;
}

export interface ReportOutputArtifactBrief {
  artifact_id: string;
  name: string;
  format: string;
  size_bytes: number | null;
  sha256: string;
}

export interface ReportMethodItem {
  plan_id: string;
  aim_id: string | null;
  kernel_id: string;
  purpose: string;
  execution_lane: string;
  calibration_status: string;
  plan_sha256: string;
  code_sha256: string | null;
  parameters: Record<string, unknown>;
  created_at: string;
  step_index?: number;
  step_name?: string | null;
  branch_id?: string | null;
  language?: string | null;
  input_artifact_ids?: string[];
  output_artifacts?: ReportOutputArtifactBrief[];
  inline_code_preview?: string | null;
  inline_code_truncated?: boolean;
  run_id?: string | null;
  run_status?: string | null;
  run_error?: string | null;
  is_failed_attempt?: boolean;
  replay_hint?: string | null;
}

export interface ReportRunItem {
  run_id: string;
  plan_id: string;
  status: string;
  backend: string;
  evidence_tier: string;
  receipt_sha256: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
  step_index?: number;
  step_name?: string | null;
  branch_id?: string | null;
  kernel_id?: string | null;
  aim_id?: string | null;
  output_artifact_ids?: string[];
  is_failed_attempt?: boolean;
}

export interface ReportTablePreview {
  artifact_id: string;
  name: string;
  title?: string | null;
  role?: string | null;
  total_rows: number;
  total_columns: number;
  truncated_columns?: number;
  truncated_rows?: number;
  csv_url?: string | null;
  columns: string[];
  rows: Array<Record<string, unknown>>;
}

export interface ReportFigureCard {
  artifact_id: string;
  plot_id: string;
  title: string;
  caption?: string | null;
  chart_type: string;
  format: string;
  universe: number | null;
  unit: number | null;
  unit_label?: string | null;
  evidence_level: string | null;
  epistemic_status: string | null;
  figure_sha256: string;
  provenance_sha256: string | null;
  url: string;
  plotly_url?: string | null;
  plotly_spec_url?: string | null;
  has_interactive_plotly?: boolean;
  source_artifact_id?: string | null;
  source_table_name?: string | null;
  csv_url?: string | null;
  source_table_preview?: ReportTablePreview | null;
}

export interface ReportTableSummary {
  artifact_id: string;
  name: string;
  format: string;
  n_rows: number | null;
  n_columns?: number | null;
  columns: string[] | null;
  is_de_table?: boolean;
  role?: string | null;
  run_id?: string | null;
  csv_url?: string | null;
  size_bytes: number | null;
  sha256: string;
}

export interface ReportReviewItem {
  review_id: string;
  aim_id: string;
  run_id: string | null;
  verdict: string;
  claim_tier: string;
  stale: boolean;
  holds: string[];
  report_sha256: string;
  created_at: string;
}

export interface ReportCitation {
  title: string;
  authors: string;
  year: string;
  journal: string;
  identifier: string;
  url: string;
  provider: string;
}

export interface ReportApprovalRecord {
  approval_id: string;
  plan_id: string;
  signer_id: string;
  signer_role: string;
  key_id: string;
  created_at: string;
}

export interface ReportExecutiveSummary {
  lead: string | null;
  scope_note: string | null;
  specification_note: string | null;
  seal_summary: string | null;
}

export interface ReportKeyFinding {
  id: string;
  label: string;
  headline_value: string;
  detail: string;
  category: "primary" | "sensitivity" | "composition" | "qc" | "scope" | string;
  evidence_level: string;
  source_artifact_id: string | null;
}

export interface ReportVerificationCheck {
  check: string;
  outcome: string;
  detail: string;
  source_artifact_id: string | null;
}

export interface ReportBranchItem {
  branch_id: string;
  parent_branch_id: string | null;
  title: string;
  status: "active" | "retired" | string;
  created_at: string;
  is_main: boolean;
  aim_ids: string[];
  run_ids: string[];
}

export interface WorkflowGraphStep {
  step_index: number;
  run_id: string;
  plan_id: string;
  step_name: string | null;
  branch_id: string | null;
  parent_run_id: string | null;
  aim_id: string | null;
  kernel_id: string;
  execution_lane: string;
  purpose: string;
  status: string;
  evidence_tier: string;
  is_failed_attempt: boolean;
  input_artifact_ids: string[];
  output_artifact_ids: string[];
  code_sha256: string | null;
  receipt_sha256: string | null;
  error: string | null;
  created_at: string;
}

export interface WorkflowLineageEdge {
  parent_artifact_id: string;
  child_artifact_id: string;
  relation: string;
  count_1_verified: boolean;
}

export interface WorkflowDependencyEdge {
  source_kind: string;
  source_id: string;
  target_kind: string;
  target_id: string;
  edge_use: string;
}

export interface WorkflowTransitionItem {
  seq: number;
  aim_id: string;
  from_state: string | null;
  to_state: string;
  claim_tier: string;
  disposition: string;
  reason: string | null;
  run_id: string | null;
  review_id: string | null;
  created_at: string;
}

export interface WorkflowBacktrackItem {
  branch_id: string;
  parent_branch_id: string | null;
  title: string;
  reason: string | null;
  created_at: string;
}

export interface ReportWorkflowGraph {
  steps: WorkflowGraphStep[];
  lineage_edges: WorkflowLineageEdge[];
  dependency_edges: WorkflowDependencyEdge[];
  transitions: WorkflowTransitionItem[];
  backtracks: WorkflowBacktrackItem[];
}

export interface EvidenceLadderEntry {
  tier: string;
  label: string;
  description: string;
  current: boolean;
  representable: boolean;
}

export interface SessionReportPayload {
  ok: boolean;
  read_only: boolean;
  workspace_mode: "public_only" | "private_offline";
  workspace_id: string;
  session: SessionSummary;
  headline: string;
  subtitle_datasets: string[];
  executive_summary?: ReportExecutiveSummary | null;
  key_findings?: ReportKeyFinding[];
  verification_checks?: ReportVerificationCheck[];
  branches?: ReportBranchItem[];
  workflow_graph?: ReportWorkflowGraph | null;
  kpis: {
    outcome: string;
    evidence_tier: string;
    evidence_label: string;
    evidence_tier_label?: string;
    evidence_provisional: boolean;
    datasets: number;
    completed_analyses: number;
    failed_runs?: number;
    branches?: number;
    backtracks?: number;
    figures: number;
    verified_citations: number;
  };
  data_and_design: {
    datasets: ReportDatasetRow[];
    design_and_estimand: string | null;
    design_details?: Record<string, unknown>;
    artifact_inventory: ReportArtifactRow[];
  };
  questions: AimRecord[];
  methods: ReportMethodItem[];
  findings_and_figures: {
    runs: ReportRunItem[];
    primary_runs?: ReportRunItem[];
    execution_diagnostics?: ReportRunItem[];
    figures: ReportFigureCard[];
    tables: ReportTableSummary[];
    table_previews: ReportTablePreview[];
  };
  conclusions_and_uncertainty: {
    highest_evidence_tier: string;
    evidence_label: string;
    evidence_tier_label?: string;
    evidence_provisional: boolean;
    conclusions_summary?: string | null;
    competing_explanations?: string[];
    evidence_ladder?: EvidenceLadderEntry[];
    stopping: Record<string, unknown>;
    abstained_aims: Array<{ aim_id: string; question: string; blocking_gates: string[] }>;
    reviews: ReportReviewItem[];
    unmet_gates: string[];
    clinical_release_allowed: false;
  };
  references: {
    citations: ReportCitation[];
    custody: {
      ledger_verified: boolean;
      ledger_events: number;
      ledger_head_sha256: string;
      dag_verified: boolean;
      dag_nodes: number;
      approvals: ReportApprovalRecord[];
    };
  };
  clinical_release_allowed: false;
}

export interface ResultRow {
  feature_id: string;
  effect: number | null;
  se?: number | null;
  p_value?: number | null;
  q_value: number | null;
  status?: string;
}

export interface ResultTableResponse {
  total_rows: number;
  matched_rows?: number;
  columns?: string[];
  is_de_table?: boolean;
  rows: ResultRow[];
}

export interface VolcanoColumns {
  total_rows: number;
  returned_rows: number;
  is_de_table?: boolean;
  feature_id: string[];
  effect: (number | null)[];
  q_value: (number | null)[];
  p_value?: (number | null)[];
}

export interface EmbeddingPayload {
  ok: boolean;
  artifact_id: string;
  total_rows: number;
  returned_rows: number;
  x_col: string;
  y_col: string;
  color_col: string | null;
  obsm_key?: string | null;
  available_color_cols?: string[];
  available_obsm_keys?: string[];
  clusters: string[];
  x: number[];
  y: number[];
  cluster_codes: number[];
  clinical_release_allowed: false;
}

export interface RunReceiptDetail {
  ok: boolean;
  run: {
    run_id: string;
    session_id: string;
    plan_id: string;
    plan_sha256: string;
    backend: string;
    evidence_tier: string;
    status: string;
    receipt_sha256: string | null;
    receipt: Record<string, unknown>;
    created_at: string;
    updated_at: string;
  };
  tasks: Array<Record<string, unknown>>;
  clinical_release_allowed: false;
}

export interface RunCodePayload {
  ok: boolean;
  run_id: string;
  plan_id: string;
  step_name: string | null;
  kernel_id: string;
  execution_lane: string;
  language: string;
  code_sha256: string | null;
  plan_sha256: string;
  inline_code: string | null;
  code_truncated: boolean;
  parameters: Record<string, unknown>;
  input_artifact_ids: string[];
  output_artifacts: ReportOutputArtifactBrief[];
  replay_hint: string | null;
  clinical_release_allowed: false;
}

export interface ArtifactTextPayload {
  ok: boolean;
  artifact_id: string;
  name: string;
  format: string;
  sha256: string;
  size_bytes: number;
  truncated: boolean;
  content: string;
  clinical_release_allowed: false;
}

export interface PlotlySpecPayload {
  ok: boolean;
  artifact_id: string;
  title: string;
  caption: string | null;
  chart_type: string;
  source_artifact_id: string | null;
  source_table_name: string | null;
  epistemic_header: Record<string, unknown>;
  figure: {
    data: Array<Record<string, unknown>>;
    layout: Record<string, unknown>;
    config?: Record<string, unknown>;
  };
  sidecar_table: {
    columns: string[];
    rows: Array<Record<string, unknown>>;
    total_rows: number;
    total_columns: number;
  } | null;
  csv_url: string | null;
  clinical_release_allowed: false;
}
