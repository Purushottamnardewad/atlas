import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// where `atlas serve` is listening while you work on the UI
const api = process.env.ATLAS_API ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  // the path the page is served under. ATLAS_BASE=/atlas/ for a site that
  // puts Atlas at example.com/atlas. API calls follow it
  base: process.env.ATLAS_BASE || "/",
  server: {
    // the dev server passes API calls on, so the browser only ever talks to
    // one origin and the API needs no CORS setup
    proxy: {
      "/repos": api,
      "/health": api,
      "/jobs": api,
      "/limits": api,
    },
  },
  test: {
    environment: "jsdom",
    restoreMocks: true,
  },
});
