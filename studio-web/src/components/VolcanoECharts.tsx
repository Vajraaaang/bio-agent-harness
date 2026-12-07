import { useEffect, useMemo, useRef, useState } from "react";
import type { VolcanoColumns } from "../types";

interface Props {
  columns: Partial<VolcanoColumns> | null;
  selectedFeature: string | null;
  onSelectFeature: (featureId: string) => void;
  resolvedTheme?: "dark" | "light";
}

export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function formatVolcanoTooltip(params: { data?: [number, number, string] }): string {
  if (!Array.isArray(params.data) || params.data.length < 3) {
    return "";
  }
  const [eff, negLogQ, featureId] = params.data;
  const effStr = typeof eff === "number" && Number.isFinite(eff) ? eff.toFixed(2) : "NA";
  const qStr = typeof negLogQ === "number" && Number.isFinite(negLogQ) ? negLogQ.toFixed(2) : "NA";
  return `${escapeHtml(String(featureId))}<br/>log2FC: ${escapeHtml(effStr)}<br/>-log10(q): ${escapeHtml(qStr)}`;
}

type EChartsInstance = {
  setOption: (option: Record<string, unknown>) => void;
  on: (event: string, handler: (params: { data?: unknown }) => void) => void;
  resize: () => void;
  dispose: () => void;
};

export default function VolcanoECharts({
  columns,
  selectedFeature,
  onSelectFeature,
  resolvedTheme = "dark",
}: Props) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<EChartsInstance | null>(null);
  const onSelectRef = useRef(onSelectFeature);
  onSelectRef.current = onSelectFeature;
  const [chartReady, setChartReady] = useState(false);

  const points = useMemo(() => {
    if (
      !columns ||
      !Array.isArray(columns.feature_id) ||
      !Array.isArray(columns.effect) ||
      !Array.isArray(columns.q_value)
    ) {
      return [] as [number, number, string][];
    }
    const out: [number, number, string][] = [];
    const n = Math.min(columns.feature_id.length, columns.effect.length, columns.q_value.length);
    for (let i = 0; i < n; i += 1) {
      const eff = columns.effect[i];
      const qv = columns.q_value[i];
      const fid = columns.feature_id[i];
      if (
        typeof eff === "number" &&
        Number.isFinite(eff) &&
        typeof qv === "number" &&
        Number.isFinite(qv) &&
        fid != null
      ) {
        const clampedQ = Math.max(qv, 1e-12);
        out.push([eff, -Math.log10(clampedQ), String(fid)]);
      }
    }
    return out;
  }, [columns]);

  useEffect(() => {
    let disposed = false;
    let instance: EChartsInstance | null = null;

    async function mountChart() {
      if (!hostRef.current) return;
      const echarts = await import("echarts");
      if (disposed || !hostRef.current) return;
      const chart = echarts.init(hostRef.current, undefined, { renderer: "canvas" });
      instance = chart as unknown as EChartsInstance;
      chartRef.current = instance;
      chart.on("click", (params: { data?: unknown }) => {
        if (Array.isArray(params.data) && typeof params.data[2] === "string") {
          onSelectRef.current(params.data[2]);
        }
      });
      setChartReady(true);
    }

    void mountChart().catch(() => undefined);
    return () => {
      disposed = true;
      chartRef.current = null;
      setChartReady(false);
      instance?.dispose();
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chartReady || !chart) return;
    const selectedPoint = selectedFeature
      ? points.filter((p) => p[2] === selectedFeature)
      : [];
    const isLight = resolvedTheme === "light";
    chart.setOption({
      backgroundColor: isLight ? "#ffffff" : "#141414",
      tooltip: {
        trigger: "item",
        formatter: formatVolcanoTooltip,
      },
      xAxis: { name: "log2FC", type: "value", axisLabel: { color: isLight ? "#444444" : "#cbd5e1" } },
      yAxis: { name: "-log10(q)", type: "value", axisLabel: { color: isLight ? "#444444" : "#cbd5e1" } },
      series: [
        {
          type: "scatter",
          large: true,
          largeThreshold: 2000,
          progressive: 4000,
          symbolSize: 5,
          data: points,
          itemStyle: { color: isLight ? "#0284c7" : "#38bdf8", opacity: 0.72 },
        },
        {
          type: "scatter",
          symbolSize: 13,
          data: selectedPoint,
          itemStyle: { color: "#f59e0b" },
          z: 10,
        },
      ],
    });
  }, [chartReady, points, selectedFeature, resolvedTheme]);

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-xs text-[var(--muted)]">
        <span data-testid="volcano-count">
          Plotted genes: {points.length.toLocaleString()}
        </span>
        <span data-testid="selected-feature" className="font-mono text-[var(--ink)]">
          Selected: {selectedFeature ?? "none"}
        </span>
      </div>
      <div
        ref={hostRef}
        data-testid="echarts-volcano"
        aria-label="Differential expression volcano plot"
        className="h-80 w-full rounded-lg border border-[var(--border)] bg-[var(--surface)]"
      />
    </div>
  );
}
