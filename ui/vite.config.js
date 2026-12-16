import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Built files are served by FastAPI at /diagnostics (main.py). In dev, /api is proxied to the local API.
export default defineConfig({
  plugins: [react()],
  base: "/diagnostics/",
  server: { port: 5173, proxy: { "/api": "http://127.0.0.1:8077" } },
  build: { outDir: "dist", emptyOutDir: true, chunkSizeWarningLimit: 1500 },
});
