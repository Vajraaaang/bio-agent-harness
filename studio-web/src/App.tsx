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
  getFigurePlotlyUrl,
  getPackageDownloadUrl,
  getTableCsvUrl,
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
import { basename, formatBytes, historicalReportTier, naturalCompare } from "./components/format";
import HarnessLifecycleVisual from "./components/HarnessLifecycleVisual";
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
const LARGE_H5AD_DEFER_BYTES = 50 * 1024 * 1024; // 50 MB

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

function isTabFmt(fmt: string, path: string): boolean {
  return (
    ["parquet", "pq", "csv", "tsv", "arrow", "ipc"].includes(fmt.toLowerCase()) ||
    /\.(parquet|pq|csv|tsv|arrow|ipc)$/i.test(path)
  );
}

function isEmbArtifact(a: {
  artifact_id: string;
  relative_path: string;
  format: string;
  metadata_json?: string;
}): boolean {
  return (
    a.format.toLowerCase() === "h5ad" ||
    a.artifact_id.includes("umap") ||
    a.relative_path.toLowerCase().includes("umap") ||
    a.relative_path.toLowerCase().includes("embedding") ||
    (a.metadata_json ?? "").includes('"embedding"')
  );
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
  const [tableOrderBy, setTableOrderBy] = useState<string | null>(null);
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
  const [embeddingColorCol, setEmbeddingColorCol] = useState("");
  const [embeddingObsmKey, setEmbeddingObsmKey] = useState("");
  const [embeddingLoadApproved, setEmbeddingLoadApproved] = useState<Record<string, boolean>>({});
  const [showTablePlotly, setShowTablePlotly] = useState(true);
  const [selectedAimId, setSelectedAimId] = useState("");
  const [selectedRunId, setSelectedRunId] = useState("");
  const [planAimId, setPlanAimId] = useState("");
  const [planKernelId, setPlanKernelId] = useState("bulk_de");
  const [planPurpose, setPlanPurpose] = useState<"confirmatory" | "exploratory" | "benchmark">(
    "confirmatory",
  );
  const [planParamsJson, setPlanParamsJson] = useState("{}");
  const [l1Action, setL1Action] = useState<"freeze" | "run" | null>(null);
  const [planIdInput, setPlanIdInput] = useState("");
  const [workflowMessage, setWorkflowMessage] = useState<string | null>(null);
  const [transitionAimId, setTransitionAimId] = useState("");
  const [transitionTarget, setTransitionTarget] = useState("E5");
  const [transitionTier, setTransitionTier] = useState<"none" | "L1">("L1");
  const [approvalsJson, setApprovalsJson] = useState("[]");
  const [transitionReviewId, setTransitionReviewId] = useState("");
  const [transitionReason, setTransitionReason] = useState("");
  const [reviewAimId, setReviewAimId] = useState("");
  const [reviewRunId, setReviewRunId] = useState("");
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

  const canExport = Boolean(reportQuery.data && !historicalReportTier(reportQuery.data));
  const readOnly = Boolean(
    wsQuery.data?.read_only ?? reportQuery.data?.read_only ?? healthQuery.data?.read_only ?? false,
  );
  const workspaceMode =
    wsQuery.data?.workspace_mode ??
    reportQuery.data?.workspace_mode ??
    healthQuery.data?.workspace_mode ??
    "private_offline";

  const inventoryById = useMemo(() => {
    const m = new Map<string, NonNullable<typeof reportQuery.data>["data_and_design"]["artifact_inventory"][number]>();
    for (const item of reportQuery.data?.data_and_design.artifact_inventory ?? []) {
      m.set(item.artifact_id, item);
    }
    return m;
  }, [reportQuery.data]);

  const reportTablesById = useMemo(() => {
    const m = new Map<string, NonNullable<typeof reportQuery.data>["findings_and_figures"]["tables"][number]>();
    for (const t of reportQuery.data?.findings_and_figures.tables ?? []) {
      m.set(t.artifact_id, t);
    }
    return m;
  }, [reportQuery.data]);

  const { tabularArtifacts, embeddingArtifacts, resultArtifactId, embeddingArtifactId } =
    useMemo(() => {
      const arts = detailQuery.data?.artifacts ?? [];
      const tabCandidates = arts
        .filter(
          (a) =>
            !isEmbArtifact(a) &&
            a.source_lane !== "intake" &&
            a.measurement_class !== "plot_spec" &&
            isTabFmt(a.format, a.relative_path),
        )
        .map((a) => {
          const rt = reportTablesById.get(a.artifact_id);
          const inv = inventoryById.get(a.artifact_id);
          const name = rt?.name || inv?.name || basename(a.relative_path) || a.artifact_id;
          return {
            artifact_id: a.artifact_id,
            name,
            format: a.format,
            n_rows: rt?.n_rows ?? null,
            is_de_table: rt?.is_de_table,
            csv_url: rt?.csv_url ?? null,
          };
        });

      const embCandidates = arts
        .filter((a) => isEmbArtifact(a))
        .map((a) => {
          const inv = inventoryById.get(a.artifact_id);
          const name = inv?.name || basename(a.relative_path) || a.artifact_id;
          return {
            artifact_id: a.artifact_id,
            name,
            format: a.format,
            size_bytes: inv?.size_bytes ?? null,
          };
        })
        .sort((a, b) => naturalCompare(a.name, b.name));

      const preferredPreviewId =
        reportQuery.data?.findings_and_figures.table_previews?.[0]?.artifact_id;
      const pqHit = tabCandidates.find(
        (a) => a.format === "parquet" || a.name.toLowerCase().endsWith(".parquet"),
      );
      const previewHit = preferredPreviewId
        ? tabCandidates.find((a) => a.artifact_id === preferredPreviewId)
        : undefined;
      const defaultRes = previewHit ?? pqHit ?? tabCandidates[0];
      const defaultEmb = embCandidates[0];

      return {
        tabularArtifacts: tabCandidates,
        embeddingArtifacts: embCandidates,
        resultArtifactId: selectedResultArtifactId || defaultRes?.artifact_id || "",
        embeddingArtifactId: selectedEmbeddingArtifactId || defaultEmb?.artifact_id || "",
      };
    }, [
      detailQuery.data,
      reportQuery.data,
      reportTablesById,
      inventoryById,
      selectedResultArtifactId,
      selectedEmbeddingArtifactId,
    ]);

  const activeTableMeta = useMemo(
    () => tabularArtifacts.find((t) => t.artifact_id === resultArtifactId) ?? null,
    [tabularArtifacts, resultArtifactId],
  );

  const activeEmbeddingMeta = useMemo(
    () => embeddingArtifacts.find((e) => e.artifact_id === embeddingArtifactId) ?? null,
    [embeddingArtifacts, embeddingArtifactId],
  );

  const shouldDeferEmbedding = useMemo(() => {
    if (!activeEmbeddingMeta) return false;
    if (embeddingLoadApproved[activeEmbeddingMeta.artifact_id]) return false;
    return (
      activeEmbeddingMeta.format.toLowerCase() === "h5ad" &&
      typeof activeEmbeddingMeta.size_bytes === "number" &&
      activeEmbeddingMeta.size_bytes > LARGE_H5AD_DEFER_BYTES
    );
  }, [activeEmbeddingMeta, embeddingLoadApproved]);

  const effectiveOrderBy =
    tableOrderBy !== null
      ? tableOrderBy
      : activeTableMeta?.is_de_table === false
        ? ""
        : "q_value";

  const tableQuery = useQuery({
    queryKey: [
      "table",
      selectedSessionId,
      resultArtifactId,
      tableSearch,
      effectiveOrderBy,
      tableDesc,
      tableOffset,
    ],
    queryFn: () =>
      fetchResultTable(selectedSessionId, resultArtifactId, {
        limit: tableLimit,
        offset: tableOffset,
        search: tableSearch,
        orderBy: effectiveOrderBy || undefined,
        desc: tableDesc,
      }),
    enabled:
      authenticated &&
      Boolean(selectedSessionId) &&
      Boolean(resultArtifactId) &&
      activeTab === "findings",
  });

  const isDeTable = useMemo(() => {
    if (typeof tableQuery.data?.is_de_table === "boolean") return tableQuery.data.is_de_table;
    if (typeof activeTableMeta?.is_de_table === "boolean") return activeTableMeta.is_de_table;
    const first = tableQuery.data?.rows?.[0] as unknown as Record<string, unknown> | undefined;
    if (!first) return true;
    return "feature_id" in first && ("effect" in first || "q_value" in first || "p_value" in first);
  }, [tableQuery.data, activeTableMeta]);

  const hasNumericColumns = useMemo(() => {
    const rows = (tableQuery.data?.rows ?? []) as unknown as Array<Record<string, unknown>>;
    if (rows.length === 0) return false;
    return rows.slice(0, 10).some((row) =>
      Object.values(row).some((v) => typeof v === "number" && Number.isFinite(v)),
    );
  }, [tableQuery.data]);

  const volcanoQuery = useQuery({
    queryKey: ["volcano-columns", selectedSessionId, resultArtifactId],
    queryFn: () => fetchVolcanoColumns(selectedSessionId, resultArtifactId),
    enabled:
      authenticated &&
      Boolean(selectedSessionId) &&
      Boolean(resultArtifactId) &&
      activeTab === "findings" &&
      isDeTable,
  });

  const embeddingQuery = useQuery({
    queryKey: [
      "embedding",
      selectedSessionId,
      embeddingArtifactId,
      embeddingColorCol,
      embeddingObsmKey,
    ],
    queryFn: () =>
      fetchEmbeddingPayload(selectedSessionId, embeddingArtifactId, 100_000, {
        colorCol: embeddingColorCol || undefined,
        obsmKey: embeddingObsmKey || undefined,
      }),
    enabled:
      authenticated &&
      Boolean(selectedSessionId) &&
      Boolean(embeddingArtifactId) &&
      activeTab === "findings" &&
      !shouldDeferEmbedding,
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
    setEmbeddingColorCol("");
    setEmbeddingObsmKey("");
    setEmbeddingLoadApproved({});
    setSelectedAimId("");
    setSelectedRunId("");
    setSelectedFeature(null);
    setTableSearch("");
    setTableOrderBy(null);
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
    setTransitionTier("L1");
    setL1Action(null);
    setTransitionReviewId("");
    setTransitionReason("");
    setApprovalsJson("[]");
    setReviewAimId("");
    setReviewRunId("");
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
    const acknowledged = planPurpose === "confirmatory" && l1Action === "freeze";
    if (planPurpose === "confirmatory" && !acknowledged) return;
    setL1Action(null);
    setWorkflowMessage(null);
    try {
      const params = JSON.parse(planParamsJson || "{}") as Record<string, unknown>;
      const res = await freezeSessionPlan(selectedSessionId, {
        aim_id: planAimId || undefined,
        kernel_id: planKernelId,
        purpose: planPurpose,
        operator_acknowledged_l1: acknowledged,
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
      if (pid) {
        setL1Action(null);
        setPlanIdInput(pid);
      }
      setWorkflowMessage(`Frozen plan ${pid}`);
      await invalidateSessionQueries();
    } catch (err) {
      setWorkflowMessage(err instanceof Error ? err.message : "Plan freeze failed");
    }
  }

  async function handleSubmitRun(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSessionId) return;
    const acknowledged =
      planPurpose === "confirmatory" && l1Action === "run" && !!planIdInput.trim();
    if (planPurpose === "confirmatory" && !acknowledged) return;
    setL1Action(null);
    setWorkflowMessage(null);
    try {
      const params = JSON.parse(planParamsJson || "{}") as Record<string, unknown>;
      const res = await submitSessionRun(selectedSessionId, {
        aim_id: planAimId || undefined,
        plan_id: planIdInput || undefined,
        kernel_id: planKernelId,
        purpose: planPurpose,
        operator_acknowledged_l1: acknowledged,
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
        requested_tier: "L1",
      });
      const revObj =
        res.review && typeof res.review === "object"
          ? (res.review as Record<string, unknown>)
          : undefined;
      const passed = revObj?.verdict === "PASS" && revObj.claim_tier === "L1";
      setTransitionReviewId(passed && typeof revObj.review_id === "string" ? revObj.review_id : "");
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
    if (!selectedSessionId || !resultArtifactId || !canExport) return;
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
    ? activeSession?.title || reportQuery.data?.headline || "DevHarness Companion Research Studio"
    : "DevHarness V2 Companion Research Studio";
  const subtitleDatasets = useMemo(
    () => [...(reportQuery.data?.subtitle_datasets ?? [])].sort(naturalCompare),
    [reportQuery.data?.subtitle_datasets],
  );

  return (
    <div className="studio-shell">
      <header className="studio-header px-5 py-3.5 sm:px-6">
        <div className="mx-auto flex max-w-6xl flex-col gap-2.5 lg:flex-row lg:items-center lg:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <h1 className="text-lg font-semibold leading-snug tracking-tight text-[var(--ink)] sm:text-xl">
              {headerTitle}
            </h1>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-[var(--muted)]">
              {authenticated && subtitleDatasets.length > 0 ? (
                <span className="font-mono text-[11px]">{subtitleDatasets.join(" · ")}</span>
              ) : (
                <span>Offline Loopback Workbench · Custody-Bound Visualization</span>
              )}
              {authenticated && (
                <>
                  <span className="studio-badge font-mono">{workspaceMode}</span>
                  {readOnly && <span className="studio-badge">Read-Only</span>}
                </>
              )}
              {authenticated && (
                <span data-testid="v2-limit">
                  V2 retired prospective calibration because its examples cannot validate new analyses.
                  L1 records execution and custody. L2 and L3 are historical only.
                </span>
              )}
              <span data-testid="clinical-banner" className="studio-clinical-banner">
                clinical_release_allowed=false
              </span>
            </div>
          </div>

          <div className="no-print flex shrink-0 flex-wrap items-center gap-2">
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
                {selectedSessionId && canExport && (
                  <a
                    href={getPackageDownloadUrl(selectedSessionId)}
                    download
                    className="studio-btn-primary"
                  >
                    Export Package (.zip)
                  </a>
                )}
              </>
            )}

            <label htmlFor="appearance-select" className="sr-only">
              Appearance
            </label>
            <select
              id="appearance-select"
              aria-label="Appearance"
              value={appearance}
              onChange={(e) => handleAppearanceChange(e.target.value as AppearancePreference)}
              className="studio-input py-1 text-xs"
            >
              <option value="system">Match Codex</option>
              <option value="dark">Dark</option>
              <option value="light">Light</option>
            </select>

            {authenticated && (
              <>
                <span
                  data-testid="sse-status"
                  title={`Live event stream: ${sseStatus}`}
                  className={`studio-badge font-mono ${
                    sseStatus === "connected" ? "studio-badge-good" : ""
                  }`}
                >
                  SSE: {sseStatus}
                </span>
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
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-5 py-4 sm:px-6">
        {!authenticated ? (
          <div className="mx-auto mt-6 grid max-w-6xl grid-cols-1 items-start gap-5 lg:grid-cols-[22rem_1fr]">
            <section
              aria-label="Session Bootstrap"
              className="studio-card p-6"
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
            <HarnessLifecycleVisual defaultMode="demo" compact headingLevel="h2" />
          </div>
        ) : (
          <div className="space-y-4">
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
              onValueChange={(val) => {
                setActiveTab(val as StudioView);
                if (typeof window !== "undefined" && window.scrollY > 120) {
                  window.scrollTo({ top: 0 });
                }
              }}
            >
              <div className="no-print studio-tabs-bar">
                <Tabs.List aria-label="Studio investigation panels" className="studio-tabs">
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
              </div>

              <Tabs.Content value="overview">
                {reportQuery.data ? (
                  <ReportOverview
                    report={reportQuery.data}
                    sessionId={selectedSessionId}
                    resolvedTheme={resolvedTheme}
                    onNavigateTab={setActiveTab}
                    onOpenTableInFindings={(aid) => {
                      setSelectedResultArtifactId(aid);
                      setTableOrderBy(null);
                      setTableSearch("");
                      setTableOffset(0);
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
                <div className="studio-card flex flex-wrap items-center justify-between gap-2 p-3 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <label htmlFor="result-artifact-select" className="font-medium text-[var(--muted)]">
                      Result table:
                    </label>
                    <select
                      id="result-artifact-select"
                      value={resultArtifactId}
                      onChange={(e) => {
                        setSelectedResultArtifactId(e.target.value);
                        setSelectedRunId("");
                        setSelectedFeature(null);
                        setTableSearch("");
                        setTableOrderBy(null);
                        setTableDesc(false);
                        setTableOffset(0);
                      }}
                      className="studio-input"
                    >
                      {tabularArtifacts.length === 0 ? (
                        <option value="">No derived tables</option>
                      ) : (
                        tabularArtifacts.map((a) => (
                          <option key={a.artifact_id} value={a.artifact_id}>
                            {a.name}
                            {a.n_rows != null ? ` (${a.n_rows.toLocaleString()} rows)` : ` (${a.format})`}
                          </option>
                        ))
                      )}
                    </select>
                    {!isDeTable && resultArtifactId && hasNumericColumns && (
                      <button
                        type="button"
                        onClick={() => setShowTablePlotly((prev) => !prev)}
                        className="studio-btn py-1 text-[11px]"
                      >
                        {showTablePlotly ? "Hide Interactive Chart" : "Show Interactive Chart"}
                      </button>
                    )}
                  </div>

                  {!readOnly && canExport && (
                    <div className="flex flex-wrap items-center gap-2">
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
                    </div>
                  )}

                  {exportMessage && (
                    <span data-testid="export-status" className="text-xs text-[var(--good)]">
                      {exportMessage}
                    </span>
                  )}
                </div>

                {activeTab === "findings" && (
                  <>
                    {isDeTable ? (
                      <Suspense
                        fallback={
                          <div className="studio-card p-4 text-xs text-[var(--muted)]">
                            Loading volcano chart...
                          </div>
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
                    ) : (
                      showTablePlotly &&
                      hasNumericColumns &&
                      resultArtifactId && (
                        <div className="studio-card space-y-2 p-4">
                          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                            <span className="font-semibold text-[var(--ink)]">
                              Interactive Plotly view · {activeTableMeta?.name || resultArtifactId}
                            </span>
                            <span className="studio-badge studio-badge-info">
                              Hover points for values
                            </span>
                          </div>
                          <iframe
                            key={`findings-plotly-${resultArtifactId}-${resolvedTheme}`}
                            src={getFigurePlotlyUrl(selectedSessionId, resultArtifactId, resolvedTheme)}
                            title={`Interactive chart for ${activeTableMeta?.name || resultArtifactId}`}
                            sandbox="allow-scripts allow-same-origin"
                            referrerPolicy="no-referrer"
                            loading="lazy"
                            className="studio-plotly-frame"
                          />
                        </div>
                      )
                    )}

                    <ResultsTable
                      rows={tableQuery.data?.rows ?? []}
                      columns={tableQuery.data?.columns}
                      totalRows={tableQuery.data?.total_rows ?? 0}
                      matchedRows={tableQuery.data?.matched_rows ?? tableQuery.data?.total_rows ?? 0}
                      offset={tableOffset}
                      limit={tableLimit}
                      orderBy={effectiveOrderBy}
                      desc={tableDesc}
                      search={tableSearch}
                      isDeTable={isDeTable}
                      tableName={activeTableMeta?.name}
                      csvUrl={
                        activeTableMeta?.csv_url ||
                        (resultArtifactId ? getTableCsvUrl(selectedSessionId, resultArtifactId) : null)
                      }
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

                    {embeddingArtifacts.length > 0 && (
                      <div className="space-y-3 border-t border-[var(--border)] pt-4">
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <label
                            htmlFor="embedding-artifact-select"
                            className="font-medium text-[var(--muted)]"
                          >
                            Embedding Dataset:
                          </label>
                          <select
                            id="embedding-artifact-select"
                            value={embeddingArtifactId}
                            onChange={(e) => {
                              setSelectedEmbeddingArtifactId(e.target.value);
                              setEmbeddingColorCol("");
                              setEmbeddingObsmKey("");
                            }}
                            className="studio-input"
                          >
                            {embeddingArtifacts.map((a) => (
                              <option key={a.artifact_id} value={a.artifact_id}>
                                {a.name}
                                {a.size_bytes != null
                                  ? ` (${formatBytes(a.size_bytes)})`
                                  : ` (${a.format})`}
                              </option>
                            ))}
                          </select>
                        </div>
                        <Suspense
                          fallback={
                            <div className="studio-card p-4 text-xs text-[var(--muted)]">
                              Loading WebGL2 view...
                            </div>
                          }
                        >
                          <EmbeddingDeckGL
                            payload={shouldDeferEmbedding ? null : (embeddingQuery.data ?? null)}
                            loading={!shouldDeferEmbedding && embeddingQuery.isLoading}
                            resolvedTheme={resolvedTheme}
                            colorCol={embeddingColorCol}
                            onColorColChange={setEmbeddingColorCol}
                            obsmKey={embeddingObsmKey}
                            onObsmKeyChange={setEmbeddingObsmKey}
                            deferredLabel={
                              shouldDeferEmbedding && activeEmbeddingMeta
                                ? `${activeEmbeddingMeta.name} · ${formatBytes(activeEmbeddingMeta.size_bytes)}`
                                : null
                            }
                            onRequestLoad={() => {
                              if (activeEmbeddingMeta) {
                                setEmbeddingLoadApproved((prev) => ({
                                  ...prev,
                                  [activeEmbeddingMeta.artifact_id]: true,
                                }));
                              }
                            }}
                            error={
                              embeddingQuery.error instanceof Error
                                ? embeddingQuery.error.message
                                : null
                            }
                          />
                        </Suspense>
                      </div>
                    )}
                  </>
                )}
              </Tabs.Content>

              <Tabs.Content value="workflows">
                <WorkflowsPanel
                  detail={detailQuery.data ?? null}
                  inventory={reportQuery.data?.data_and_design.artifact_inventory ?? []}
                  workflowGraph={reportQuery.data?.workflow_graph}
                  branches={reportQuery.data?.branches ?? []}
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
                  l1Action={l1Action}
                  setL1Action={setL1Action}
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
                  reviewClaimType={reviewClaimType}
                  setReviewClaimType={setReviewClaimType}
                  onSubmitReview={handleSubmitReview}
                  workflowMessage={workflowMessage}
                  onInspectReceipt={handleInspectReceipt}
                  inspectedReceipt={inspectedReceipt}
                  onCloseReceipt={() => setInspectedReceipt(null)}
                />
              </Tabs.Content>

              <Tabs.Content value="figures">
                <FiguresGallery
                  sessionId={selectedSessionId}
                  figures={reportQuery.data?.findings_and_figures.figures ?? []}
                  readOnly={readOnly || !canExport}
                  resolvedTheme={resolvedTheme}
                  resultArtifactId={resultArtifactId}
                  onExport={handleExport}
                  exportMessage={exportMessage}
                  onOpenTableInFindings={(aid) => {
                    setSelectedResultArtifactId(aid);
                    setTableOrderBy(null);
                    setTableSearch("");
                    setTableOffset(0);
                    setActiveTab("findings");
                  }}
                />
              </Tabs.Content>

              <Tabs.Content value="code">
                <CodePanel
                  sessionId={selectedSessionId}
                  methods={reportQuery.data?.methods ?? []}
                  inventory={reportQuery.data?.data_and_design.artifact_inventory ?? []}
                />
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
