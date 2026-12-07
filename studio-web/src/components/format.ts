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

export function formatCellValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "number") {
    if (!Number.isFinite(val)) return "—";
    if (Number.isInteger(val)) return val.toLocaleString();
    return Math.abs(val) < 0.001 && val !== 0 ? val.toExponential(2) : val.toFixed(4).replace(/\.?0+$/, "");
  }
  if (typeof val === "boolean") return val ? "true" : "false";
  return String(val);
}
