// Puts Atlas at example.com/atlas. The route sends everything under /atlas
// here and the rest of the site never sees this Worker.
//
// It passes each request on to the Atlas server through a Cloudflare Tunnel,
// path and all: the server is started with ATLAS_BASE_PATH=/atlas and takes
// the prefix off itself. Two headers go with it:
//
//   X-Atlas-Proxy    the shared secret. the server refuses requests without
//                    it, so nobody can reach it around this Worker
//   X-Atlas-Visitor  the visitor's address, which the demo limits count by
//
// Whatever the visitor sent under those names is thrown away first.
//
// Settings, in wrangler.toml and as a secret:
//   ORIGIN        https address of the tunnel, such as https://atlas-origin.example.com
//   PROXY_SECRET  the same value as ATLAS_PROXY_SECRET on the server

export const BASE = "/atlas";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== BASE && !url.pathname.startsWith(`${BASE}/`)) {
      return new Response("Not found", { status: 404 });
    }
    if (!env.ORIGIN || !env.PROXY_SECRET) {
      return new Response("Atlas is not set up yet", { status: 503 });
    }

    const target = new URL(url.pathname + url.search, env.ORIGIN);
    const headers = new Headers(request.headers);
    headers.delete("X-Atlas-Proxy");
    headers.delete("X-Atlas-Visitor");
    headers.set("X-Atlas-Proxy", env.PROXY_SECRET);
    const visitor = request.headers.get("CF-Connecting-IP");
    if (visitor) headers.set("X-Atlas-Visitor", visitor);

    const body = ["GET", "HEAD"].includes(request.method) ? undefined : request.body;
    try {
      // manual, so the server's redirect from /atlas to /atlas/ reaches the browser.
      // the reply is passed back as it comes, so the answer stream is not held up
      return await fetch(target, { method: request.method, headers, body, redirect: "manual" });
    } catch {
      return new Response(JSON.stringify({ detail: "Atlas is not reachable right now." }), {
        status: 502,
        headers: { "Content-Type": "application/json" },
      });
    }
  },
};
