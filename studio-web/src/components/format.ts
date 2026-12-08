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
    heading: "L1 · Exploratory (reproducible execution)",
    detail:
      "Scripts, tables, and figures ran cleanly and match verified input digests. Supports descriptive and exploratory findings.",
  },
  {
    code: "L2",
    heading: "L2 · Statistically calibrated",
    detail:
      "Prespecified confirmatory analysis passed quantitative calibration and independent design review within the tested cohort.",
  },
  {
    code: "L3",
    heading: "L3 · Independently replicated",
    detail:
      "Findings corroborated by independent biological replication or orthogonal scientific validation.",
  },
  {
    code: "L4",
    heading: "L4 · Clinically validated",
    detail:
      "Qualified clinical validation and approval (permanently disabled in DevHarness V2; clinical_release_allowed=false).",
  },
];

export function describeEvidenceTier(tier: string | null | undefined): EvidenceTierInfo {
  const raw = (tier ?? "").trim().toUpperCase();
  if (raw.startsWith("L1")) {
    return {
      code: "L1",
      humanLabel: "Exploratory (L1 of 4)",
      scopeSummary:
        "Scripts, tables, and figures are execution-verified against the supplied files. Confirmatory or causal claims still require independent biological replicates and a prespecified design (L2/L3).",
    };
  }
  if (raw.startsWith("L2")) {
    return {
      code: "L2",
      humanLabel: "Statistically calibrated (L2 of 4)",
      scopeSummary:
        "Quantitative calibration checks passed for the tested design. External generalization still requires independent biological replication (L3).",
    };
  }
  if (raw.startsWith("L3")) {
    return {
      code: "L3",
      humanLabel: "Independently replicated (L3 of 4)",
      scopeSummary:
        "Supported by independent scientific assessment and biological replication. Clinical use remains permanently disabled (L4).",
    };
  }
  return {
    code: "none",
    humanLabel: "Not yet evaluated",
    scopeSummary:
      "Execution evidence recorded; independent biological replication and a prespecified confirmatory analysis are required before confirmatory claims.",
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
