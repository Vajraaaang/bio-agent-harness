import { useMemo, useState } from "react";
import type { SessionReportPayload } from "../types";
import { formatBytes, formatIsoShort, historicalReportTier, isHistoricalTier, naturalCompare, recordedLabel, shortSha } from "./format";

interface Props {
  report: SessionReportPayload;
}

function CopyableSha({ sha, len = 16 }: { sha: string | null | undefined; len?: number }) {
  const [copied, setCopied] = useState(false);
  if (!sha) return <span className="font-mono text-[var(--muted)]">—</span>;
  async function handleCopy() {
    if (!sha) return;
    try {
      await navigator.clipboard.writeText(sha);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard failures
    }
  }
  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      title={`Copy full SHA-256: ${sha}`}
      className="inline-flex items-center gap-1 rounded border border-[var(--border)] bg-[var(--raised)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--ink)] transition hover:bg-[var(--soft)]"
    >
      <span>{copied ? "Copied!" : shortSha(sha, len)}</span>
    </button>
  );
}

export default function EvidencePanel({ report }: Props) {
  const [artifactFilter, setArtifactFilter] = useState("");
  const [roleFilter, setRoleFilter] = useState<string>("all");

  const { custody } = report.references;
  const inventory = report.data_and_design.artifact_inventory;
  const { reviews, stopping, unmet_gates } = report.conclusions_and_uncertainty;

  const originalInputs = useMemo(
    () =>
      inventory
        .filter((a) => a.role === "input" || a.source_lane === "intake")
        .sort((a, b) => naturalCompare(a.name, b.name)),
    [inventory],
  );
  const derivedArtifacts = useMemo(
    () => inventory.filter((a) => a.role !== "input" && a.source_lane !== "intake"),
    [inventory],
  );
  const filteredDerived = useMemo(() => {
    const q = artifactFilter.trim().toLowerCase();
    return derivedArtifacts.filter((art) => {
      if (roleFilter !== "all" && (art.role || art.source_lane) !== roleFilter) return false;
      if (!q) return true;
      return (
        art.name.toLowerCase().includes(q) ||
        art.artifact_id.toLowerCase().includes(q) ||
        art.relative_path.toLowerCase().includes(q) ||
        art.format.toLowerCase().includes(q)
      );
    });
  }, [derivedArtifacts, artifactFilter, roleFilter]);

  const stoppingObj = stopping as {
    ready_to_seal?: boolean;
    aims?: Array<{
      aim_id?: string;
      epistemic_state?: string;
      claim_tier?: string;
      disposition?: string;
    }>;
  };

  const historical = historicalReportTier(report) ||
    (Array.isArray(stoppingObj.aims) && stoppingObj.aims.some((aim) => isHistoricalTier(aim.claim_tier)));

  return (
    <div className="space-y-5">
      <p className="text-xs leading-relaxed text-[var(--muted)]">
        Every input file, frozen script, derived table, and figure is fingerprinted with a SHA-256
        digest and chained in the local SQLite WAL custody ledger and ExecutionDAG so tampering is
        detectable against the root hash.
      </p>

      {/* Top Custody Verification Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="studio-card p-4 text-xs">
          <div className="text-[var(--muted)]">Workspace Policy Mode</div>
          <div className="mt-1 font-mono text-sm font-semibold text-[var(--ink)]">
            {report.workspace_mode} {report.read_only ? "(read-only)" : "(offline interactive)"}
          </div>
          <div className="mt-1 text-[11px] text-[var(--muted)]">
            Workspace ID: <span className="font-mono">{shortSha(report.workspace_id, 16)}</span>
          </div>
        </div>
        <div className="studio-card p-4 text-xs">
          <div className="text-[var(--muted)]">SQLite WAL Custody Ledger</div>
          <div className="mt-1 flex items-center gap-2 text-sm font-semibold text-[var(--ink)]">
            <span
              className={`studio-badge ${
                custody.ledger_verified ? "studio-badge-good" : "studio-badge-bad"
              }`}
            >
              {custody.ledger_verified ? "Verified" : "Unverified"}
            </span>
            <span>{custody.ledger_events} events</span>
          </div>
          <div className="mt-1.5 flex items-center gap-1.5 text-[11px] text-[var(--muted)]">
            <span>Head:</span>
            <CopyableSha sha={custody.ledger_head_sha256} len={20} />
          </div>
        </div>
        <div className="studio-card p-4 text-xs">
          <div className="text-[var(--muted)]">SHA-256 ExecutionDAG</div>
          <div className="mt-1 flex items-center gap-2 text-sm font-semibold text-[var(--ink)]">
            <span
              className={`studio-badge ${
                custody.dag_verified ? "studio-badge-good" : "studio-badge-bad"
              }`}
            >
              {custody.dag_verified ? "Verified" : "Unverified"}
            </span>
            <span>{custody.dag_nodes} nodes</span>
          </div>
          <div className="mt-1.5">
            <span className="studio-clinical-banner">clinical_release_allowed=false</span>
          </div>
        </div>
      </div>

      {/* Structured Critic Reviews & Epistemic Stopping */}
      <div className="studio-card space-y-3 p-4 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-[var(--ink)]">
            Critic Reviews &amp; Epistemic Stopping
          </h2>
          {historical && <span className="studio-badge studio-badge-warn">Historical only</span>}
          {!historical && typeof stoppingObj.ready_to_seal === "boolean" && (
            <span
              className={`studio-badge ${
                stoppingObj.ready_to_seal ? "studio-badge-good" : "studio-badge-warn"
              }`}
            >
              {stoppingObj.ready_to_seal ? "Ready to seal" : "Open stopping gates"}
            </span>
          )}
        </div>

        {Array.isArray(stoppingObj.aims) && stoppingObj.aims.length > 0 && (
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {stoppingObj.aims.map((aim, idx) => (
              <div
                key={aim.aim_id || idx}
                className="studio-raised flex items-center justify-between gap-2 px-3 py-2"
              >
                <span className="font-mono font-semibold text-[var(--ink)]">{aim.aim_id}</span>
                <span
                  className={`studio-badge font-mono ${
                    aim.epistemic_state === "E6" && aim.claim_tier === "L1"
                      ? "studio-badge-good"
                      : aim.epistemic_state === "E_ABSTAIN"
                        ? "studio-badge-warn"
                        : ""
                  }`}
                >
                  {aim.epistemic_state} · {recordedLabel(aim.claim_tier)} ({aim.disposition})
                </span>
              </div>
            ))}
          </div>
        )}

        {reviews.length === 0 ? (
          <p className="text-[var(--muted)]">No independent critic reviews recorded yet.</p>
        ) : (
          <div className="report-table-wrap">
            <table className="report-table text-left text-xs">
              <thead>
                <tr>
                  <th scope="col">Aim</th>
                  <th scope="col">Verdict</th>
                  <th scope="col">Tier</th>
                  <th scope="col">Run</th>
                  <th scope="col">Report SHA-256</th>
                  <th scope="col">Reviewed</th>
                </tr>
              </thead>
              <tbody>
                {reviews.map((rev) => (
                  <tr key={rev.review_id}>
                    <td className="font-mono font-medium text-[var(--ink)]">{rev.aim_id}</td>
                    <td>
                      <span
                        className={`studio-badge ${
                          rev.verdict === "PASS" && rev.claim_tier === "L1" && !rev.stale
                            ? "studio-badge-good"
                            : "studio-badge-warn"
                        }`}
                      >
                        {rev.verdict}
                        {rev.stale ? " (stale)" : ""}
                      </span>
                    </td>
                    <td className="font-mono">{recordedLabel(rev.claim_tier)}</td>
                    <td className="font-mono text-[var(--muted)]">{rev.run_id || "—"}</td>
                    <td>
                      <CopyableSha sha={rev.report_sha256} len={16} />
                    </td>
                    <td className="whitespace-nowrap font-mono text-[11px] text-[var(--muted)]">
                      {formatIsoShort(rev.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <details className="report-disclosure">
          <summary>Raw stopping &amp; review JSON</summary>
          <pre className="studio-code-block mt-2 max-h-56">
            {JSON.stringify({ stopping, reviews }, null, 2)}
          </pre>
        </details>
      </div>

      {/* Ed25519 Plan Approvals */}
      <div className="studio-card space-y-2 p-4 text-xs">
        <h2 className="text-sm font-semibold text-[var(--ink)]">Ed25519 Plan Approvals</h2>
        <p className="text-[var(--muted)]">
          Approval history applies only to the original plan and revision.
          Each new plan requires fresh authorization.
        </p>
        {custody.approvals.length === 0 ? (
          <p className="text-[var(--muted)]">No dual-signer Ed25519 approvals recorded in session.</p>
        ) : (
          <ul className="space-y-1.5">
            {custody.approvals.map((app) => (
              <li
                key={app.approval_id}
                className="studio-raised flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 font-mono"
              >
                <span className="text-[var(--ink)]">
                  {app.signer_role}: {app.signer_id} (key {app.key_id})
                </span>
                <span className="text-[var(--muted)]">
                  plan {app.plan_id} · {formatIsoShort(app.created_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Original Inputs Table */}
      <div className="studio-card space-y-2.5 p-4">
        <h2 className="text-sm font-semibold text-[var(--ink)]">
          Original Input Files ({originalInputs.length})
        </h2>
        {originalInputs.length === 0 ? (
          <p className="text-xs text-[var(--muted)]">No intake files registered.</p>
        ) : (
          <div className="report-table-wrap">
            <table className="report-table text-left text-xs">
              <thead>
                <tr>
                  <th scope="col">Input File</th>
                  <th scope="col">Class</th>
                  <th scope="col">COUNT-1</th>
                  <th scope="col">SHA-256</th>
                  <th scope="col" className="text-right">
                    Size
                  </th>
                </tr>
              </thead>
              <tbody>
                {originalInputs.map((art) => (
                  <tr key={art.artifact_id}>
                    <td>
                      <div className="font-semibold text-[var(--ink)]">{art.name}</div>
                      <div className="break-all font-mono text-[11px] text-[var(--muted)]">
                        {art.artifact_id} · {art.relative_path}
                      </div>
                    </td>
                    <td>{art.measurement_class}</td>
                    <td>
                      <span
                        className={`studio-badge ${
                          art.count_1_verified ? "studio-badge-good" : ""
                        }`}
                      >
                        {art.count_1_verified ? "verified" : "unverified"}
                      </span>
                    </td>
                    <td>
                      <CopyableSha sha={art.sha256} len={16} />
                    </td>
                    <td className="whitespace-nowrap text-right tabular-num">
                      {formatBytes(art.size_bytes)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Derived Outputs & Artifacts Table (Wrapped Paths -> Size Never Clips!) */}
      <div className="studio-card space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-[var(--ink)]">
            Verified Outputs &amp; Artifacts ({derivedArtifacts.length})
          </h2>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label htmlFor="evidence-role-filter" className="sr-only">
              Filter by role
            </label>
            <select
              id="evidence-role-filter"
              value={roleFilter}
              onChange={(e) => setRoleFilter(e.target.value)}
              className="studio-input py-1 text-xs"
            >
              <option value="all">All roles</option>
              <option value="table">Tables</option>
              <option value="figure">Figures</option>
              <option value="code">Scripts</option>
              <option value="metadata">Metadata</option>
            </select>
            <label htmlFor="evidence-artifact-filter" className="sr-only">
              Search artifacts
            </label>
            <input
              id="evidence-artifact-filter"
              type="search"
              value={artifactFilter}
              onChange={(e) => setArtifactFilter(e.target.value)}
              placeholder="Search filename or ID..."
              className="studio-input py-1 text-xs"
            />
          </div>
        </div>

        <div className="report-table-wrap">
          <table className="report-table text-left text-xs">
            <thead>
              <tr>
                <th scope="col">Artifact &amp; Path</th>
                <th scope="col">Role / Format</th>
                <th scope="col">SHA-256</th>
                <th scope="col" className="text-right">
                  Size
                </th>
              </tr>
            </thead>
            <tbody>
              {filteredDerived.length === 0 ? (
                <tr>
                  <td colSpan={4} className="py-5 text-center text-[var(--muted)]">
                    No matching derived artifacts.
                  </td>
                </tr>
              ) : (
                filteredDerived.map((art) => (
                  <tr key={art.artifact_id}>
                    <td className="max-w-md">
                      <div className="font-semibold text-[var(--ink)]">{art.name}</div>
                      <div className="break-all font-mono text-[11px] text-[var(--muted)]">
                        {art.artifact_id} · {art.relative_path}
                      </div>
                    </td>
                    <td className="whitespace-nowrap">
                      <span className="studio-badge font-mono">
                        {art.role || art.source_lane} · {art.format}
                      </span>
                    </td>
                    <td className="whitespace-nowrap">
                      <CopyableSha sha={art.sha256} len={16} />
                    </td>
                    <td className="whitespace-nowrap text-right tabular-num">
                      {formatBytes(art.size_bytes)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Research Limits Disclosure */}
      <details className="report-disclosure">
        <summary>Research &amp; clinical release limits</summary>
        <div className="mt-2.5 space-y-1.5 text-xs text-[var(--body)]">
          <p>
            Clinical release is permanently disabled (<code>clinical_release_allowed=false</code>).
            L4 clinical validation is structurally unrepresentable in DevHarness V2 and requires
            qualified independent validation, authenticated approval, signature, and operational
            controls outside this studio.
          </p>
          {unmet_gates.length > 0 && (
            <ul className="list-disc space-y-1 pl-5 text-[var(--muted)]">
              {unmet_gates.map((gate) => (
                <li key={gate}>{gate}</li>
              ))}
            </ul>
          )}
        </div>
      </details>
    </div>
  );
}
