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
  fetchSessions,
  fetchVolcanoColumns,
  fetchWorkspaceStatus,
  freezeSessionPlan,
  logoutSession,
  proposeSessionAim,
  submitSessionReview,
  submitSessionRun,
  transitionSessionAim,
  uploadSessionFile,
} from "./api";
import ResultsTable from "./components/ResultsTable";
import type { RunReceiptDetail } from "./types";

const VolcanoECharts = lazy(() => import("./components/VolcanoECharts"));
const EmbeddingDeckGL = lazy(() => import("./components/EmbeddingDeckGL"));

function StudioShell() {
  const qc = useQueryClient();
  const [authenticated, setAuthenticated] = useState(false);
  const [bootstrapInput, setBootstrapInput] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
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
  const [planPurpose, setPlanPurpose] = useState<"confirmatory" | "exploratory" | "benchmark">("confirmatory");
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
    if (!selectedSessionId && sessionsQuery.data && sessionsQuery.data.length > 0) {
      setSelectedSessionId(sessionsQuery.data[0].session_id);
    }
  }, [sessionsQuery.data, selectedSessionId]);

  const detailQuery = useQuery({
    queryKey: ["session-detail", selectedSessionId],
    queryFn: () => fetchSessionDetail(selectedSessionId),
    enabled: authenticated && Boolean(selectedSessionId),
  });

  const { resultArtifactId, embeddingArtifactId } = useMemo(() => {
    const arts = detailQuery.data?.artifacts ?? [];
    const isEmb = (a: (typeof arts)[number]) =>
      a.artifact_id.includes("umap") ||
      a.relative_path.toLowerCase().includes("umap") ||
      a.relative_path.toLowerCase().includes("embedding") ||
      (a.metadata_json ?? "").includes('"embedding"');
    const resHit = arts.find(
      (a) => !isEmb(a) && (a.format === "parquet" || a.relative_path.endsWith(".parquet")),
    );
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
    enabled: authenticated && Boolean(selectedSessionId) && Boolean(resultArtifactId),
  });

  const volcanoQuery = useQuery({
    queryKey: ["volcano-columns", selectedSessionId, resultArtifactId],
    queryFn: () => fetchVolcanoColumns(selectedSessionId, resultArtifactId),
    enabled: authenticated && Boolean(selectedSessionId) && Boolean(resultArtifactId),
  });

  const embeddingQuery = useQuery({
    queryKey: ["embedding", selectedSessionId, embeddingArtifactId],
    queryFn: () => fetchEmbeddingPayload(selectedSessionId, embeddingArtifactId, 100_000),
    enabled: authenticated && Boolean(selectedSessionId) && Boolean(embeddingArtifactId),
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
    setNewSessionId("");
    setNewSessionTitle("");
    resetSessionState();
    setSessionMessage(null);
    qc.clear();
  }

  async function handleFileUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f || !selectedSessionId) return;
    setUploadMessage(null);
    try {
      const res = await uploadSessionFile(selectedSessionId, f);
      setUploadMessage(`Uploaded ${res.artifact_id} (${res.measurement_class})`);
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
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
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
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
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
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
      if (rid) {
        setReviewRunId(rid);
      }
      setWorkflowMessage(`Run ${rid || "(queued)"} status: ${String(res.status ?? "ok")}`);
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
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
      } else if (parsedApprovals && !Array.isArray(parsedApprovals) && typeof parsedApprovals === "object") {
        body.approval = parsedApprovals;
      }
      const res = await transitionSessionAim(selectedSessionId, targetAim, body);
      if (body.approvals || body.approval) {
        setApprovalsJson("[]");
      }
      setWorkflowMessage(`Transitioned ${targetAim} -> ${JSON.stringify(res.transition ?? res)}`);
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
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
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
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
      await qc.invalidateQueries({ queryKey: ["session-detail", selectedSessionId] });
    } catch (err) {
      setExportMessage(err instanceof Error ? err.message : "Export failed");
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900 px-6 py-3">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold text-white">
              DevHarness V2 Companion Research Studio
            </h1>
            <p className="text-xs text-slate-300">
              Offline Loopback Workbench · Single-use Bootstrap Cookie · Custody-Bound Visualization
            </p>
          </div>
          <div className="flex items-center gap-2 text-xs">
            <span
              data-testid="clinical-banner"
              className="rounded border border-amber-500/60 bg-amber-950/60 px-2.5 py-1 font-mono text-amber-200"
            >
              clinical_release_allowed=false
            </span>
            {authenticated && (
              <>
                <span data-testid="sse-status" className="rounded bg-slate-800 px-2 py-1 text-sky-300">
                  SSE: {sseStatus}
                </span>
                <button
                  type="button"
                  onClick={() => void handleLogout()}
                  className="rounded border border-slate-600 px-2.5 py-1 text-slate-200 hover:bg-slate-800"
                >
                  Logout
                </button>
              </>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl p-6">
        {!authenticated ? (
          <section
            aria-label="Session Bootstrap"
            className="mx-auto max-w-md rounded-lg border border-slate-800 bg-slate-900 p-6"
          >
            <h2 className="mb-2 text-base font-semibold text-white">Unlock Local Studio</h2>
            <p className="mb-4 text-xs text-slate-300">
              Enter the single-use 30s bootstrap code printed by <code>devharness studio</code>.
            </p>
            <form onSubmit={(e) => void handleBootstrap(e)} className="space-y-3">
              <label htmlFor="bootstrap-code" className="block text-xs font-medium text-slate-200">
                Bootstrap Code
              </label>
              <input
                id="bootstrap-code"
                type="password"
                value={bootstrapInput}
                onChange={(e) => setBootstrapInput(e.target.value)}
                required
                className="w-full rounded border border-slate-600 bg-slate-950 px-3 py-2 text-sm text-white"
              />
              {authError && (
                <p role="alert" className="text-xs text-rose-300">
                  {authError}
                </p>
              )}
              <button
                type="submit"
                className="w-full rounded bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500"
              >
                Verify &amp; Open Studio
              </button>
            </form>
          </section>
        ) : (
          <div className="space-y-5">
            {wsQuery.data && (
              <div className="grid grid-cols-1 gap-3 rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs sm:grid-cols-3">
                <div>
                  Mode: <strong className="text-sky-300">{wsQuery.data.workspace_mode}</strong>
                </div>
                <div>
                  Ledger Chain:{" "}
                  <strong>{wsQuery.data.ledger_verified ? "Verified" : "Unverified"}</strong> (
                  {wsQuery.data.ledger_events} events)
                </div>
                <div>
                  DAG Root: <span className="font-mono">{wsQuery.data.dag_nodes} nodes</span>
                </div>
              </div>
            )}

            <section
              aria-label="Session Selector"
              className="flex flex-wrap items-end gap-3 rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs"
            >
              <div>
                <label htmlFor="session-select" className="block text-slate-300">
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
                  className="mt-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                >
                  {(sessionsQuery.data ?? []).map((s) => (
                    <option key={s.session_id} value={s.session_id}>
                      {s.session_id} — {s.title}
                    </option>
                  ))}
                </select>
              </div>
              <form onSubmit={(e) => void handleCreateSession(e)} className="flex flex-wrap items-end gap-2">
                <div>
                  <label htmlFor="new-session-id" className="block text-slate-300">
                    New Session ID
                  </label>
                  <input
                    id="new-session-id"
                    value={newSessionId}
                    onChange={(e) => setNewSessionId(e.target.value)}
                    placeholder="study_2"
                    className="mt-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                  />
                </div>
                <div>
                  <label htmlFor="new-session-title" className="block text-slate-300">
                    Title
                  </label>
                  <input
                    id="new-session-title"
                    value={newSessionTitle}
                    onChange={(e) => setNewSessionTitle(e.target.value)}
                    placeholder="Cohort Study"
                    className="mt-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                  />
                </div>
                <button
                  type="submit"
                  className="rounded bg-sky-700 px-3 py-1.5 font-medium text-white hover:bg-sky-600"
                >
                  Create Session
                </button>
              </form>
              {sessionMessage && <span className="text-emerald-300">{sessionMessage}</span>}
            </section>

            <Tabs.Root defaultValue="epistemic" className="space-y-4">
              <Tabs.List
                aria-label="Studio investigation panels"
                className="flex gap-2 border-b border-slate-800 pb-2"
              >
                <Tabs.Trigger
                  value="epistemic"
                  className="rounded px-3 py-1.5 text-sm text-slate-300 data-[state=active]:bg-sky-700 data-[state=active]:text-white"
                >
                  Epistemic &amp; Intake
                </Tabs.Trigger>
                <Tabs.Trigger
                  value="volcano"
                  className="rounded px-3 py-1.5 text-sm text-slate-300 data-[state=active]:bg-sky-700 data-[state=active]:text-white"
                >
                  Volcano &amp; Results
                </Tabs.Trigger>
                <Tabs.Trigger
                  value="embedding"
                  className="rounded px-3 py-1.5 text-sm text-slate-300 data-[state=active]:bg-sky-700 data-[state=active]:text-white"
                >
                  WebGL2 Embedding
                </Tabs.Trigger>
              </Tabs.List>

              <Tabs.Content value="epistemic" className="space-y-4">
                <div className="rounded-lg border border-slate-800 bg-slate-900 p-4">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                    <h2 className="text-sm font-semibold text-white">Aims (E0–E6) &amp; Intake</h2>
                    <label className="text-xs text-slate-300">
                      Upload artifact:{" "}
                      <input
                        aria-label="Upload artifact"
                        type="file"
                        onChange={(e) => void handleFileUpload(e)}
                        className="ml-2 text-xs text-slate-300"
                      />
                    </label>
                  </div>
                  {uploadMessage && <p className="mb-2 text-xs text-emerald-300">{uploadMessage}</p>}
                  <ul className="space-y-2 text-xs">
                    {(detailQuery.data?.aims ?? []).map((aim) => (
                      <li
                        key={aim.aim_id}
                        className="flex items-center justify-between rounded border border-slate-800 bg-slate-950 px-3 py-2"
                      >
                        <span>
                          <strong>{aim.aim_id}</strong>: {aim.question}
                        </span>
                        <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-sky-300">
                          {aim.epistemic_state} / {aim.claim_tier}
                        </span>
                      </li>
                    ))}
                  </ul>

                  <form
                    onSubmit={(e) => void handleProposeAim(e)}
                    className="mt-4 flex flex-wrap items-end gap-2 border-t border-slate-800 pt-3 text-xs"
                  >
                    <div>
                      <label htmlFor="new-aim-id" className="block text-slate-300">
                        Aim ID
                      </label>
                      <input
                        id="new-aim-id"
                        value={newAimId}
                        onChange={(e) => setNewAimId(e.target.value)}
                        placeholder="aim_2"
                        className="mt-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                      />
                    </div>
                    <div className="min-w-56 flex-1">
                      <label htmlFor="new-aim-question" className="block text-slate-300">
                        Research Question
                      </label>
                      <input
                        id="new-aim-question"
                        value={newAimQuestion}
                        onChange={(e) => setNewAimQuestion(e.target.value)}
                        placeholder="Is expression altered across donors?"
                        className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                      />
                    </div>
                    <div>
                      <label htmlFor="new-aim-claim-type" className="block text-slate-300">
                        Claim Type
                      </label>
                      <select
                        id="new-aim-claim-type"
                        value={newAimClaimType}
                        onChange={(e) => setNewAimClaimType(e.target.value)}
                        className="mt-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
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
                    <button
                      type="submit"
                      className="rounded bg-sky-700 px-3 py-1.5 font-medium text-white hover:bg-sky-600"
                    >
                      Propose Aim
                    </button>
                  </form>
                  {aimMessage && <p className="mt-2 text-xs text-sky-300">{aimMessage}</p>}
                </div>

                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  <div className="rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs">
                    <h3 className="mb-2 font-semibold text-white">
                      Registered Artifacts ({detailQuery.data?.artifacts.length ?? 0})
                    </h3>
                    <ul className="space-y-1.5">
                      {(detailQuery.data?.artifacts ?? []).map((art) => (
                        <li
                          key={art.artifact_id}
                          className="flex items-center justify-between rounded bg-slate-950 px-2.5 py-1.5"
                        >
                          <span className="font-mono text-slate-200">{art.artifact_id}</span>
                          <span className="text-slate-400">
                            {art.measurement_class} · {art.format}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>

                  <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-900 p-4 text-xs">
                    <h3 className="font-semibold text-white">
                      Plans, Runs &amp; Critic Reviews
                    </h3>
                    <p className="text-slate-300">
                      Frozen Plans: {detailQuery.data?.plans?.length ?? 0} · Runs:{" "}
                      {detailQuery.data?.runs?.length ?? 0} · Reviews:{" "}
                      {detailQuery.data?.reviews?.length ?? 0}
                    </p>
                    <form onSubmit={(e) => void handleFreezePlan(e)} className="space-y-2 border-t border-slate-800 pt-2">
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <label htmlFor="plan-aim-id" className="block text-slate-300">Plan Aim ID</label>
                          <input
                            id="plan-aim-id"
                            value={planAimId}
                            onChange={(e) => setPlanAimId(e.target.value)}
                            placeholder="aim_1"
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                        <div>
                          <label htmlFor="plan-kernel-id" className="block text-slate-300">Kernel</label>
                          <select
                            id="plan-kernel-id"
                            value={planKernelId}
                            onChange={(e) => setPlanKernelId(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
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
                          <label htmlFor="plan-purpose" className="block text-slate-300">Purpose</label>
                          <select
                            id="plan-purpose"
                            value={planPurpose}
                            onChange={(e) =>
                              setPlanPurpose(e.target.value as "confirmatory" | "exploratory" | "benchmark")
                            }
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          >
                            <option value="confirmatory">confirmatory</option>
                            <option value="exploratory">exploratory</option>
                            <option value="benchmark">benchmark</option>
                          </select>
                        </div>
                        <div>
                          <label htmlFor="plan-id-input" className="block text-slate-300">Plan ID (for run)</label>
                          <input
                            id="plan-id-input"
                            value={planIdInput}
                            onChange={(e) => setPlanIdInput(e.target.value)}
                            placeholder="pln_..."
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                      </div>
                      <div>
                        <label htmlFor="plan-params-json" className="block text-slate-300">Parameters JSON</label>
                        <textarea
                          id="plan-params-json"
                          rows={2}
                          value={planParamsJson}
                          onChange={(e) => setPlanParamsJson(e.target.value)}
                          className="mt-1 w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-slate-100"
                        />
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <button
                          type="submit"
                          className="rounded bg-indigo-700 px-3 py-1 font-medium text-white hover:bg-indigo-600"
                        >
                          Freeze Plan
                        </button>
                        <button
                          type="button"
                          onClick={(e) => void handleSubmitRun(e)}
                          className="rounded bg-emerald-700 px-3 py-1 font-medium text-white hover:bg-emerald-600"
                        >
                          Submit Kernel Run
                        </button>
                      </div>
                    </form>

                    <form onSubmit={(e) => void handleTransitionAim(e)} className="space-y-2 border-t border-slate-800 pt-2">
                      <div className="grid grid-cols-3 gap-2">
                        <div>
                          <label htmlFor="trans-aim-id" className="block text-slate-300">Transition Aim</label>
                          <input
                            id="trans-aim-id"
                            value={transitionAimId}
                            onChange={(e) => setTransitionAimId(e.target.value)}
                            placeholder="aim_1"
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                        <div>
                          <label htmlFor="trans-state" className="block text-slate-300">Target State</label>
                          <select
                            id="trans-state"
                            value={transitionTarget}
                            onChange={(e) => setTransitionTarget(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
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
                          <label htmlFor="trans-tier" className="block text-slate-300">Tier</label>
                          <select
                            id="trans-tier"
                            value={transitionTier}
                            onChange={(e) =>
                              setTransitionTier(e.target.value as "none" | "L1" | "L2" | "L3")
                            }
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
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
                          <label htmlFor="trans-review-id" className="block text-slate-300">Review ID (for E6)</label>
                          <input
                            id="trans-review-id"
                            value={transitionReviewId}
                            onChange={(e) => setTransitionReviewId(e.target.value)}
                            placeholder="rev-..."
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                        <div>
                          <label htmlFor="trans-reason" className="block text-slate-300">Reason</label>
                          <input
                            id="trans-reason"
                            value={transitionReason}
                            onChange={(e) => setTransitionReason(e.target.value)}
                            placeholder="Optional transition rationale"
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                      </div>
                      <div>
                        <label htmlFor="approvals-json" className="block text-slate-300">Ed25519 Approvals JSON</label>
                        <textarea
                          id="approvals-json"
                          rows={2}
                          value={approvalsJson}
                          onChange={(e) => setApprovalsJson(e.target.value)}
                          className="mt-1 w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-slate-100"
                        />
                      </div>
                      <button
                        type="submit"
                        className="rounded bg-amber-700 px-3 py-1 font-medium text-white hover:bg-amber-600"
                      >
                        Transition Aim
                      </button>
                    </form>

                    <form onSubmit={(e) => void handleSubmitReview(e)} className="space-y-2 border-t border-slate-800 pt-2">
                      <div className="grid grid-cols-3 gap-2">
                        <div>
                          <label htmlFor="rev-aim-id" className="block text-slate-300">Review Aim</label>
                          <input
                            id="rev-aim-id"
                            value={reviewAimId}
                            onChange={(e) => setReviewAimId(e.target.value)}
                            placeholder="aim_1"
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                        <div>
                          <label htmlFor="rev-run-id" className="block text-slate-300">Run ID</label>
                          <input
                            id="rev-run-id"
                            value={reviewRunId}
                            onChange={(e) => setReviewRunId(e.target.value)}
                            placeholder="run_..."
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          />
                        </div>
                        <div>
                          <label htmlFor="rev-tier" className="block text-slate-300">Requested Tier</label>
                          <select
                            id="rev-tier"
                            value={reviewTier}
                            onChange={(e) => setReviewTier(e.target.value as "L1" | "L2" | "L3")}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                          >
                            <option value="L1">L1</option>
                            <option value="L2">L2</option>
                            <option value="L3">L3</option>
                          </select>
                        </div>
                      </div>
                      <div className="flex items-end gap-2">
                        <div className="flex-1">
                          <label htmlFor="rev-claim-type" className="block text-slate-300">Review Claim Type</label>
                          <select
                            id="rev-claim-type"
                            value={reviewClaimType}
                            onChange={(e) => setReviewClaimType(e.target.value)}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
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
                        <button
                          type="submit"
                          className="rounded bg-rose-700 px-3 py-1 font-medium text-white hover:bg-rose-600"
                        >
                          Run Critic Review
                        </button>
                      </div>
                    </form>

                    {(detailQuery.data?.runs ?? []).length > 0 && (
                      <ul className="space-y-1 border-t border-slate-800 pt-2">
                        {(detailQuery.data?.runs ?? []).map((r) => (
                          <li key={r.run_id} className="flex items-center justify-between rounded bg-slate-950 px-2 py-1">
                            <span className="font-mono text-slate-200">
                              {r.run_id} · {r.status} ({r.evidence_tier})
                            </span>
                            <button
                              type="button"
                              onClick={() => void handleInspectReceipt(r.run_id)}
                              className="rounded border border-slate-700 px-2 py-0.5 text-sky-300 hover:bg-slate-800"
                            >
                              Inspect Receipt
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                    {workflowMessage && <p className="text-sky-300">{workflowMessage}</p>}
                    {inspectedReceipt && (
                      <pre
                        data-testid="run-receipt-viewer"
                        className="max-h-40 overflow-auto rounded border border-slate-700 bg-slate-950 p-2 text-[11px] text-emerald-200"
                      >
                        {JSON.stringify(inspectedReceipt, null, 2)}
                      </pre>
                    )}
                  </div>
                </div>
              </Tabs.Content>

              <Tabs.Content value="volcano" className="space-y-4">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <label htmlFor="result-artifact-select" className="text-slate-300">
                    Table:
                  </label>
                  <select
                    id="result-artifact-select"
                    value={resultArtifactId}
                    onChange={(e) => {
                      setSelectedResultArtifactId(e.target.value);
                      setSelectedRunId("");
                    }}
                    className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                  >
                    {(detailQuery.data?.artifacts ?? []).map((a) => (
                      <option key={a.artifact_id} value={a.artifact_id}>
                        {a.artifact_id} ({a.format})
                      </option>
                    ))}
                  </select>
                  <label htmlFor="export-aim-select" className="text-slate-300">
                    Aim:
                  </label>
                  <select
                    id="export-aim-select"
                    value={selectedAimId}
                    onChange={(e) => setSelectedAimId(e.target.value)}
                    className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                  >
                    <option value="">(auto)</option>
                    {(detailQuery.data?.aims ?? []).map((a) => (
                      <option key={a.aim_id} value={a.aim_id}>
                        {a.aim_id}
                      </option>
                    ))}
                  </select>
                  <label htmlFor="export-run-select" className="text-slate-300">
                    Run:
                  </label>
                  <select
                    id="export-run-select"
                    value={selectedRunId}
                    onChange={(e) => setSelectedRunId(e.target.value)}
                    className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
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
                    className="rounded border border-slate-600 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                  >
                    Export Deterministic SVG
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleExport("pdf")}
                    disabled={!resultArtifactId}
                    className="rounded border border-slate-600 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                  >
                    Export Deterministic PDF
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleExport("png")}
                    disabled={!resultArtifactId}
                    className="rounded border border-slate-600 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                  >
                    Export 300 DPI PNG
                  </button>
                  {exportMessage && (
                    <span data-testid="export-status" className="text-xs text-emerald-300">
                      {exportMessage}
                    </span>
                  )}
                </div>
                <Suspense
                  fallback={<div className="p-4 text-xs text-slate-400">Loading chart...</div>}
                >
                  <VolcanoECharts
                    columns={volcanoQuery.data ?? null}
                    selectedFeature={selectedFeature}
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
              </Tabs.Content>

              <Tabs.Content value="embedding" className="space-y-3">
                <div className="flex items-center gap-2 text-xs">
                  <label htmlFor="embedding-artifact-select" className="text-slate-300">
                    Embedding Artifact:
                  </label>
                  <select
                    id="embedding-artifact-select"
                    value={embeddingArtifactId}
                    onChange={(e) => setSelectedEmbeddingArtifactId(e.target.value)}
                    className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-100"
                  >
                    {(detailQuery.data?.artifacts ?? []).map((a) => (
                      <option key={a.artifact_id} value={a.artifact_id}>
                        {a.artifact_id} ({a.format})
                      </option>
                    ))}
                  </select>
                </div>
                <Suspense
                  fallback={<div className="p-4 text-xs text-slate-400">Loading WebGL2 view...</div>}
                >
                  <EmbeddingDeckGL
                    payload={embeddingQuery.data ?? null}
                    loading={embeddingQuery.isLoading}
                    error={
                      embeddingQuery.error instanceof Error ? embeddingQuery.error.message : null
                    }
                  />
                </Suspense>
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
