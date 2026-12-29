/// <reference types="vitest" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The API serves the built app at /app, so assets are built with base "/app/".
// In dev, Vite proxies API calls to the FastAPI server on :8000 so the browser sees one origin.
const API = process.env.DOCTHREAD_API_URL ?? "http://localhost:8000";

export default defineConfig({
  // VITE_DEMO=1 builds a static demo with relative asset paths and no backend (see src/demo).
  base: process.env.VITE_DEMO === "1" ? "./" : (process.env.VITE_BASE ?? "/app/"),
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/v1": { target: API, changeOrigin: true },
      "/healthz": { target: API, changeOrigin: true },
      "/readyz": { target: API, changeOrigin: true },
    },
  },
  build: {
    outDir: process.env.VITE_DEMO === "1" ? "dist-demo" : "dist",
    sourcemap: process.env.VITE_DEMO !== "1",
    target: "es2022",
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          markdown: ["react-markdown", "remark-gfm"],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
