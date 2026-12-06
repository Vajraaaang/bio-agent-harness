import { useEffect, useMemo, useRef, useState } from "react";
import type { EmbeddingPoint } from "../types";

function generateEmbeddingPoints(count: number): EmbeddingPoint[] {
  const pts: EmbeddingPoint[] = new Array(count);
  for (let i = 0; i < count; i += 1) {
    const cluster = i % 4;
    const angle = (i * 0.61803398875) % (Math.PI * 2);
    const radius = ((i % 97) / 97) * 1.4;
    const cx = cluster < 2 ? -2.2 : 2.2;
    const cy = cluster % 2 === 0 ? -1.8 : 1.8;
    pts[i] = {
      x: cx + Math.cos(angle) * radius,
      y: cy + Math.sin(angle) * radius,
      cluster,
      label: `Cell_${i}`,
    };
  }
  return pts;
}

const CLUSTER_COLORS: [number, number, number][] = [
  [56, 189, 248],
  [230, 159, 0],
  [0, 158, 115],
  [204, 121, 167],
];

export default function EmbeddingDeckGL() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [pointCount] = useState(100_000);
  const [rendererMode, setRendererMode] = useState<"webgl2" | "canvas2d">("webgl2");
  const points = useMemo(() => generateEmbeddingPoints(pointCount), [pointCount]);

  useEffect(() => {
    let deckInstance: { finalize: () => void } | null = null;
    let cancelled = false;

    async function initDeck() {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const gl = canvas.getContext("webgl2");
      if (!gl) {
        setRendererMode("canvas2d");
        return;
      }
      const [{ Deck, OrthographicView }, { ScatterplotLayer }] = await Promise.all([
        import("@deck.gl/core"),
        import("@deck.gl/layers"),
      ]);
      if (cancelled) return;
      deckInstance = new Deck({
        canvas,
        width: "100%",
        height: 320,
        views: new OrthographicView({ id: "ortho" }),
        initialViewState: { target: [0, 0, 0], zoom: 5 },
        controller: true,
        layers: [
          new ScatterplotLayer<EmbeddingPoint>({
            id: "umap-100k",
            data: points,
            getPosition: (d) => [d.x, d.y],
            getFillColor: (d) => CLUSTER_COLORS[d.cluster] ?? [148, 163, 184],
            getRadius: 0.04,
            radiusMinPixels: 1.5,
          }),
        ],
      });
    }

    void initDeck().catch(() => setRendererMode("canvas2d"));
    return () => {
      cancelled = true;
      deckInstance?.finalize();
    };
  }, [points]);

  return (
    <div className="space-y-2 rounded-lg border border-slate-700 bg-slate-900 p-4">
      <div className="flex items-center justify-between text-xs text-slate-300">
        <span>Embedding / Spatial Scatter ({pointCount.toLocaleString()} points)</span>
        <span data-testid="embedding-renderer">Renderer: {rendererMode}</span>
      </div>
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
