import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// One FastAPI app serves both frontends and both APIs (spec section 16); Quill is served under /quill.
// In development `pnpm dev` proxies both APIs to `make dev` on port 8000.
const API_TARGET = process.env.API_URL ?? "http://localhost:8000";

export default defineConfig({
  base: "/quill/",
  plugins: [tanstackRouter({ target: "react", autoCodeSplitting: true }), react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: API_TARGET, changeOrigin: true },
      "/quill/api": { target: API_TARGET, changeOrigin: true },
    },
  },
  // pdf.js ships a ~1.3 MB worker and the main chunk holds the shared UI kit; the 250 KB gzip budget
  // for the first page is checked separately.
  build: { chunkSizeWarningLimit: 1400 },
  test: {
    environment: "node",
    include: ["tests/**/*.test.{ts,tsx}"],
  },
});
