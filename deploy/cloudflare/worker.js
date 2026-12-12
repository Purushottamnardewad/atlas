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

// what Cloudflare answers when the tunnel or the server behind it is down:
// 502 to 504 from cloudflared, 52x from Cloudflare, 530 when no tunnel is connected
const DOWN = new Set([502, 503, 504, 520, 521, 522, 523, 524, 530]);

// Atlas's own errors are JSON with a reason. Those are passed on as they are.
// Cloudflare answers in JSON too when JSON was asked for, and marks it as its own
async function isDown(reply) {
  if (!DOWN.has(reply.status)) return false;
  if (!(reply.headers.get("Content-Type") || "").includes("json")) return true;
  try {
    return (await reply.clone().json()).cloudflare_error === true;
  } catch {
    return false;
  }
}

const MESSAGE = "Atlas is offline right now. Try again in a little while.";

// a page for a visitor, JSON for the page's own requests
function offline(request) {
  const headers = { "Retry-After": "300", "Cache-Control": "no-store" };
  if ((request.headers.get("Accept") || "").includes("text/html")) {
    return new Response(OFFLINE_PAGE, {
      status: 503,
      headers: { ...headers, "Content-Type": "text/html; charset=utf-8" },
    });
  }
  return new Response(JSON.stringify({ detail: MESSAGE }), {
    status: 503,
    headers: { ...headers, "Content-Type": "application/json" },
  });
}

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
      const reply = await fetch(target, { method: request.method, headers, body, redirect: "manual" });
      return (await isDown(reply)) ? offline(request) : reply;
    } catch {
      return offline(request);
    }
  },
};

const OFFLINE_PAGE = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Atlas is offline</title>
<script>
  // the light or dark the visitor picked in Atlas, which shares this site's storage
  try {
    const theme = localStorage.getItem("atlas.theme");
    if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  } catch {}
</script>
<style>
  :root {
    color-scheme: light dark;
    --bg: light-dark(#fcfbf8, #1a1a18); --card: light-dark(#ffffff, #22221f);
    --line: light-dark(#e7e5e0, #34332f); --text: light-dark(#2b2b28, #f1f0ea);
    --muted: light-dark(#6f6e68, #a3a29a); --button: light-dark(#2b2b28, #f1f0ea);
    --on-button: light-dark(#fcfbf8, #1a1a18); --dot: light-dark(#b8b6ae, #5c5b55);
  }
  :root[data-theme="light"] { color-scheme: light; }
  :root[data-theme="dark"] { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; min-height: 100dvh; display: grid; place-items: center;
    padding: 1.5rem; background: var(--bg); color: var(--text);
    font: 100%/1.5 -apple-system, BlinkMacSystemFont, system-ui, "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  main {
    width: 100%; max-width: 34rem; padding: 2.5rem; background: var(--card);
    border: 1px solid var(--line); border-radius: 1.5rem;
  }
  .label {
    display: flex; align-items: center; gap: 0.5rem; margin: 0 0 1.5rem;
    font: 0.8125rem/1 ui-monospace, "SF Mono", Menlo, monospace; letter-spacing: 0.02em; color: var(--muted);
  }
  .label::before { content: ""; width: 0.5rem; height: 0.5rem; border-radius: 50%; background: var(--dot); }
  h1 {
    margin: 0 0 0.75rem; font: 400 2.5rem/1.1 ui-serif, "New York", "Iowan Old Style", Georgia, serif;
    letter-spacing: -0.02em;
  }
  p { margin: 0; color: var(--muted); font-size: 1.0625rem; }
  hr { margin: 2rem 0; border: 0; border-top: 1px solid var(--line); }
  .actions { display: flex; flex-wrap: wrap; gap: 0.75rem; }
  a {
    display: inline-flex; align-items: center; gap: 0.5rem; padding: 0.8rem 1.25rem;
    border-radius: 0.75rem; font-weight: 500; text-decoration: none;
  }
  .primary { background: var(--button); color: var(--on-button); }
  .secondary { border: 1px solid var(--line); color: var(--text); }
  a:active { transform: scale(0.97); }
  a:focus-visible { outline: 2px solid var(--text); outline-offset: 2px; }
  @media (max-width: 30rem) { main { padding: 1.75rem; } h1 { font-size: 2rem; } }
</style>
</head>
<body>
<main>
  <p class="label">atlas · offline</p>
  <h1>Atlas is offline right now</h1>
  <p>It runs on my own computer, which is switched off at the moment. Try again in a little while.</p>
  <hr>
  <div class="actions">
    <a class="primary" href="">Try again <span aria-hidden="true">&#8635;</span></a>
    <a class="secondary" href="https://github.com/Purushottamnardewad/atlas">Code on GitHub <span aria-hidden="true">&#8599;</span></a>
    <a class="secondary" href="/">Back to the site</a>
  </div>
</main>
</body>
</html>
`;
