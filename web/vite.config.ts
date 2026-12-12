import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

// where `atlas serve` is listening while you work on the UI
const api = process.env.ATLAS_API ?? "http://127.0.0.1:8000";

// link previews in LinkedIn, Slack and the like need the full address of the
// picture. ATLAS_SITE_URL=https://example.com/atlas/ adds it. without it a
// shared link shows the title and description only
function preview(): Plugin {
  const site = process.env.ATLAS_SITE_URL;
  return {
    name: "atlas-preview",
    transformIndexHtml() {
      if (!site) return [];
      const at = site.endsWith("/") ? site : `${site}/`;
      const meta = (attrs: Record<string, string>) => ({ tag: "meta", attrs, injectTo: "head" as const });
      return [
        meta({ property: "og:url", content: at }),
        meta({ property: "og:image", content: `${at}preview.png` }),
        meta({ property: "og:image:width", content: "1200" }),
        meta({ property: "og:image:height", content: "630" }),
        meta({ name: "twitter:card", content: "summary_large_image" }),
      ];
    },
  };
}

export default defineConfig({
  plugins: [react(), preview()],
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
