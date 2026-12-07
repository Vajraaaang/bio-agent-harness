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
  resolvedTheme?: "dark" | "light";
}

interface IndexedDatum {
  x: number;
  y: number;
  clusterCode: number;
}

function clearCanvas2D(canvas: HTMLCanvasElement): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const width = canvas.width || 800;
  const height = canvas.height || 320;
  ctx.clearRect(0, 0, width, height);
}

function drawCanvas2D(
  canvas: HTMLCanvasElement,
  payload: EmbeddingPayload,
  resolvedTheme: "dark" | "light",
): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const width = canvas.width || 800;
  const height = canvas.height || 320;
  ctx.clearRect(0, 0, width, height);

  const xArr = Array.isArray(payload.x) ? payload.x : [];
  const yArr = Array.isArray(payload.y) ? payload.y : [];
  const clusterCodes = Array.isArray(payload.cluster_codes) ? payload.cluster_codes : [];
  const n = Math.min(xArr.length, yArr.length);
  if (n === 0) return;

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  const validIndices: number[] = [];
  for (let i = 0; i < n; i += 1) {
    const xv = xArr[i];
    const yv = yArr[i];
    if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
    validIndices.push(i);
    if (xv < minX) minX = xv;
    if (xv > maxX) maxX = xv;
    if (yv < minY) minY = yv;
    if (yv > maxY) maxY = yv;
  }
  if (validIndices.length === 0) return;

  ctx.fillStyle = resolvedTheme === "light" ? "#f7f7f6" : "#141414";
  ctx.fillRect(0, 0, width, height);

  const spanX = Math.max(1e-6, maxX - minX);
  const spanY = Math.max(1e-6, maxY - minY);
  const pad = 16;
  const plotW = Math.max(1, width - 2 * pad);
  const plotH = Math.max(1, height - 2 * pad);

  const buckets = new Map<number, number[]>();
  for (const i of validIndices) {
    const rawCode = clusterCodes[i] ?? 0;
    const code =
      ((rawCode % CLUSTER_COLORS.length) + CLUSTER_COLORS.length) % CLUSTER_COLORS.length;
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
      const px = pad + ((xArr[idx] - minX) / spanX) * plotW;
      const py = height - pad - ((yArr[idx] - minY) / spanY) * plotH;
      ctx.fillRect(px, py, 2, 2);
    }
  }
}

export default function EmbeddingDeckGL({
  payload,
  loading = false,
  error = null,
  resolvedTheme = "dark",
}: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const hasCanvas2dRef = useRef(false);
  const [rendererMode, setRendererMode] = useState<"webgl2" | "canvas2d">("webgl2");

  const { points, viewCenter, initialZoom } = useMemo(() => {
    if (
      !payload ||
      !Array.isArray(payload.x) ||
      !Array.isArray(payload.y) ||
      payload.x.length === 0 ||
      payload.y.length === 0
    ) {
      return {
        points: [] as IndexedDatum[],
        viewCenter: [0, 0, 0] as [number, number, number],
        initialZoom: 4,
      };
    }
    const n = Math.min(payload.x.length, payload.y.length);
    const clusterCodes = Array.isArray(payload.cluster_codes) ? payload.cluster_codes : [];
    const out: IndexedDatum[] = [];
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < n; i += 1) {
      const xv = payload.x[i];
      const yv = payload.y[i];
      if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
      if (xv < minX) minX = xv;
      if (xv > maxX) maxX = xv;
      if (yv < minY) minY = yv;
      if (yv > maxY) maxY = yv;
      out.push({ x: xv, y: yv, clusterCode: clusterCodes[i] ?? 0 });
    }
    if (out.length === 0) {
      return {
        points: [] as IndexedDatum[],
        viewCenter: [0, 0, 0] as [number, number, number],
        initialZoom: 4,
      };
    }
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const span = Math.max(1e-3, maxX - minX, maxY - minY);
    const zoom = Math.max(-12, Math.min(8, Math.log2(260 / span)));
    return { points: out, viewCenter: [cx, cy, 0] as [number, number, number], initialZoom: zoom };
  }, [payload]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (
      !payload ||
      !Array.isArray(payload.x) ||
      !Array.isArray(payload.y) ||
      points.length === 0
    ) {
      if (canvas && hasCanvas2dRef.current) {
        clearCanvas2D(canvas);
      }
      return;
    }
    let deckInstance: { finalize: () => void } | null = null;
    let cancelled = false;

    async function initRenderer() {
      const canvas = canvasRef.current;
      if (!canvas || !payload) return;
      const probeCanvas = document.createElement("canvas");
      const gl = probeCanvas.getContext("webgl2");
      if (!gl) {
        setRendererMode("canvas2d");
        hasCanvas2dRef.current = true;
        drawCanvas2D(canvas, payload, resolvedTheme);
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
              CLUSTER_COLORS[
                ((d.clusterCode % CLUSTER_COLORS.length) + CLUSTER_COLORS.length) %
                  CLUSTER_COLORS.length
              ] ?? [148, 163, 184],
            getRadius: 0.04,
            radiusMinPixels: 1.5,
          }),
        ],
      });
    }

    void initRenderer().catch(() => {
      if (!cancelled && canvasRef.current && payload) {
        setRendererMode("canvas2d");
        hasCanvas2dRef.current = true;
        drawCanvas2D(canvasRef.current, payload, resolvedTheme);
      }
    });
    return () => {
      cancelled = true;
      deckInstance?.finalize();
    };
  }, [payload, points, viewCenter, initialZoom, resolvedTheme]);

  const pointCount =
    payload && typeof payload.returned_rows === "number" ? payload.returned_rows : points.length;
  const clusters = payload && Array.isArray(payload.clusters) ? payload.clusters : [];

  return (
    <div className="studio-card space-y-2 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--muted)]">
        <span>
          {loading
            ? "Loading embedding..."
            : payload
              ? `Embedding / Spatial Scatter (${pointCount.toLocaleString()} points · ${payload.x_col ?? "x"} vs ${payload.y_col ?? "y"})`
              : "No embedding artifact in session"}
        </span>
        <span data-testid="embedding-renderer">Renderer: {rendererMode}</span>
      </div>
      {error && (
        <p role="alert" className="text-xs text-[var(--bad)]">
          {error}
        </p>
      )}
      {clusters.length > 0 && (
        <div className="flex flex-wrap gap-2 text-[11px] text-[var(--body)]">
          {clusters.slice(0, 10).map((label, idx) => {
            const [r, g, b] = CLUSTER_COLORS[idx % CLUSTER_COLORS.length] ?? [148, 163, 184];
            return (
              <span
                key={`${label}-${idx}`}
                className="studio-raised inline-flex items-center gap-1 px-2 py-0.5"
              >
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
        className="h-80 w-full rounded border border-[var(--border)] bg-[var(--paper)]"
      />
    </div>
  );
}
