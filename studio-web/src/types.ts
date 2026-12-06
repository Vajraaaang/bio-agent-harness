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
}

export interface SessionDetail {
  ok: boolean;
  session: SessionSummary;
  aims: AimRecord[];
  artifacts: ArtifactRecord[];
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

export interface EmbeddingPoint {
  x: number;
  y: number;
  cluster: number;
  label: string;
}
