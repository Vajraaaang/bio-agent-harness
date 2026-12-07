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
}

export interface ReportFigureCard {
  artifact_id: string;
  plot_id: string;
  title: string;
  chart_type: string;
  format: string;
  universe: number | null;
  unit: number | null;
  evidence_level: string | null;
  epistemic_status: string | null;
  figure_sha256: string;
  provenance_sha256: string | null;
  url: string;
}

export interface ReportTableSummary {
  artifact_id: string;
  name: string;
  format: string;
  n_rows: number | null;
  columns: string[] | null;
  size_bytes: number | null;
  sha256: string;
}

export interface ReportTablePreview {
  artifact_id: string;
  name: string;
  total_rows: number;
  total_columns: number;
  columns: string[];
  rows: Array<Record<string, unknown>>;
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

export interface SessionReportPayload {
  ok: boolean;
  read_only: boolean;
  workspace_mode: "public_only" | "private_offline";
  workspace_id: string;
  session: SessionSummary;
  headline: string;
  subtitle_datasets: string[];
  kpis: {
    outcome: string;
    evidence_tier: string;
    evidence_label: string;
    evidence_provisional: boolean;
    datasets: number;
    completed_analyses: number;
    figures: number;
    verified_citations: number;
  };
  data_and_design: {
    datasets: ReportDatasetRow[];
    design_and_estimand: string | null;
    artifact_inventory: ReportArtifactRow[];
  };
  questions: AimRecord[];
  methods: ReportMethodItem[];
  findings_and_figures: {
    runs: ReportRunItem[];
    figures: ReportFigureCard[];
    tables: ReportTableSummary[];
    table_previews: ReportTablePreview[];
  };
  conclusions_and_uncertainty: {
    highest_evidence_tier: string;
    evidence_label: string;
    evidence_provisional: boolean;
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

export interface VolcanoColumns {
  total_rows: number;
  returned_rows: number;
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
