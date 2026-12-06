import { useEffect, useRef } from "react";
import type { ResultRow } from "../types";

interface Props {
  rows: ResultRow[];
  selectedFeature: string | null;
  onSelectFeature: (featureId: string) => void;
}

export default function VolcanoECharts({ rows, selectedFeature, onSelectFeature }: Props) {
  const hostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let disposed = false;
    let instance: { dispose: () => void } | null = null;

    async function mount() {
      if (!hostRef.current) return;
      const echarts = await import("echarts");
      if (disposed || !hostRef.current) return;
      const chart = echarts.init(hostRef.current, undefined, { renderer: "canvas" });
      instance = chart;
      const points = rows
        .filter((r) => typeof r.effect === "number" && typeof r.q_value === "number")
        .map((r) => {
          const q = Math.max(Number(r.q_value), 1e-12);
          return [Number(r.effect), -Math.log10(q), r.feature_id] as [number, number, string];
        });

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
            symbolSize: (val: [number, number, string]) => (val[2] === selectedFeature ? 13 : 7),
            data: points,
            itemStyle: {
              color: (params: { data?: [number, number, string] }) => {
                if (!params.data) return "#64748b";
                if (params.data[2] === selectedFeature) return "#f59e0b";
                return params.data[1] >= -Math.log10(0.05) ? "#38bdf8" : "#64748b";
              },
            },
          },
        ],
      });
      chart.on("click", (params: { data?: unknown }) => {
        if (Array.isArray(params.data) && typeof params.data[2] === "string") {
          onSelectFeature(params.data[2]);
        }
      });
    }

    void mount().catch(() => undefined);
    return () => {
      disposed = true;
      instance?.dispose();
    };
  }, [rows, selectedFeature, onSelectFeature]);

  return (
    <div
      ref={hostRef}
      data-testid="echarts-volcano"
      aria-label="Differential expression volcano plot"
      className="h-80 w-full rounded-lg border border-slate-700 bg-slate-900"
    />
  );
}
