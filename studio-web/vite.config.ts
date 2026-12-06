import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/devharness/interfaces/studio_static",
    emptyOutDir: true,
    sourcemap: false,
    modulePreload: false,
    rollupOptions: {
      output: {
        manualChunks: {
          echarts: ["echarts"],
          deckgl: ["@deck.gl/core", "@deck.gl/layers"],
        },
      },
    },
  },
});
