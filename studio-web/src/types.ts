export interface HealthStatus {
  ok: boolean;
  status: string;
  authenticated: boolean;
  workspace_mode: "public_only" | "private_offline";
  clinical_release_allowed: false;
}

export interface WorkspaceStatus {
  ok: boolean;
  workspace_id: string;
  workspace_mode: "public_only" | "private_offline";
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
    branch_id: string;
    plan_id: string;
    execution_lane: string;
    calibration_status: string;
    evidence_tier: string;
    status: string;
    exit_code: number | null;
    receipt_sha256: string | null;
    receipt: Record<string, unknown>;
    started_at: string;
    finished_at: string | null;
  };
  tasks: Array<{
    task_id: string;
    kind: string;
    status: string;
    exit_code: number | null;
    artifact_id: string | null;
    diagnostic: string;
    started_at: string;
    finished_at: string | null;
  }>;
  clinical_release_allowed: false;
}
