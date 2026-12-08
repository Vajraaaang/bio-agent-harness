import type {
  AimRecord,
  ArtifactTextPayload,
  EmbeddingPayload,
  HealthStatus,
  PlotlySpecPayload,
  ResultTableResponse,
  RunCodePayload,
  RunReceiptDetail,
  SessionDetail,
  SessionReportPayload,
  SessionSummary,
  VolcanoColumns,
  WorkspaceStatus,
} from "./types";

async function jsonFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    credentials: "same-origin",
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  const body = (await resp.json()) as T & { error?: string; ok?: boolean };
  if (!resp.ok) {
    throw new Error(body.error ?? `HTTP ${resp.status}`);
  }
  return body;
}

export async function fetchHealthStatus(): Promise<HealthStatus> {
  return jsonFetch("/api/health");
}

export async function exchangeBootstrapCode(code: string): Promise<{
  ok: boolean;
  authenticated: boolean;
  workspace_mode: string;
}> {
  return jsonFetch("/api/bootstrap", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export async function logoutSession(): Promise<void> {
  await jsonFetch("/api/logout", { method: "POST", body: "{}" });
}

export async function fetchWorkspaceStatus(): Promise<WorkspaceStatus> {
  return jsonFetch("/api/workspace");
}

export async function fetchSessions(): Promise<SessionSummary[]> {
  const data = await jsonFetch<{ sessions: SessionSummary[] }>("/api/sessions");
  return data.sessions;
}

export async function createSession(
  sessionId: string,
  title?: string,
): Promise<{ ok: boolean; session: SessionSummary }> {
  return jsonFetch("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ session_id: sessionId, title: title || sessionId }),
  });
}

export async function fetchSessionDetail(sessionId: string): Promise<SessionDetail> {
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}`);
}

export async function fetchSessionReport(sessionId: string): Promise<SessionReportPayload> {
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/report`);
}

export function getFigureUrl(
  sessionId: string,
  artifactId: string,
  download = false,
): string {
  const base = `/api/sessions/${encodeURIComponent(sessionId)}/figures/${encodeURIComponent(artifactId)}`;
  return download ? `${base}?download=1` : base;
}

export function getFigurePlotlyUrl(
  sessionId: string,
  artifactId: string,
  theme: "light" | "dark" = "light",
): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/figures/${encodeURIComponent(artifactId)}/plotly?theme=${theme}`;
}

export function getTableCsvUrl(sessionId: string, artifactId: string): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/table/${encodeURIComponent(artifactId)}?format=csv`;
}

export function getPackageDownloadUrl(sessionId: string): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/package.zip`;
}

export async function fetchPlotlySpec(
  sessionId: string,
  artifactId: string,
  theme: "light" | "dark" = "light",
): Promise<PlotlySpecPayload> {
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/figures/${encodeURIComponent(artifactId)}/plotly-spec?theme=${theme}`,
  );
}

export async function fetchRunReceipt(
  sessionId: string,
  runId: string,
): Promise<RunReceiptDetail> {
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}`,
  );
}

export async function fetchRunCode(
  sessionId: string,
  runId: string,
): Promise<RunCodePayload> {
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/code`,
  );
}

export async function fetchArtifactText(
  sessionId: string,
  artifactId: string,
): Promise<ArtifactTextPayload> {
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/artifacts/${encodeURIComponent(artifactId)}/text`,
  );
}

export async function proposeSessionAim(
  sessionId: string,
  payload: {
    aim_id: string;
    question: string;
    kind?: string;
    estimand?: string;
    claim_type?: string;
  },
): Promise<{ ok: boolean; aim: AimRecord }> {
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/aims`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function freezeSessionPlan(
  sessionId: string,
  payload: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/plans`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function submitSessionRun(
  sessionId: string,
  payload: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/runs`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function transitionSessionAim(
  sessionId: string,
  aimId: string,
  payload: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/aims/${encodeURIComponent(aimId)}/transition`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export async function submitSessionReview(
  sessionId: string,
  payload: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/reviews`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchResultTable(
  sessionId: string,
  artifactId: string,
  opts: { limit?: number; offset?: number; search?: string; orderBy?: string; desc?: boolean } = {},
): Promise<ResultTableResponse> {
  const qs = new URLSearchParams();
  qs.set("limit", String(opts.limit ?? 100));
  qs.set("offset", String(opts.offset ?? 0));
  if (opts.search) qs.set("search", opts.search);
  if (opts.orderBy) qs.set("order_by", opts.orderBy);
  if (opts.desc) qs.set("desc", "true");
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/table/${encodeURIComponent(artifactId)}?${qs.toString()}`,
  );
}

export async function fetchVolcanoColumns(
  sessionId: string,
  artifactId: string,
): Promise<VolcanoColumns> {
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/table/${encodeURIComponent(artifactId)}?format=volcano_columns`,
  );
}

export async function fetchEmbeddingPayload(
  sessionId: string,
  artifactId: string,
  limit = 100_000,
  opts?: { colorCol?: string; obsmKey?: string },
): Promise<EmbeddingPayload> {
  const qs = new URLSearchParams();
  qs.set("limit", String(limit));
  if (opts?.colorCol) qs.set("color_col", opts.colorCol);
  if (opts?.obsmKey) qs.set("obsm_key", opts.obsmKey);
  return jsonFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/embedding/${encodeURIComponent(artifactId)}?${qs.toString()}`,
  );
}

export async function uploadSessionFile(
  sessionId: string,
  file: File,
): Promise<{ artifact_id: string; measurement_class: string; count_1_verified: boolean }> {
  const resp = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/upload`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "x-filename": file.name },
    body: file,
  });
  const data = (await resp.json()) as {
    artifact_id: string;
    measurement_class: string;
    count_1_verified: boolean;
    error?: string;
  };
  if (!resp.ok) {
    throw new Error(data.error ?? `Upload failed (${resp.status})`);
  }
  return data;
}

export async function exportSessionFigure(
  sessionId: string,
  artifactId: string,
  format: "svg" | "pdf" | "png",
  opts?: { aimId?: string; runId?: string },
): Promise<{ plot_id: string; output_path: string; figure_sha256: string }> {
  const body: Record<string, unknown> = {
    artifact_id: artifactId,
    format,
    chart_type: "volcano",
    title: "Studio Differential Expression Volcano",
  };
  if (opts?.aimId) body.aim_id = opts.aimId;
  if (opts?.runId) body.run_id = opts.runId;
  return jsonFetch(`/api/sessions/${encodeURIComponent(sessionId)}/export`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}
