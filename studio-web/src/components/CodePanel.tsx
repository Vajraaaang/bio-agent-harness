import type { ReportMethodItem } from "../types";
import { shortSha } from "./format";

interface Props {
  methods: ReportMethodItem[];
}

export default function CodePanel({ methods }: Props) {
  if (methods.length === 0) {
    return (
      <div className="studio-card p-6 text-center text-sm text-[var(--muted)]">
        No frozen analysis plans or code digests recorded in this session yet.
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {methods.map((m) => (
        <article key={m.plan_id} className="studio-card space-y-2.5 p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-[var(--ink)]">{m.kernel_id}</h2>
              <div className="mt-0.5 font-mono text-[11px] text-[var(--muted)]">
                {m.plan_id} · {m.execution_lane} · {m.purpose} · {m.calibration_status}
              </div>
            </div>
            <div className="flex flex-wrap gap-2 font-mono text-[11px] text-[var(--muted)]">
              <span>plan_sha256: {shortSha(m.plan_sha256, 16)}</span>
              {m.code_sha256 && <span>code_sha256: {shortSha(m.code_sha256, 16)}</span>}
            </div>
          </div>
          <pre className="studio-raised max-h-60 overflow-auto p-3 font-mono text-[11px] text-[var(--body)]">
            {JSON.stringify(m.parameters, null, 2)}
          </pre>
        </article>
      ))}
    </div>
  );
}
