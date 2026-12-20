import { useMemo, useState } from "react";
import { fetchArtifactText, fetchRunCode } from "../api";
import type { ReportArtifactRow, ReportMethodItem } from "../types";
import { recordedLabel, downloadTextFile, formatBytes, humanizeFilename, shortSha } from "./format";

interface Props {
  sessionId: string;
  methods: ReportMethodItem[];
  inventory?: ReportArtifactRow[];
}

function CodeStepCard({
  sessionId,
  method,
  stepNumber,
  defaultOpen,
  artifactNameMap,
}: {
  sessionId: string;
  method: ReportMethodItem;
  stepNumber: number;
  defaultOpen: boolean;
  artifactNameMap: Map<string, string>;
}) {
  const [fullCode, setFullCode] = useState<string | null>(null);
  const [loadingCode, setLoadingCode] = useState(false);
  const [codeError, setCodeError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const displayedCode = fullCode ?? method.inline_code_preview ?? null;
  const hasScript = Boolean(displayedCode && displayedCode.trim().length > 0);
  const lang = method.language || (method.execution_lane === "tier2_exploratory" ? "python" : "kernel");
  const ext = lang.toLowerCase() === "r" ? ".R" : ".py";
  const paramEntries = Object.entries(method.parameters ?? {});

  async function handleLoadFullCode() {
    if (!method.run_id) return;
    setLoadingCode(true);
    setCodeError(null);
    try {
      const res = await fetchRunCode(sessionId, method.run_id);
      if (res.inline_code) {
        setFullCode(res.inline_code);
      } else {
        setCodeError("No inline script source stored for this run.");
      }
    } catch (err) {
      setCodeError(err instanceof Error ? err.message : "Failed to load script source");
    } finally {
      setLoadingCode(false);
    }
  }

  async function handleCopy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard unavailable
    }
  }

  const titleText = method.step_name || humanizeFilename(method.kernel_id);
  const slug =
    titleText
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "")
      .slice(0, 32) || "script";

  return (
    <details open={defaultOpen} className="report-disclosure studio-card p-4">
      <summary className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="flex flex-wrap items-center gap-2">
          <span className="studio-badge font-mono">Step {stepNumber}</span>
          <span className="font-semibold text-[var(--ink)]">{titleText}</span>
          <span className="font-mono text-xs text-[var(--muted)]">{method.kernel_id}</span>
        </span>
        <span className="flex flex-wrap items-center gap-1.5 text-xs font-normal">
          {method.run_status && (
            <span
              className={`studio-badge ${
                method.run_status === "completed"
                  ? "studio-badge-good"
                  : method.run_status === "failed"
                    ? "studio-badge-bad"
                    : ""
              }`}
            >
              {method.run_status}
            </span>
          )}
          <span className="studio-badge">{lang}</span>
          {(method.output_artifacts?.length ?? 0) > 0 && (
            <span className="studio-badge">
              {method.output_artifacts?.length} outputs
            </span>
          )}
        </span>
      </summary>

      <div className="mt-3 space-y-3 text-xs">
        {method.run_error && (
          <div className="rounded-lg bg-[var(--bad-soft)] p-2.5 font-mono text-[11px] text-[var(--bad)]">
            {method.run_error}
          </div>
        )}

        {hasScript && displayedCode ? (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[var(--muted)]">
                Frozen sandbox script
                {method.inline_code_truncated && !fullCode ? " (preview — click to expand full source)" : ""}
              </span>
              <div className="flex flex-wrap items-center gap-1.5">
                {method.inline_code_truncated && !fullCode && method.run_id && (
                  <button
                    type="button"
                    disabled={loadingCode}
                    onClick={() => void handleLoadFullCode()}
                    className="studio-btn py-1 text-[11px]"
                  >
                    {loadingCode ? "Loading..." : "Load full script"}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => void handleCopy(displayedCode)}
                  className="studio-btn py-1 text-[11px]"
                >
                  {copied ? "Copied!" : "Copy script"}
                </button>
                <button
                  type="button"
                  onClick={() =>
                    downloadTextFile(`step-${stepNumber}-${slug}${ext}`, displayedCode)
                  }
                  className="studio-btn py-1 text-[11px]"
                >
                  Download {ext}
                </button>
              </div>
            </div>
            <pre
              data-testid={`code-source-${method.plan_id}`}
              aria-label={`Step ${stepNumber} script source`}
              className="studio-code-block"
            >
              {displayedCode}
            </pre>
          </div>
        ) : method.execution_lane === "tier2_exploratory" && method.run_id ? (
          <div className="studio-raised flex flex-wrap items-center justify-between gap-2 p-3">
            <span className="text-[var(--muted)]">
              Script source recorded for run <span className="font-mono">{method.run_id}</span>.
            </span>
            <button
              type="button"
              disabled={loadingCode}
              onClick={() => void handleLoadFullCode()}
              className="studio-btn py-1 text-[11px]"
            >
              {loadingCode ? "Loading script..." : "Load script source"}
            </button>
          </div>
        ) : paramEntries.length > 0 ? (
          <div className="report-table-wrap">
            <table className="report-table text-left text-xs">
              <thead>
                <tr>
                  <th scope="col">Parameter</th>
                  <th scope="col">Frozen Value</th>
                </tr>
              </thead>
              <tbody>
                {paramEntries.map(([k, v]) => (
                  <tr key={k}>
                    <th scope="row" className="font-mono text-[var(--ink)]">
                      {k}
                    </th>
                    <td className="font-mono text-[var(--body)]">
                      {typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "—")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-[var(--muted)]">
            Curated kernel invocation ({method.kernel_id}) with default frozen parameters.
          </p>
        )}

        {codeError && (
          <p role="alert" className="text-[var(--bad)]">
            {codeError}
          </p>
        )}

        <details className="report-disclosure">
          <summary>Execution metadata, inputs, outputs &amp; digests</summary>
          <div className="mt-2.5 space-y-2.5">
            <div className="report-table-wrap">
              <table className="report-table text-left text-xs">
                <tbody>
                  <tr>
                    <th scope="row" className="w-40 font-medium text-[var(--muted)]">
                      Plan ID / SHA-256
                    </th>
                    <td className="font-mono text-[var(--ink)]">
                      {method.plan_id} · {shortSha(method.plan_sha256, 20)}
                    </td>
                  </tr>
                  {method.run_id && (
                    <tr>
                      <th scope="row" className="font-medium text-[var(--muted)]">
                        Run ID
                      </th>
                      <td className="font-mono text-[var(--ink)]">{method.run_id}</td>
                    </tr>
                  )}
                  {method.code_sha256 && (
                    <tr>
                      <th scope="row" className="font-medium text-[var(--muted)]">
                        Script SHA-256
                      </th>
                      <td className="font-mono text-[var(--ink)]">
                        {shortSha(method.code_sha256, 24)}
                      </td>
                    </tr>
                  )}
                  <tr>
                    <th scope="row" className="font-medium text-[var(--muted)]">
                      Lane / Calibration
                    </th>
                    <td className="font-mono text-[var(--body)]">
                      {method.execution_lane} · {method.purpose} · {recordedLabel(method.calibration_status)}
                    </td>
                  </tr>
                  {(method.input_artifact_ids?.length ?? 0) > 0 && (
                    <tr>
                      <th scope="row" className="font-medium text-[var(--muted)]">
                        Inputs
                      </th>
                      <td className="text-[var(--body)]">
                        {method.input_artifact_ids
                          ?.map((id) => artifactNameMap.get(id) || id)
                          .join(", ")}
                      </td>
                    </tr>
                  )}
                  {(method.output_artifacts?.length ?? 0) > 0 && (
                    <tr>
                      <th scope="row" className="font-medium text-[var(--muted)]">
                        Outputs
                      </th>
                      <td className="text-[var(--body)]">
                        {method.output_artifacts
                          ?.map((o) => `${o.name} (${formatBytes(o.size_bytes)})`)
                          .join(", ")}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>

            {method.replay_hint && (
              <div className="space-y-1">
                <div className="font-medium text-[var(--muted)]">Replay reference</div>
                <pre className="studio-raised overflow-auto p-2.5 font-mono text-[11px] text-[var(--ink)]">
                  {method.replay_hint}
                </pre>
              </div>
            )}
          </div>
        </details>
      </div>
    </details>
  );
}

export default function CodePanel({ sessionId, methods, inventory = [] }: Props) {
  const [loadedArtifacts, setLoadedArtifacts] = useState<Record<string, string>>({});
  const [loadingArtId, setLoadingArtId] = useState<string | null>(null);

  const artifactNameMap = useMemo(() => {
    const m = new Map<string, string>();
    for (const item of inventory) {
      m.set(item.artifact_id, item.name);
    }
    return m;
  }, [inventory]);

  const primaryMethods = useMemo(
    () => methods.filter((m) => !m.is_failed_attempt),
    [methods],
  );
  const failedMethods = useMemo(
    () => methods.filter((m) => m.is_failed_attempt),
    [methods],
  );

  const scriptArtifacts = useMemo(
    () =>
      inventory.filter(
        (a) =>
          a.role === "code" ||
          ["py", "r", "sh", "ipynb"].includes(a.format.toLowerCase()),
      ),
    [inventory],
  );

  async function handleInspectScriptArtifact(aid: string) {
    setLoadingArtId(aid);
    try {
      const res = await fetchArtifactText(sessionId, aid);
      setLoadedArtifacts((prev) => ({ ...prev, [aid]: res.content }));
    } catch {
      setLoadedArtifacts((prev) => ({ ...prev, [aid]: "# Unable to load artifact source." }));
    } finally {
      setLoadingArtId(null);
    }
  }

  if (methods.length === 0 && scriptArtifacts.length === 0) {
    return (
      <div className="studio-card p-6 text-center text-sm text-[var(--muted)]">
        No frozen analysis plans or scripts recorded in this session yet.
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="space-y-1">
        <h2 className="text-base font-semibold text-[var(--ink)]">Analysis scripts &amp; plans</h2>
        <p className="text-xs text-[var(--muted)]">
          Exact frozen scripts and curated kernel invocations executed in chronological order inside
          the sandboxed DevHarness runtime.
        </p>
      </div>

      {primaryMethods.length > 0 && (
        <div className="space-y-3">
          {primaryMethods.map((m, idx) => (
            <CodeStepCard
              key={m.plan_id}
              sessionId={sessionId}
              method={m}
              stepNumber={idx + 1}
              defaultOpen={idx === 0}
              artifactNameMap={artifactNameMap}
            />
          ))}
        </div>
      )}

      {failedMethods.length > 0 && (
        <details className="report-disclosure" open={primaryMethods.length === 0}>
          <summary>
            Failed or diagnostic script attempts ({failedMethods.length})
          </summary>
          <div className="mt-3 space-y-3">
            {failedMethods.map((m, idx) => (
              <CodeStepCard
                key={m.plan_id}
                sessionId={sessionId}
                method={m}
                stepNumber={idx + 1}
                defaultOpen={false}
                artifactNameMap={artifactNameMap}
              />
            ))}
          </div>
        </details>
      )}

      {scriptArtifacts.length > 0 && (
        <details className="report-disclosure">
          <summary>Registered source script artifacts ({scriptArtifacts.length})</summary>
          <div className="mt-3 space-y-2.5 text-xs">
            {scriptArtifacts.map((art) => {
              const content = loadedArtifacts[art.artifact_id];
              return (
                <div key={art.artifact_id} className="studio-raised space-y-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="font-mono font-semibold text-[var(--ink)]">{art.name}</span>
                      <span className="ml-2 text-[var(--muted)]">
                        {formatBytes(art.size_bytes)} · sha256 {shortSha(art.sha256, 12)}
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {!content && (
                        <button
                          type="button"
                          disabled={loadingArtId === art.artifact_id}
                          onClick={() => void handleInspectScriptArtifact(art.artifact_id)}
                          className="studio-btn py-1 text-[11px]"
                        >
                          {loadingArtId === art.artifact_id ? "Loading..." : "Preview source"}
                        </button>
                      )}
                      {content && (
                        <button
                          type="button"
                          onClick={() => downloadTextFile(art.name, content)}
                          className="studio-btn py-1 text-[11px]"
                        >
                          Download
                        </button>
                      )}
                    </div>
                  </div>
                  {content && <pre className="studio-code-block">{content}</pre>}
                </div>
              );
            })}
          </div>
        </details>
      )}
    </div>
  );
}
