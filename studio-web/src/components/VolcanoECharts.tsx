import { useEffect, useMemo, useRef, useState } from "react";
import type { VolcanoColumns } from "../types";

interface Props {
  columns: VolcanoColumns | null;
  selectedFeature: string | null;
  onSelectFeature: (featureId: string) => void;
}

type EChartsInstance = {
  setOption: (option: Record<string, unknown>) => void;
  on: (event: string, handler: (params: { data?: unknown }) => void) => void;
  resize: () => void;
  dispose: () => void;
};

export default function VolcanoECharts({ columns, selectedFeature, onSelectFeature }: Props) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<EChartsInstance | null>(null);
  const onSelectRef = useRef(onSelectFeature);
  onSelectRef.current = onSelectFeature;
  const [chartReady, setChartReady] = useState(false);

  const points = useMemo(() => {
    if (!columns) return [] as [number, number, string][];
    const out: [number, number, string][] = [];
    const n = columns.feature_id.length;
    for (let i = 0; i < n; i += 1) {
      const eff = columns.effect[i];
      const qv = columns.q_value[i];
      if (typeof eff === "number" && typeof qv === "number") {
        const clampedQ = Math.max(qv, 1e-12);
        out.push([eff, -Math.log10(clampedQ), columns.feature_id[i]]);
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
    chart.setOption({
      backgroundColor: "#0f172a",
      tooltip: {
        trigger: "item",
        formatter: (params: { data?: [number, number, string] }) =>
          params.data
            ? `${params.data[2]}<br/>log2FC: ${params.data[0].toFixed(2)}<br/>-log10(q): ${params.data[1].toFixed(2)}`
            : "",
      },
      xAxis: { name: "log2FC", type: "value", axisLabel: { color: "#cbd5e1" } },
      yAxis: { name: "-log10(q)", type: "value", axisLabel: { color: "#cbd5e1" } },
      series: [
        {
          type: "scatter",
          large: true,
          largeThreshold: 2000,
          progressive: 4000,
          symbolSize: 5,
          data: points,
          itemStyle: { color: "#38bdf8", opacity: 0.72 },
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
  }, [chartReady, points, selectedFeature]);

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-xs text-slate-300">
        <span data-testid="volcano-count">
          Plotted genes: {points.length.toLocaleString()}
        </span>
        <span data-testid="selected-feature" className="font-mono text-amber-300">
          Selected: {selectedFeature ?? "none"}
        </span>
      </div>
      <div
        ref={hostRef}
        data-testid="echarts-volcano"
        aria-label="Differential expression volcano plot"
        className="h-80 w-full rounded-lg border border-slate-700 bg-slate-900"
      />
    </div>
  );
}
