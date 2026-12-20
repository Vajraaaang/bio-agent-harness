import type { SessionReportPayload } from "../types";

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2)} ${units[idx]}`;
}

export function formatCount(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return "—";
  return Math.trunc(val).toLocaleString();
}

export function shortSha(sha: string | null | undefined, len = 12): string {
  if (!sha) return "—";
  return sha.slice(0, len);
}

export function basename(path: string | null | undefined): string {
  if (!path) return "";
  const trimmed = path.trim();
  const parts = trimmed.split(/[\\/]/);
  return parts[parts.length - 1] || trimmed;
}

export function humanizeFilename(name: string | null | undefined): string {
  if (!name) return "";
  const base = basename(name).replace(/\.(csv|tsv|parquet|pq|json|py|png|svg|pdf|h5ad)$/i, "");
  return base
    .replace(/[_-]+/g, " ")
    .replace(/\b(e\d+)\b/gi, (m) => m.toUpperCase())
    .replace(/^\w/, (c) => c.toUpperCase());
}

/**
 * Natural key comparator so developmental stages (E9, E10, E11; e09, e10, e11),
 * timepoints (D1, D2, D10), and numbered batches sort chronologically.
 */
export function naturalCompare(a: string, b: string): number {
  const re = /(\d+|\D+)/g;
  const pa = a.match(re) ?? [a];
  const pb = b.match(re) ?? [b];
  const len = Math.min(pa.length, pb.length);
  for (let i = 0; i < len; i += 1) {
    const sa = pa[i];
    const sb = pb[i];
    const na = /^\d+$/.test(sa) ? Number(sa) : NaN;
    const nb = /^\d+$/.test(sb) ? Number(sb) : NaN;
    if (!Number.isNaN(na) && !Number.isNaN(nb)) {
      if (na !== nb) return na - nb;
      continue;
    }
    const cmp = sa.toLowerCase().localeCompare(sb.toLowerCase());
    if (cmp !== 0) return cmp;
  }
  return pa.length - pb.length;
}

const PROPORTION_COL_HINT =
  /(share|fraction|rate|prop|proportion|machinery|identity|differentiation|detection|retention)/i;
const PERCENT_COL_HINT = /(percent|pct|%|_pp$|\(pp\))/i;
const ID_OR_COUNT_COL_HINT = /(^id$|_id$|^n_|cells|count|genes|strata|captures|rows|rank|index|p_value|q_value|pval|qval|padj|log2|effect|se$)/i;

/**
 * Detect if a column of numbers represents 0..1 proportions that should render as percentages.
 */
export function isProportionColumn(colName: string, values: unknown[]): boolean {
  if (PERCENT_COL_HINT.test(colName) || ID_OR_COUNT_COL_HINT.test(colName)) return false;
  const nums = values.filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (nums.length === 0) return false;
  const allInUnit = nums.every((v) => v >= 0 && v <= 1);
  const hasFractional = nums.some((v) => v > 0 && v < 1);
  return allInUnit && hasFractional && PROPORTION_COL_HINT.test(colName);
}

export function formatCellValue(val: unknown, opts?: { asPercent?: boolean; column?: string }): string {
  if (val === null || val === undefined || val === "") return "—";
  if (typeof val === "number") {
    if (!Number.isFinite(val)) return "—";
    if (opts?.asPercent) {
      return `${(val * 100).toFixed(1)}%`;
    }
    if (opts?.column && /(?:^|_)pp$/i.test(opts.column)) {
      return `${val >= 0 ? "+" : ""}${val.toFixed(1)} pp`;
    }
    if (Number.isInteger(val)) return val.toLocaleString();
    return Math.abs(val) < 0.001 && val !== 0
      ? val.toExponential(2)
      : val.toFixed(3).replace(/\.?0+$/, "");
  }
  if (typeof val === "boolean") return val ? "true" : "false";
  return String(val);
}

/**
 * Sort preview rows chronologically when a stage/timepoint column is present.
 */
export function sortRowsNaturally(
  columns: string[],
  rows: Array<Record<string, unknown>>,
): Array<Record<string, unknown>> {
  const stageCol = columns.find((c) => /^(stage|age|timepoint|day|batch)$/i.test(c));
  if (!stageCol || rows.length <= 1) return rows;
  return [...rows].sort((a, b) => {
    const va = String(a[stageCol] ?? "");
    const vb = String(b[stageCol] ?? "");
    return naturalCompare(va, vb);
  });
}

export interface EvidenceTierInfo {
  code: "L1" | "L2" | "L3" | "L4" | "none";
  humanLabel: string;
  scopeSummary: string;
}

export const EVIDENCE_LADDER: Array<{
  code: "L1" | "L2" | "L3" | "L4";
  heading: string;
  detail: string;
}> = [
  {
    code: "L1",
    heading: "L1 · Exploratory",
    detail: "Records execution and custody. Check failed estimates and limitations before interpreting results.",
  },
  {
    code: "L2",
    heading: "L2 · Historical calibration only",
    detail: "V2 calibration examples cannot establish validity for new analyses.",
  },
  {
    code: "L3",
    heading: "L3 · Historical corroboration only",
    detail: "V2 cannot issue new independent replication claims.",
  },
  {
    code: "L4",
    heading: "L4 · Clinical validation unavailable",
    detail: "Clinical release is permanently disabled in DevHarness V2.",
  },
];

export function isHistoricalTier(value?: string | null): boolean {
  return /(?:^|[^a-z0-9])L[23]\b/i.test(value ?? "");
}

export function historicalReportTier(report?: SessionReportPayload): string | undefined {
  if (!report) return;
  return [
    report.kpis.evidence_tier,
    report.conclusions_and_uncertainty.highest_evidence_tier,
    report.kpis.evidence_label,
    report.conclusions_and_uncertainty.evidence_label,
  ].find(isHistoricalTier);
}

export function recordedLabel(value?: string | null): string {
  if (!value || !isHistoricalTier(value) || /^historical/i.test(value)) return value ?? "";
  return `Historical only · ${value}`;
}

export function describeEvidenceTier(tier: string | null | undefined): EvidenceTierInfo {
  const raw = (tier ?? "").trim().toUpperCase();
  if (raw === "L1") {
    return {
      code: "L1",
      humanLabel: "Exploratory (L1 of 4)",
      scopeSummary: EVIDENCE_LADDER[0].detail,
    };
  }
  if (isHistoricalTier(raw)) {
    return {
      code: raw.includes("L3") ? "L3" : "L2",
      humanLabel: recordedLabel(raw),
      scopeSummary: "This record preserves its original scope. It grants no current approval or scientific authority.",
    };
  }
  return {
    code: "none",
    humanLabel: "Not yet evaluated",
    scopeSummary: "No current evidence tier has been established.",
  };
}

const DOI_RE = /^10\.\d{4,9}\/[-._;()/:A-Za-z0-9]+$/;
const PMID_RE = /^[1-9]\d{0,9}$/;

/**
 * Validate external citation URLs (only https DOI/PubMed/OpenAlex/EuropePMC/PMC links).
 */
export function safeCitationHref(url: string | null | undefined, identifier?: string | null): string | null {
  const candidates: string[] = [];
  if (url && url.trim()) candidates.push(url.trim());
  if (identifier && identifier.trim()) {
    const id = identifier.trim();
    if (/^https:\/\//i.test(id)) {
      candidates.push(id);
    } else if (DOI_RE.test(id)) {
      candidates.push(`https://doi.org/${id}`);
    } else if (/^doi:\s*/i.test(id)) {
      const stripped = id.replace(/^doi:\s*/i, "").trim();
      if (DOI_RE.test(stripped)) candidates.push(`https://doi.org/${stripped}`);
    } else if (PMID_RE.test(id)) {
      candidates.push(`https://pubmed.ncbi.nlm.nih.gov/${id}/`);
    } else if (/^PMID:\s*/i.test(id)) {
      const stripped = id.replace(/^PMID:\s*/i, "").trim();
      if (PMID_RE.test(stripped)) candidates.push(`https://pubmed.ncbi.nlm.nih.gov/${stripped}/`);
    }
  }
  const allowedHosts = new Set([
    "doi.org",
    "dx.doi.org",
    "pubmed.ncbi.nlm.nih.gov",
    "europepmc.org",
    "pmc.ncbi.nlm.nih.gov",
    "openalex.org",
  ]);
  for (const cand of candidates) {
    if (/\s/.test(cand)) continue;
    try {
      const parsed = new URL(cand);
      if (
        parsed.protocol === "https:" &&
        !parsed.username &&
        !parsed.password &&
        allowedHosts.has(parsed.hostname.toLowerCase())
      ) {
        return parsed.href;
      }
    } catch {
      // Ignore malformed candidate
    }
  }
  return null;
}

/**
 * Serialize rows to RFC-4180 CSV and trigger a browser download.
 */
export function downloadRowsAsCsv(
  filename: string,
  columns: string[],
  rows: Array<Record<string, unknown>>,
): void {
  const escape = (v: unknown) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const header = columns.map(escape).join(",");
  const body = rows.map((row) => columns.map((c) => escape(row[c])).join(",")).join("\n");
  const blob = new Blob([`${header}\n${body}\n`], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename.endsWith(".csv") ? filename : `${filename}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function downloadTextFile(filename: string, content: string, mime = "text/plain;charset=utf-8"): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function formatIsoShort(iso: string | null | undefined): string {
  if (!iso) return "—";
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/.exec(iso);
  return m ? `${m[1]} ${m[2]} UTC` : iso;
}
