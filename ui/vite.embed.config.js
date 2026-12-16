import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Embed build: one ES module + one css file that the Augmaint shell loads at run time (see src/embed.jsx).
export default defineConfig({
  plugins: [react()],
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  build: {
    outDir: "dist-embed", emptyOutDir: true, chunkSizeWarningLimit: 2500, cssCodeSplit: false,
    lib: { entry: "src/embed.jsx", formats: ["es"], fileName: () => "diagnostics-ui.js" },
    rollupOptions: { output: { assetFileNames: "diagnostics-ui[extname]" } },
  },
});
