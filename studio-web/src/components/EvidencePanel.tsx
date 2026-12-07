import type { SessionReportPayload } from "../types";
import { formatBytes, shortSha } from "./format";

interface Props {
  report: SessionReportPayload;
}

export default function EvidencePanel({ report }: Props) {
  const { custody } = report.references;
  const inventory = report.data_and_design.artifact_inventory;
  const { reviews, stopping } = report.conclusions_and_uncertainty;

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="studio-card p-4 text-xs">
          <div className="text-[var(--muted)]">Workspace Policy Mode</div>
          <div className="mt-1 font-mono text-sm font-semibold text-[var(--ink)]">
            {report.workspace_mode} {report.read_only ? "(read-only)" : "(offline interactive)"}
          </div>
        </div>
        <div className="studio-card p-4 text-xs">
          <div className="text-[var(--muted)]">SQLite WAL Custody Ledger</div>
          <div className="mt-1 text-sm font-semibold text-[var(--ink)]">
            {custody.ledger_verified ? "Verified" : "Unverified"} · {custody.ledger_events} events
          </div>
          <div className="mt-1 font-mono text-[11px] text-[var(--muted)]">
            {shortSha(custody.ledger_head_sha256, 24)}
          </div>
        </div>
        <div className="studio-card p-4 text-xs">
          <div className="text-[var(--muted)]">SHA-256 ExecutionDAG</div>
          <div className="mt-1 text-sm font-semibold text-[var(--ink)]">
            {custody.dag_verified ? "Verified" : "Unverified"} · {custody.dag_nodes} nodes
          </div>
          <div className="mt-1 font-mono text-[11px] text-[var(--muted)]">
            clinical_release_allowed=false
          </div>
        </div>
      </div>

      <div className="studio-card space-y-2 p-4 text-xs">
        <h2 className="text-sm font-semibold text-[var(--ink)]">Ed25519 Plan Approvals</h2>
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
                  plan {app.plan_id} · {app.created_at}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="studio-card space-y-2 p-4 text-xs">
        <h2 className="text-sm font-semibold text-[var(--ink)]">
          Critic Reviews &amp; Epistemic Stopping
        </h2>
        <pre className="studio-raised max-h-40 overflow-auto p-3 font-mono text-[11px] text-[var(--body)]">
          {JSON.stringify({ stopping, reviews }, null, 2)}
        </pre>
      </div>

      <div className="report-table-wrap">
        <table className="report-table text-left text-xs">
          <thead>
            <tr>
              <th scope="col">Artifact ID</th>
              <th scope="col">Relative Path</th>
              <th scope="col">Lane</th>
              <th scope="col">Measurement Class</th>
              <th scope="col">SHA-256</th>
              <th scope="col" className="text-right">
                Size
              </th>
            </tr>
          </thead>
          <tbody>
            {inventory.map((art) => (
              <tr key={art.artifact_id}>
                <td className="font-mono font-semibold text-[var(--ink)]">{art.artifact_id}</td>
                <td className="font-mono">{art.relative_path}</td>
                <td className="font-mono">{art.source_lane}</td>
                <td>{art.measurement_class}</td>
                <td className="font-mono">{shortSha(art.sha256, 20)}</td>
                <td className="text-right tabular-num">{formatBytes(art.size_bytes)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
