import { useEffect, useMemo, useRef, useState } from "react";
import type { EmbeddingPayload } from "../types";

const CLUSTER_COLORS: [number, number, number][] = [
  [56, 189, 248],
  [230, 159, 0],
  [0, 158, 115],
  [204, 121, 167],
  [240, 228, 66],
  [0, 114, 178],
  [213, 94, 0],
];

interface Props {
  payload: EmbeddingPayload | null;
  loading?: boolean;
  error?: string | null;
}

interface IndexedDatum {
  x: number;
  y: number;
  clusterCode: number;
}

function drawCanvas2D(canvas: HTMLCanvasElement, payload: EmbeddingPayload): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const width = canvas.width || 800;
  const height = canvas.height || 320;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#020617";
  ctx.fillRect(0, 0, width, height);

  const n = payload.x.length;
  if (n === 0) return;

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (let i = 0; i < n; i += 1) {
    const xv = payload.x[i];
    const yv = payload.y[i];
    if (xv < minX) minX = xv;
    if (xv > maxX) maxX = xv;
    if (yv < minY) minY = yv;
    if (yv > maxY) maxY = yv;
  }
  const spanX = Math.max(1e-6, maxX - minX);
  const spanY = Math.max(1e-6, maxY - minY);
  const pad = 16;
  const plotW = Math.max(1, width - 2 * pad);
  const plotH = Math.max(1, height - 2 * pad);

  const buckets = new Map<number, number[]>();
  for (let i = 0; i < n; i += 1) {
    const code = (payload.cluster_codes[i] ?? 0) % CLUSTER_COLORS.length;
    let arr = buckets.get(code);
    if (!arr) {
      arr = [];
      buckets.set(code, arr);
    }
    arr.push(i);
  }
  for (const [code, indices] of buckets.entries()) {
    const [r, g, b] = CLUSTER_COLORS[code] ?? [148, 163, 184];
    ctx.fillStyle = `rgba(${r}, ${g}, ${b}, 0.78)`;
    for (const idx of indices) {
      const px = pad + ((payload.x[idx] - minX) / spanX) * plotW;
      const py = height - pad - ((payload.y[idx] - minY) / spanY) * plotH;
      ctx.fillRect(px, py, 2, 2);
    }
  }
}

export default function EmbeddingDeckGL({ payload, loading = false, error = null }: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [rendererMode, setRendererMode] = useState<"webgl2" | "canvas2d">("webgl2");

  const { points, viewCenter, initialZoom } = useMemo(() => {
    if (!payload || payload.x.length === 0) {
      return { points: [] as IndexedDatum[], viewCenter: [0, 0, 0] as [number, number, number], initialZoom: 4 };
    }
    const n = payload.x.length;
    const out: IndexedDatum[] = new Array(n);
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < n; i += 1) {
      const xv = payload.x[i];
      const yv = payload.y[i];
      if (xv < minX) minX = xv;
      if (xv > maxX) maxX = xv;
      if (yv < minY) minY = yv;
      if (yv > maxY) maxY = yv;
      out[i] = { x: xv, y: yv, clusterCode: payload.cluster_codes[i] ?? 0 };
    }
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const span = Math.max(1e-3, maxX - minX, maxY - minY);
    const zoom = Math.max(-12, Math.min(8, Math.log2(260 / span)));
    return { points: out, viewCenter: [cx, cy, 0] as [number, number, number], initialZoom: zoom };
  }, [payload]);

  useEffect(() => {
    if (!payload || points.length === 0) return;
    let deckInstance: { finalize: () => void } | null = null;
    let cancelled = false;

    async function initRenderer() {
      const canvas = canvasRef.current;
      if (!canvas || !payload) return;
      const probeCanvas = document.createElement("canvas");
      const gl = probeCanvas.getContext("webgl2");
      if (!gl) {
        setRendererMode("canvas2d");
        drawCanvas2D(canvas, payload);
        return;
      }
      const [{ Deck, OrthographicView }, { ScatterplotLayer }] = await Promise.all([
        import("@deck.gl/core"),
        import("@deck.gl/layers"),
      ]);
      if (cancelled) return;
      setRendererMode("webgl2");
      deckInstance = new Deck({
        canvas,
        width: "100%",
        height: 320,
        views: new OrthographicView({ id: "ortho" }),
        initialViewState: { target: viewCenter, zoom: initialZoom },
        controller: true,
        layers: [
          new ScatterplotLayer<IndexedDatum>({
            id: `embedding-${payload.artifact_id}`,
            data: points,
            getPosition: (d) => [d.x, d.y],
            getFillColor: (d) =>
              CLUSTER_COLORS[d.clusterCode % CLUSTER_COLORS.length] ?? [148, 163, 184],
            getRadius: 0.04,
            radiusMinPixels: 1.5,
          }),
        ],
      });
    }

    void initRenderer().catch(() => {
      if (!cancelled && canvasRef.current && payload) {
        setRendererMode("canvas2d");
        drawCanvas2D(canvasRef.current, payload);
      }
    });
    return () => {
      cancelled = true;
      deckInstance?.finalize();
    };
  }, [payload, points, viewCenter, initialZoom]);

  const pointCount = payload?.returned_rows ?? 0;

  return (
    <div className="space-y-2 rounded-lg border border-slate-700 bg-slate-900 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-300">
        <span>
          {loading
            ? "Loading embedding..."
            : payload
              ? `Embedding / Spatial Scatter (${pointCount.toLocaleString()} points · ${payload.x_col} vs ${payload.y_col})`
              : "No embedding artifact in session"}
        </span>
        <span data-testid="embedding-renderer">Renderer: {rendererMode}</span>
      </div>
      {error && (
        <p role="alert" className="text-xs text-rose-300">
          {error}
        </p>
      )}
      {payload && payload.clusters.length > 0 && (
        <div className="flex flex-wrap gap-2 text-[11px] text-slate-300">
          {payload.clusters.slice(0, 10).map((label, idx) => {
            const [r, g, b] = CLUSTER_COLORS[idx % CLUSTER_COLORS.length] ?? [148, 163, 184];
            return (
              <span key={label} className="inline-flex items-center gap-1 rounded bg-slate-950 px-2 py-0.5">
                <span
                  className="inline-block h-2 w-2 rounded-full"
                  style={{ backgroundColor: `rgb(${r}, ${g}, ${b})` }}
                />
                {label}
              </span>
            );
          })}
        </div>
      )}
      <canvas
        ref={canvasRef}
        data-testid="deckgl-canvas"
        aria-label="Single-cell WebGL2 embedding scatter plot"
        width={800}
        height={320}
        className="h-80 w-full rounded bg-slate-950"
      />
    </div>
  );
}
