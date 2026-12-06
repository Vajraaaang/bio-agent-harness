import * as Tabs from "@radix-ui/react-tabs";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import {
  exchangeBootstrapCode,
  exportSessionFigure,
  fetchResultTable,
  fetchSessionDetail,
  fetchSessions,
  fetchVolcanoColumns,
  fetchWorkspaceStatus,
  logoutSession,
  uploadSessionFile,
} from "./api";
import ResultsTable from "./components/ResultsTable";

const VolcanoECharts = lazy(() => import("./components/VolcanoECharts"));
const EmbeddingDeckGL = lazy(() => import("./components/EmbeddingDeckGL"));

function StudioShell() {
  const [authenticated, setAuthenticated] = useState(false);
  const [bootstrapInput, setBootstrapInput] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [selectedFeature, setSelectedFeature] = useState<string | null>(null);
  const [tableSearch, setTableSearch] = useState("");
  const [sseStatus, setSseStatus] = useState<"disconnected" | "connected">("disconnected");
  const [exportMessage, setExportMessage] = useState<string | null>(null);
  const [uploadMessage, setUploadMessage] = useState<string | null>(null);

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

  const resultArtifactId = useMemo(() => {
    const arts = detailQuery.data?.artifacts ?? [];
    const hit = arts.find((a) => a.format === "parquet" || a.relative_path.endsWith(".parquet"));
    return hit?.artifact_id ?? "";
  }, [detailQuery.data]);

  const tableQuery = useQuery({
    queryKey: ["table", selectedSessionId, resultArtifactId, tableSearch],
    queryFn: () =>
      fetchResultTable(selectedSessionId, resultArtifactId, {
        limit: 100,
        search: tableSearch,
        orderBy: "q_value",
      }),
    enabled: authenticated && Boolean(selectedSessionId) && Boolean(resultArtifactId),
  });

  const volcanoQuery = useQuery({
    queryKey: ["volcano-columns", selectedSessionId, resultArtifactId],
    queryFn: () => fetchVolcanoColumns(selectedSessionId, resultArtifactId),
    enabled: authenticated && Boolean(selectedSessionId) && Boolean(resultArtifactId),
  });

  useEffect(() => {
    if (!authenticated || !selectedSessionId || typeof EventSource === "undefined") {
      setSseStatus("disconnected");
      return;
    }
    const es = new EventSource(`/api/sessions/${encodeURIComponent(selectedSessionId)}/events`);
    es.addEventListener("connected", () => setSseStatus("connected"));
    es.addEventListener("studio", () => {
      void detailQuery.refetch();
      void tableQuery.refetch();
      void volcanoQuery.refetch();
    });
    es.onerror = () => setSseStatus("disconnected");
    return () => {
      es.close();
      setSseStatus("disconnected");
    };
  }, [authenticated, selectedSessionId]);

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

  async function handleLogout() {
    await logoutSession();
    setAuthenticated(false);
    setSelectedSessionId("");
  }

  async function handleFileUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (!f || !selectedSessionId) return;
    setUploadMessage(null);
    try {
      const res = await uploadSessionFile(selectedSessionId, f);
      setUploadMessage(`Uploaded ${res.artifact_id} (${res.measurement_class})`);
      await detailQuery.refetch();
    } catch (err) {
      setUploadMessage(err instanceof Error ? err.message : "Upload failed");
    }
  }

  async function handleExport(fmt: "svg" | "pdf" | "png") {
    if (!selectedSessionId || !resultArtifactId) return;
    const out = await exportSessionFigure(selectedSessionId, resultArtifactId, fmt);
    setExportMessage(`Exported ${out.plot_id}.${fmt} (${out.figure_sha256.slice(0, 12)})`);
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
                  onClick={handleLogout}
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
            <form onSubmit={handleBootstrap} className="space-y-3">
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
                        onChange={handleFileUpload}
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
                </div>
              </Tabs.Content>

              <Tabs.Content value="volcano" className="space-y-4">
                <div className="flex flex-wrap items-center gap-2">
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
                    }}
                  />
                </Suspense>
                <ResultsTable
                  rows={tableQuery.data?.rows ?? []}
                  totalRows={tableQuery.data?.total_rows ?? 0}
                  search={tableSearch}
                  onSearchChange={setTableSearch}
                  selectedFeature={selectedFeature}
                  onSelectFeature={setSelectedFeature}
                />
              </Tabs.Content>

              <Tabs.Content value="embedding">
                <Suspense
                  fallback={<div className="p-4 text-xs text-slate-400">Loading WebGL2 view...</div>}
                >
                  <EmbeddingDeckGL />
                </Suspense>
              </Tabs.Content>
            </Tabs.Root>
          </div>
        )}
      </main>
    </div>
  );
}

const queryClient = new QueryClient();

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <StudioShell />
    </QueryClientProvider>
  );
}
