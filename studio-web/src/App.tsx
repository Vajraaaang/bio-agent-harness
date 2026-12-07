import * as Tabs from "@radix-ui/react-tabs";
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import {
  createSession,
  exchangeBootstrapCode,
  exportSessionFigure,
  fetchEmbeddingPayload,
  fetchHealthStatus,
  fetchResultTable,
  fetchRunReceipt,
  fetchSessionDetail,
  fetchSessionReport,
  fetchSessions,
  fetchVolcanoColumns,
  fetchWorkspaceStatus,
  freezeSessionPlan,
  getPackageDownloadUrl,
  logoutSession,
  proposeSessionAim,
  submitSessionReview,
  submitSessionRun,
  transitionSessionAim,
  uploadSessionFile,
} from "./api";
import CodePanel from "./components/CodePanel";
import EvidencePanel from "./components/EvidencePanel";
import FiguresGallery from "./components/FiguresGallery";
import ReportOverview from "./components/ReportOverview";
import ResultsTable from "./components/ResultsTable";
import WorkflowsPanel from "./components/WorkflowsPanel";
import type { AppearancePreference, RunReceiptDetail, StudioView } from "./types";

const VolcanoECharts = lazy(() => import("./components/VolcanoECharts"));
const EmbeddingDeckGL = lazy(() => import("./components/EmbeddingDeckGL"));

const VALID_VIEWS: ReadonlySet<StudioView> = new Set([
  "overview",
  "findings",
  "workflows",
  "figures",
  "code",
  "evidence",
]);
const THEME_STORAGE_KEY = "dh-studio-theme";

function readInitialParams(): { initialSessionId: string; initialView: StudioView } {
  if (typeof window === "undefined") {
    return { initialSessionId: "", initialView: "overview" };
  }
  const params = new URLSearchParams(window.location.search);
  const sid = params.get("session_id") ?? "";
  const rawView = (params.get("view") ?? "overview").toLowerCase() as StudioView;
  return {
    initialSessionId: sid,
    initialView: VALID_VIEWS.has(rawView) ? rawView : "overview",
  };
}

function readStoredAppearance(): AppearancePreference {
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY);
    if (raw === "dark" || raw === "light") return raw;
  } catch {
    // Ignore storage restriction
  }
  return "system";
}

function getSystemDarkPreference(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return true;
  }
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function applyAppearanceToDom(pref: AppearancePreference): void {
  if (typeof document === "undefined") return;
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (pref === "system") {
    delete document.documentElement.dataset.theme;
    if (meta) meta.setAttribute("content", "light dark");
  } else {
    document.documentElement.dataset.theme = pref;
    if (meta) meta.setAttribute("content", pref);
  }
}

function StudioShell() {
  const qc = useQueryClient();
  const initial = useMemo(() => readInitialParams(), []);
  const [authenticated, setAuthenticated] = useState(false);
  const [bootstrapInput, setBootstrapInput] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string>(initial.initialSessionId);
  const [activeTab, setActiveTab] = useState<StudioView>(initial.initialView);
  const [sessionsDrawerOpen, setSessionsDrawerOpen] = useState(false);
  const [appearance, setAppearance] = useState<AppearancePreference>(() => readStoredAppearance());
  const [systemDark, setSystemDark] = useState<boolean>(() => getSystemDarkPreference());

  const [selectedFeature, setSelectedFeature] = useState<string | null>(null);
  const [tableSearch, setTableSearch] = useState("");
  const [tableOrderBy, setTableOrderBy] = useState("q_value");
  const [tableDesc, setTableDesc] = useState(false);
  const [tableOffset, setTableOffset] = useState(0);
  const tableLimit = 100;
  const [sseStatus, setSseStatus] = useState<"disconnected" | "connected">("disconnected");
  const [exportMessage, setExportMessage] = useState<string | null>(null);
  const [uploadMessage, setUploadMessage] = useState<string | null>(null);
  const [newAimId, setNewAimId] = useState("");
  const [newAimQuestion, setNewAimQuestion] = useState("");
  const [newAimClaimType, setNewAimClaimType] = useState("differential_expression");
  const [aimMessage, setAimMessage] = useState<string | null>(null);
  const [newSessionId, setNewSessionId] = useState("");
  const [newSessionTitle, setNewSessionTitle] = useState("");
  const [sessionMessage, setSessionMessage] = useState<string | null>(null);
  const [selectedResultArtifactId, setSelectedResultArtifactId] = useState("");
  const [selectedEmbeddingArtifactId, setSelectedEmbeddingArtifactId] = useState("");
  const [selectedAimId, setSelectedAimId] = useState("");
  const [selectedRunId, setSelectedRunId] = useState("");
  const [planAimId, setPlanAimId] = useState("");
  const [planKernelId, setPlanKernelId] = useState("bulk_de");
  const [planPurpose, setPlanPurpose] = useState<"confirmatory" | "exploratory" | "benchmark">(
    "confirmatory",
  );
  const [planParamsJson, setPlanParamsJson] = useState("{}");
  const [planIdInput, setPlanIdInput] = useState("");
  const [workflowMessage, setWorkflowMessage] = useState<string | null>(null);
  const [transitionAimId, setTransitionAimId] = useState("");
  const [transitionTarget, setTransitionTarget] = useState("E5");
  const [transitionTier, setTransitionTier] = useState<"none" | "L1" | "L2" | "L3">("L2");
  const [approvalsJson, setApprovalsJson] = useState("[]");
  const [transitionReviewId, setTransitionReviewId] = useState("");
  const [transitionReason, setTransitionReason] = useState("");
  const [reviewAimId, setReviewAimId] = useState("");
  const [reviewRunId, setReviewRunId] = useState("");
  const [reviewTier, setReviewTier] = useState<"L1" | "L2" | "L3">("L2");
  const [reviewClaimType, setReviewClaimType] = useState("differential_expression");
  const [inspectedReceipt, setInspectedReceipt] = useState<RunReceiptDetail | null>(null);

  const resolvedTheme: "dark" | "light" =
    appearance === "system" ? (systemDark ? "dark" : "light") : appearance;

  useEffect(() => {
    applyAppearanceToDom(appearance);
  }, [appearance]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const mq =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;
    const onMqChange = (ev: MediaQueryListEvent) => setSystemDark(ev.matches);
    const onStorage = (ev: StorageEvent) => {
      if (ev.key === THEME_STORAGE_KEY) {
        setAppearance(readStoredAppearance());
      }
    };
    mq?.addEventListener("change", onMqChange);
    window.addEventListener("storage", onStorage);
    return () => {
      mq?.removeEventListener("change", onMqChange);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  function handleAppearanceChange(next: AppearancePreference) {
    setAppearance(next);
    try {
      if (next === "system") {
        localStorage.removeItem(THEME_STORAGE_KEY);
      } else {
        localStorage.setItem(THEME_STORAGE_KEY, next);
      }
    } catch {
      // Ignore storage errors
    }
  }

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: fetchHealthStatus,
    retry: false,
  });

  useEffect(() => {
    if (healthQuery.data?.authenticated) {
      setAuthenticated(true);
    }
  }, [healthQuery.data?.authenticated]);

  const wsQuery = useQuery({
    queryKey: ["workspace"],
    queryFn: fetchWorkspaceStatus,
    enabled: authenticated,
    retry: false,
  });

  const sessionsQuery = useQuery({
    queryKey: ["sessions"],
    queryFn: fetchSessions,
    enabled: authenticated,
  });

  useEffect(() => {
    const list = sessionsQuery.data;
    if (!list || list.length === 0) return;
    if (!selectedSessionId || !list.some((s) => s.session_id === selectedSessionId)) {
      setSelectedSessionId(list[0].session_id);
    }
  }, [sessionsQuery.data, selectedSessionId]);

  useEffect(() => {
    if (typeof window === "undefined" || !authenticated || !selectedSessionId) return;
    const url = new URL(window.location.href);
    url.searchParams.set("session_id", selectedSessionId);
    url.searchParams.set("view", activeTab);
    window.history.replaceState(null, "", url.toString());
  }, [authenticated, selectedSessionId, activeTab]);

  const detailQuery = useQuery({
    queryKey: ["session-detail", selectedSessionId],
    queryFn: () => fetchSessionDetail(selectedSessionId),
    enabled: authenticated && Boolean(selectedSessionId),
  });

  const reportQuery = useQuery({
    queryKey: ["session-report", selectedSessionId],
    queryFn: () => fetchSessionReport(selectedSessionId),
    enabled: authenticated && Boolean(selectedSessionId),
  });

  const readOnly = Boolean(
    wsQuery.data?.read_only ?? reportQuery.data?.read_only ?? healthQuery.data?.read_only ?? false,
  );
  const workspaceMode =
    wsQuery.data?.workspace_mode ??
    reportQuery.data?.workspace_mode ??
    healthQuery.data?.workspace_mode ??
    "private_offline";

  const { resultArtifactId, embeddingArtifactId } = useMemo(() => {
    const arts = detailQuery.data?.artifacts ?? [];
    const isEmb = (a: (typeof arts)[number]) =>
      a.artifact_id.includes("umap") ||
      a.relative_path.toLowerCase().includes("umap") ||
      a.relative_path.toLowerCase().includes("embedding") ||
      (a.metadata_json ?? "").includes('"embedding"');
    const isTabFmt = (fmt: string, path: string) =>
      ["parquet", "pq", "csv", "tsv", "arrow", "ipc"].includes(fmt.toLowerCase()) ||
      /\.(parquet|pq|csv|tsv|arrow|ipc)$/i.test(path);
    const pqHit = arts.find(
      (a) => !isEmb(a) && (a.format === "parquet" || a.relative_path.endsWith(".parquet")),
    );
    const derivedTabHit = arts.find(
      (a) =>
        !isEmb(a) &&
        a.source_lane !== "intake" &&
        a.measurement_class !== "plot_spec" &&
        isTabFmt(a.format, a.relative_path),
    );
    const resHit = pqHit ?? derivedTabHit;
    const embHit = arts.find((a) => isEmb(a) || a.format === "h5ad");
    return {
      resultArtifactId: selectedResultArtifactId || resHit?.artifact_id || "",
      embeddingArtifactId: selectedEmbeddingArtifactId || embHit?.artifact_id || "",
    };
  }, [detailQuery.data, selectedResultArtifactId, selectedEmbeddingArtifactId]);

  const tableQuery = useQuery({
    queryKey: [
      "table",
      selectedSessionId,
      resultArtifactId,
      tableSearch,
      tableOrderBy,
      tableDesc,
      tableOffset,
    ],
    queryFn: () =>
      fetchResultTable(selectedSessionId, resultArtifactId, {
        limit: tableLimit,
        offset: tableOffset,
        search: tableSearch,
        orderBy: tableOrderBy,
        desc: tableDesc,
      }),
    enabled:
      authenticated &&
      Boolean(selectedSessionId) &&
      Boolean(resultArtifactId) &&
      activeTab === "findings",
  });

  const volcanoQuery = useQuery({
    queryKey: ["volcano-columns", selectedSessionId, resultArtifactId],
    queryFn: () => fetchVolcanoColumns(selectedSessionId, resultArtifactId),
    enabled:
      authenticated &&
      Boolean(selectedSessionId) &&
      Boolean(resultArtifactId) &&
      activeTab === "findings",
  });

  const embeddingQuery = useQuery({
    queryKey: ["embedding", selectedSessionId, embeddingArtifactId],
    queryFn: () => fetchEmbeddingPayload(selectedSessionId, embeddingArtifactId, 100_000),
    enabled:
      authenticated &&
      Boolean(selectedSessionId) &&
      Boolean(embeddingArtifactId) &&
      activeTab === "findings",
  });

  useEffect(() => {
    if (!authenticated || !selectedSessionId || typeof EventSource === "undefined") {
      setSseStatus("disconnected");
      return;
    }
    const es = new EventSource(`/api/sessions/${encodeURIComponent(selectedSessionId)}/events`);
    es.addEventListener("connected", () => setSseStatus("connected"));
    es.addEventListener("studio", () => {
      void qc.invalidateQueries({ queryKey: ["workspace"] });
      void qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
      void qc.invalidateQueries({ queryKey: ["session-report", selectedSessionId] });
      void qc.invalidateQueries({ queryKey: ["table", selectedSessionId] });
      void qc.invalidateQueries({ queryKey: ["volcano-columns", selectedSessionId] });
      void qc.invalidateQueries({ queryKey: ["embedding", selectedSessionId] });
    });
    es.onerror = () => setSseStatus("disconnected");
    return () => {
      es.close();
      setSseStatus("disconnected");
    };
  }, [authenticated, selectedSessionId, qc]);

  async function handleBootstrap(e: React.FormEvent) {
    e.preventDefault();
    setAuthError(null);
    try {
      await exchangeBootstrapCode(bootstrapInput.trim());
      setBootstrapInput("");
      setAuthenticated(true);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Bootstrap failed");
    }
  }

  function resetSessionState() {
    setSelectedResultArtifactId("");
    setSelectedEmbeddingArtifactId("");
    setSelectedAimId("");
    setSelectedRunId("");
    setSelectedFeature(null);
    setTableSearch("");
    setTableOrderBy("q_value");
    setTableDesc(false);
    setTableOffset(0);
    setNewAimId("");
    setNewAimQuestion("");
    setNewAimClaimType("differential_expression");
    setPlanAimId("");
    setPlanKernelId("bulk_de");
    setPlanPurpose("confirmatory");
    setPlanParamsJson("{}");
    setPlanIdInput("");
    setTransitionAimId("");
    setTransitionTarget("E5");
    setTransitionTier("L2");
    setTransitionReviewId("");
    setTransitionReason("");
    setApprovalsJson("[]");
    setReviewAimId("");
    setReviewRunId("");
    setReviewTier("L2");
    setReviewClaimType("differential_expression");
    setInspectedReceipt(null);
    setWorkflowMessage(null);
    setExportMessage(null);
    setUploadMessage(null);
    setAimMessage(null);
  }

  async function handleLogout() {
    await logoutSession();
    setAuthenticated(false);
    setSelectedSessionId("");
    setActiveTab("overview");
    setNewSessionId("");
    setNewSessionTitle("");
    setSessionsDrawerOpen(false);
    resetSessionState();
    setSessionMessage(null);
    qc.clear();
  }

  async function handleRefresh() {
    await qc.invalidateQueries({ queryKey: ["workspace"] });
    await qc.invalidateQueries({ queryKey: ["sessions"] });
    if (selectedSessionId) {
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
      await qc.invalidateQueries({ queryKey: ["session-report", selectedSessionId] });
      await qc.invalidateQueries({ queryKey: ["table", selectedSessionId] });
      await qc.invalidateQueries({ queryKey: ["volcano-columns", selectedSessionId] });
      await qc.invalidateQueries({ queryKey: ["embedding", selectedSessionId] });
    }
  }

  async function invalidateSessionQueries() {
    await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
    await qc.invalidateQueries({ queryKey: ["session-report", selectedSessionId] });
  }

  async function handleFileUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f || !selectedSessionId) return;
    setUploadMessage(null);
    try {
      const res = await uploadSessionFile(selectedSessionId, f);
      setUploadMessage(`Uploaded ${res.artifact_id} (${res.measurement_class})`);
      await invalidateSessionQueries();
    } catch (err) {
      setUploadMessage(err instanceof Error ? err.message : "Upload failed");
    }
  }

  async function handleProposeAim(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSessionId || !newAimId.trim() || !newAimQuestion.trim()) return;
    setAimMessage(null);
    try {
      await proposeSessionAim(selectedSessionId, {
        aim_id: newAimId.trim(),
        question: newAimQuestion.trim(),
        claim_type: newAimClaimType,
      });
      setAimMessage(`Proposed aim ${newAimId.trim()} in E0`);
      setNewAimId("");
      setNewAimQuestion("");
      await invalidateSessionQueries();
    } catch (err) {
      setAimMessage(err instanceof Error ? err.message : "Aim proposal failed");
    }
  }

  async function handleCreateSession(e: React.FormEvent) {
    e.preventDefault();
    if (!newSessionId.trim()) return;
    setSessionMessage(null);
    try {
      const created = await createSession(newSessionId.trim(), newSessionTitle.trim() || undefined);
      setSelectedSessionId(created.session.session_id);
      resetSessionState();
      setSessionMessage(`Created session ${created.session.session_id}`);
      setNewSessionId("");
      setNewSessionTitle("");
      await qc.invalidateQueries({ queryKey: ["sessions"] });
    } catch (err) {
      setSessionMessage(err instanceof Error ? err.message : "Session creation failed");
    }
  }

  async function handleFreezePlan(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSessionId) return;
    setWorkflowMessage(null);
    try {
      const params = JSON.parse(planParamsJson || "{}") as Record<string, unknown>;
      const res = await freezeSessionPlan(selectedSessionId, {
        aim_id: planAimId || undefined,
        kernel_id: planKernelId,
        purpose: planPurpose,
        parameters: params,
      });
      const planObj =
        res.plan && typeof res.plan === "object"
          ? (res.plan as Record<string, unknown>)
          : undefined;
      const pid =
        typeof planObj?.plan_id === "string"
          ? planObj.plan_id
          : typeof res.plan_id === "string"
            ? res.plan_id
            : "";
      if (pid) setPlanIdInput(pid);
      setWorkflowMessage(`Frozen plan ${pid}`);
      await invalidateSessionQueries();
    } catch (err) {
      setWorkflowMessage(err instanceof Error ? err.message : "Plan freeze failed");
    }
  }

  async function handleSubmitRun(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSessionId) return;
    setWorkflowMessage(null);
    try {
      const params = JSON.parse(planParamsJson || "{}") as Record<string, unknown>;
      const res = await submitSessionRun(selectedSessionId, {
        aim_id: planAimId || undefined,
        plan_id: planIdInput || undefined,
        kernel_id: planKernelId,
        purpose: planPurpose,
        parameters: params,
      });
      const rid = typeof res.run_id === "string" ? res.run_id : "";
      if (rid) setReviewRunId(rid);
      setWorkflowMessage(`Run ${rid || "(queued)"} status: ${String(res.status ?? "ok")}`);
      await invalidateSessionQueries();
    } catch (err) {
      setWorkflowMessage(err instanceof Error ? err.message : "Run submission failed");
    }
  }

  async function handleTransitionAim(e: React.FormEvent) {
    e.preventDefault();
    const targetAim = transitionAimId.trim() || selectedAimId;
    if (!selectedSessionId || !targetAim) return;
    setWorkflowMessage(null);
    try {
      const parsedApprovals = JSON.parse(approvalsJson || "[]") as unknown;
      const body: Record<string, unknown> = {
        target_state: transitionTarget,
        requested_tier: transitionTier,
      };
      if (planIdInput.trim()) body.plan_id = planIdInput.trim();
      const runIdForTransition = reviewRunId.trim() || selectedRunId.trim();
      if (runIdForTransition) body.run_id = runIdForTransition;
      if (transitionReviewId.trim()) body.review_id = transitionReviewId.trim();
      if (transitionReason.trim()) body.reason = transitionReason.trim();
      if (Array.isArray(parsedApprovals) && parsedApprovals.length > 0) {
        body.approvals = parsedApprovals;
      } else if (
        parsedApprovals &&
        !Array.isArray(parsedApprovals) &&
        typeof parsedApprovals === "object"
      ) {
        body.approval = parsedApprovals;
      }
      const res = await transitionSessionAim(selectedSessionId, targetAim, body);
      if (body.approvals || body.approval) {
        setApprovalsJson("[]");
      }
      setWorkflowMessage(`Transitioned ${targetAim} -> ${JSON.stringify(res.transition ?? res)}`);
      await invalidateSessionQueries();
    } catch (err) {
      setWorkflowMessage(err instanceof Error ? err.message : "Aim transition failed");
    }
  }

  async function handleSubmitReview(e: React.FormEvent) {
    e.preventDefault();
    const aId = reviewAimId.trim() || selectedAimId;
    const rId = reviewRunId.trim() || selectedRunId;
    if (!selectedSessionId || !aId || !rId) return;
    setWorkflowMessage(null);
    try {
      const res = await submitSessionReview(selectedSessionId, {
        aim_id: aId,
        run_id: rId,
        claim_type: reviewClaimType,
        requested_tier: reviewTier,
      });
      const revObj =
        res.review && typeof res.review === "object"
          ? (res.review as Record<string, unknown>)
          : undefined;
      if (typeof revObj?.review_id === "string" && revObj.review_id) {
        setTransitionReviewId(revObj.review_id);
      }
      setWorkflowMessage(`Critic review complete: ${JSON.stringify(res.review ?? res)}`);
      await invalidateSessionQueries();
    } catch (err) {
      setWorkflowMessage(err instanceof Error ? err.message : "Critic review failed");
    }
  }

  async function handleInspectReceipt(runId: string) {
    if (!selectedSessionId) return;
    setWorkflowMessage(null);
    try {
      const detail = await fetchRunReceipt(selectedSessionId, runId);
      setInspectedReceipt(detail);
    } catch (err) {
      setWorkflowMessage(err instanceof Error ? err.message : "Failed to inspect run receipt");
    }
  }

  async function handleExport(fmt: "svg" | "pdf" | "png") {
    if (!selectedSessionId || !resultArtifactId) return;
    setExportMessage(null);
    try {
      const out = await exportSessionFigure(selectedSessionId, resultArtifactId, fmt, {
        aimId: selectedAimId || undefined,
        runId: selectedRunId || undefined,
      });
      setExportMessage(`Exported ${out.plot_id}.${fmt} (${out.figure_sha256.slice(0, 12)})`);
      await invalidateSessionQueries();
    } catch (err) {
      setExportMessage(err instanceof Error ? err.message : "Export failed");
    }
  }

  const activeSession = (sessionsQuery.data ?? []).find((s) => s.session_id === selectedSessionId);
  const headerTitle = authenticated
    ? reportQuery.data?.headline || activeSession?.title || "DevHarness Companion Research Studio"
    : "DevHarness V2 Companion Research Studio";
  const subtitleDatasets = reportQuery.data?.subtitle_datasets ?? [];

  return (
    <div className="studio-shell">
      <header className="studio-header px-6 py-4">
        <div className="mx-auto flex max-w-6xl flex-col gap-3 md:flex-row md:items-start md:justify-between">
          <div className="min-w-0 flex-1 space-y-1.5">
            <h1 className="text-xl font-semibold tracking-tight text-[var(--ink)] sm:text-2xl">
              {headerTitle}
            </h1>
            <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--muted)]">
              {authenticated && subtitleDatasets.length > 0 ? (
                <span className="font-mono">{subtitleDatasets.join(" · ")}</span>
              ) : (
                <span>
                  Offline Loopback Workbench · Single-use Bootstrap Cookie · Custody-Bound
                  Visualization
                </span>
              )}
              {authenticated && (
                <>
                  <span className="studio-badge font-mono">{workspaceMode}</span>
                  {readOnly && <span className="studio-badge">Read-Only</span>}
                </>
              )}
              <span data-testid="clinical-banner" className="studio-clinical-banner">
                clinical_release_allowed=false
              </span>
            </div>
          </div>

          <div className="no-print flex shrink-0 flex-col items-start gap-2 md:items-end">
            <div className="flex flex-wrap items-center gap-2">
              {authenticated && (
                <>
                  <button
                    type="button"
                    aria-expanded={sessionsDrawerOpen}
                    onClick={() => setSessionsDrawerOpen((prev) => !prev)}
                    className="studio-btn"
                  >
                    &larr; Sessions
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleRefresh()}
                    className="studio-btn"
                  >
                    Refresh
                  </button>
                  {selectedSessionId && (
                    <a
                      href={getPackageDownloadUrl(selectedSessionId)}
                      download
                      className="studio-btn-primary"
                    >
                      Export Package (.zip)
                    </a>
                  )}
                  <button
                    type="button"
                    onClick={() => void handleLogout()}
                    className="studio-btn"
                  >
                    Logout
                  </button>
                </>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--muted)]">
              <label htmlFor="appearance-select">Appearance</label>
              <select
                id="appearance-select"
                value={appearance}
                onChange={(e) => handleAppearanceChange(e.target.value as AppearancePreference)}
                className="studio-input py-0.5 text-xs"
              >
                <option value="system">Match Codex</option>
                <option value="dark">Dark</option>
                <option value="light">Light</option>
              </select>
              {authenticated && (
                <span data-testid="sse-status" className="studio-badge font-mono">
                  SSE: {sseStatus}
                </span>
              )}
            </div>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-6 py-5">
        {!authenticated ? (
          <section
            aria-label="Session Bootstrap"
            className="studio-card mx-auto mt-6 max-w-md p-6"
          >
            <h2 className="mb-2 text-base font-semibold text-[var(--ink)]">Unlock Local Studio</h2>
            <p className="mb-4 text-xs text-[var(--muted)]">
              Enter the single-use 30s bootstrap code printed by <code>devharness studio</code>.
            </p>
            <form onSubmit={(e) => void handleBootstrap(e)} className="space-y-3">
              <label htmlFor="bootstrap-code" className="block text-xs font-medium text-[var(--body)]">
                Bootstrap Code
              </label>
              <input
                id="bootstrap-code"
                type="password"
                value={bootstrapInput}
                onChange={(e) => setBootstrapInput(e.target.value)}
                required
                className="studio-input w-full py-2 text-sm"
              />
              {authError && (
                <p role="alert" className="text-xs text-[var(--bad)]">
                  {authError}
                </p>
              )}
              <button type="submit" className="studio-btn-primary w-full py-2 text-sm">
                Verify &amp; Open Studio
              </button>
            </form>
          </section>
        ) : (
          <div className="space-y-5">
            {sessionsDrawerOpen && (
              <section
                aria-label="Session Selector"
                className="no-print studio-card flex flex-wrap items-end gap-3 p-4 text-xs"
              >
                <div>
                  <label htmlFor="session-select" className="block text-[var(--muted)]">
                    Active Session
                  </label>
                  <select
                    id="session-select"
                    value={selectedSessionId}
                    onChange={(e) => {
                      setSelectedSessionId(e.target.value);
                      resetSessionState();
                      setSessionMessage(null);
                    }}
                    className="studio-input mt-1"
                  >
                    {(sessionsQuery.data ?? []).map((s) => (
                      <option key={s.session_id} value={s.session_id}>
                        {s.session_id} — {s.title}
                      </option>
                    ))}
                  </select>
                </div>

                {!readOnly && (
                  <form
                    onSubmit={(e) => void handleCreateSession(e)}
                    className="flex flex-wrap items-end gap-2"
                  >
                    <div>
                      <label htmlFor="new-session-id" className="block text-[var(--muted)]">
                        New Session ID
                      </label>
                      <input
                        id="new-session-id"
                        value={newSessionId}
                        onChange={(e) => setNewSessionId(e.target.value)}
                        placeholder="study_2"
                        className="studio-input mt-1"
                      />
                    </div>
                    <div>
                      <label htmlFor="new-session-title" className="block text-[var(--muted)]">
                        Title
                      </label>
                      <input
                        id="new-session-title"
                        value={newSessionTitle}
                        onChange={(e) => setNewSessionTitle(e.target.value)}
                        placeholder="Cohort Study"
                        className="studio-input mt-1"
                      />
                    </div>
                    <button type="submit" className="studio-btn-primary">
                      Create Session
                    </button>
                  </form>
                )}

                {sessionMessage && <span className="text-[var(--good)]">{sessionMessage}</span>}
              </section>
            )}

            <Tabs.Root
              value={activeTab}
              onValueChange={(val) => setActiveTab(val as StudioView)}
              className="space-y-5"
            >
              <Tabs.List aria-label="Studio investigation panels" className="no-print studio-tabs">
                <Tabs.Trigger value="overview" className="studio-tab">
                  Overview
                </Tabs.Trigger>
                <Tabs.Trigger value="findings" className="studio-tab">
                  Findings
                </Tabs.Trigger>
                <Tabs.Trigger value="workflows" className="studio-tab">
                  Workflows
                </Tabs.Trigger>
                <Tabs.Trigger value="figures" className="studio-tab">
                  Figures
                </Tabs.Trigger>
                <Tabs.Trigger value="code" className="studio-tab">
                  Code
                </Tabs.Trigger>
                <Tabs.Trigger value="evidence" className="studio-tab">
                  Evidence
                </Tabs.Trigger>
              </Tabs.List>

              <Tabs.Content value="overview">
                {reportQuery.data ? (
                  <ReportOverview
                    report={reportQuery.data}
                    sessionId={selectedSessionId}
                    onNavigateTab={setActiveTab}
                    onOpenTableInFindings={(aid) => {
                      setSelectedResultArtifactId(aid);
                      setActiveTab("findings");
                    }}
                  />
                ) : reportQuery.error instanceof Error ? (
                  <p role="alert" className="text-xs text-[var(--bad)]">
                    {reportQuery.error.message}
                  </p>
                ) : (
                  <div className="studio-card p-6 text-xs text-[var(--muted)]">
                    Loading custody-verified research summary...
                  </div>
                )}
              </Tabs.Content>

              <Tabs.Content value="findings" className="space-y-4">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <label htmlFor="result-artifact-select" className="text-[var(--muted)]">
                    Table:
                  </label>
                  <select
                    id="result-artifact-select"
                    value={resultArtifactId}
                    onChange={(e) => {
                      setSelectedResultArtifactId(e.target.value);
                      setSelectedRunId("");
                    }}
                    className="studio-input"
                  >
                    {(detailQuery.data?.artifacts ?? []).map((a) => (
                      <option key={a.artifact_id} value={a.artifact_id}>
                        {a.artifact_id} ({a.format})
                      </option>
                    ))}
                  </select>

                  {!readOnly && (
                    <>
                      <label htmlFor="export-aim-select" className="text-[var(--muted)]">
                        Aim:
                      </label>
                      <select
                        id="export-aim-select"
                        value={selectedAimId}
                        onChange={(e) => setSelectedAimId(e.target.value)}
                        className="studio-input"
                      >
                        <option value="">(auto)</option>
                        {(detailQuery.data?.aims ?? []).map((a) => (
                          <option key={a.aim_id} value={a.aim_id}>
                            {a.aim_id}
                          </option>
                        ))}
                      </select>
                      <label htmlFor="export-run-select" className="text-[var(--muted)]">
                        Run:
                      </label>
                      <select
                        id="export-run-select"
                        value={selectedRunId}
                        onChange={(e) => setSelectedRunId(e.target.value)}
                        className="studio-input"
                      >
                        <option value="">(auto)</option>
                        {(detailQuery.data?.runs ?? []).map((r) => (
                          <option key={r.run_id} value={r.run_id}>
                            {r.run_id}
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        onClick={() => void handleExport("svg")}
                        disabled={!resultArtifactId}
                        className="studio-btn"
                      >
                        Export Deterministic SVG
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleExport("pdf")}
                        disabled={!resultArtifactId}
                        className="studio-btn"
                      >
                        Export Deterministic PDF
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleExport("png")}
                        disabled={!resultArtifactId}
                        className="studio-btn"
                      >
                        Export 300 DPI PNG
                      </button>
                    </>
                  )}
                  {exportMessage && (
                    <span data-testid="export-status" className="text-xs text-[var(--good)]">
                      {exportMessage}
                    </span>
                  )}
                </div>

                {activeTab === "findings" && (
                  <>
                    <Suspense
                      fallback={
                        <div className="p-4 text-xs text-[var(--muted)]">Loading chart...</div>
                      }
                    >
                      <VolcanoECharts
                        columns={volcanoQuery.data ?? null}
                        selectedFeature={selectedFeature}
                        resolvedTheme={resolvedTheme}
                        onSelectFeature={(fid) => {
                          setSelectedFeature(fid);
                          setTableSearch(fid);
                          setTableOffset(0);
                        }}
                      />
                    </Suspense>

                    <ResultsTable
                      rows={tableQuery.data?.rows ?? []}
                      totalRows={tableQuery.data?.total_rows ?? 0}
                      matchedRows={tableQuery.data?.matched_rows ?? tableQuery.data?.total_rows ?? 0}
                      offset={tableOffset}
                      limit={tableLimit}
                      orderBy={tableOrderBy}
                      desc={tableDesc}
                      search={tableSearch}
                      onSearchChange={(next) => {
                        setTableSearch(next);
                        setTableOffset(0);
                      }}
                      onSortChange={(nextCol, nextDesc) => {
                        setTableOrderBy(nextCol);
                        setTableDesc(nextDesc);
                        setTableOffset(0);
                      }}
                      onPageChange={setTableOffset}
                      selectedFeature={selectedFeature}
                      onSelectFeature={setSelectedFeature}
                    />

                    <div className="space-y-3 border-t border-[var(--border)] pt-4">
                      <div className="flex items-center gap-2 text-xs">
                        <label htmlFor="embedding-artifact-select" className="text-[var(--muted)]">
                          Embedding Artifact:
                        </label>
                        <select
                          id="embedding-artifact-select"
                          value={embeddingArtifactId}
                          onChange={(e) => setSelectedEmbeddingArtifactId(e.target.value)}
                          className="studio-input"
                        >
                          {(detailQuery.data?.artifacts ?? []).map((a) => (
                            <option key={a.artifact_id} value={a.artifact_id}>
                              {a.artifact_id} ({a.format})
                            </option>
                          ))}
                        </select>
                      </div>
                      <Suspense
                        fallback={
                          <div className="p-4 text-xs text-[var(--muted)]">
                            Loading WebGL2 view...
                          </div>
                        }
                      >
                        <EmbeddingDeckGL
                          payload={embeddingQuery.data ?? null}
                          loading={embeddingQuery.isLoading}
                          resolvedTheme={resolvedTheme}
                          error={
                            embeddingQuery.error instanceof Error
                              ? embeddingQuery.error.message
                              : null
                          }
                        />
                      </Suspense>
                    </div>
                  </>
                )}
              </Tabs.Content>

              <Tabs.Content value="workflows">
                <WorkflowsPanel
                  detail={detailQuery.data ?? null}
                  readOnly={readOnly}
                  workspaceMode={workspaceMode}
                  uploadMessage={uploadMessage}
                  onFileUpload={handleFileUpload}
                  newAimId={newAimId}
                  setNewAimId={setNewAimId}
                  newAimQuestion={newAimQuestion}
                  setNewAimQuestion={setNewAimQuestion}
                  newAimClaimType={newAimClaimType}
                  setNewAimClaimType={setNewAimClaimType}
                  onProposeAim={handleProposeAim}
                  aimMessage={aimMessage}
                  planAimId={planAimId}
                  setPlanAimId={setPlanAimId}
                  planKernelId={planKernelId}
                  setPlanKernelId={setPlanKernelId}
                  planPurpose={planPurpose}
                  setPlanPurpose={setPlanPurpose}
                  planIdInput={planIdInput}
                  setPlanIdInput={setPlanIdInput}
                  planParamsJson={planParamsJson}
                  setPlanParamsJson={setPlanParamsJson}
                  onFreezePlan={handleFreezePlan}
                  onSubmitRun={handleSubmitRun}
                  transitionAimId={transitionAimId}
                  setTransitionAimId={setTransitionAimId}
                  transitionTarget={transitionTarget}
                  setTransitionTarget={setTransitionTarget}
                  transitionTier={transitionTier}
                  setTransitionTier={setTransitionTier}
                  transitionReviewId={transitionReviewId}
                  setTransitionReviewId={setTransitionReviewId}
                  transitionReason={transitionReason}
                  setTransitionReason={setTransitionReason}
                  approvalsJson={approvalsJson}
                  setApprovalsJson={setApprovalsJson}
                  onTransitionAim={handleTransitionAim}
                  reviewAimId={reviewAimId}
                  setReviewAimId={setReviewAimId}
                  reviewRunId={reviewRunId}
                  setReviewRunId={setReviewRunId}
                  reviewTier={reviewTier}
                  setReviewTier={setReviewTier}
                  reviewClaimType={reviewClaimType}
                  setReviewClaimType={setReviewClaimType}
                  onSubmitReview={handleSubmitReview}
                  workflowMessage={workflowMessage}
                  onInspectReceipt={handleInspectReceipt}
                  inspectedReceipt={inspectedReceipt}
                />
              </Tabs.Content>

              <Tabs.Content value="figures">
                <FiguresGallery
                  sessionId={selectedSessionId}
                  figures={reportQuery.data?.findings_and_figures.figures ?? []}
                  readOnly={readOnly}
                  resultArtifactId={resultArtifactId}
                  onExport={handleExport}
                  exportMessage={exportMessage}
                />
              </Tabs.Content>

              <Tabs.Content value="code">
                <CodePanel methods={reportQuery.data?.methods ?? []} />
              </Tabs.Content>

              <Tabs.Content value="evidence">
                {reportQuery.data ? (
                  <EvidencePanel report={reportQuery.data} />
                ) : (
                  <div className="studio-card p-6 text-xs text-[var(--muted)]">
                    Loading custody ledger proof...
                  </div>
                )}
              </Tabs.Content>
            </Tabs.Root>
          </div>
        )}
      </main>
    </div>
  );
}

export default function App() {
  const [queryClient] = useState(() => new QueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <StudioShell />
    </QueryClientProvider>
  );
}
