// node --test, with a stand-in for fetch. No Cloudflare account needed.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import worker from "./worker.js";

const env = { ORIGIN: "https://atlas-origin.example.com", PROXY_SECRET: "s3cret" };
const real = globalThis.fetch;
let sent = [];

function origin(reply = () => new Response("ok")) {
  sent = [];
  globalThis.fetch = async (url, init) => {
    sent.push({ url: String(url), ...init });
    return reply(url, init);
  };
}

afterEach(() => {
  globalThis.fetch = real;
});

const visit = (path, init = {}) =>
  worker.fetch(new Request(`https://example.com${path}`, init), env);

test("passes the path and query on to the server, with the secret and the visitor", async () => {
  origin();
  const reply = await visit("/atlas/repos/django/search?q=tax", {
    headers: { "CF-Connecting-IP": "203.0.113.9", Accept: "application/json" },
  });

  assert.equal(await reply.text(), "ok");
  assert.equal(sent[0].url, "https://atlas-origin.example.com/atlas/repos/django/search?q=tax");
  assert.equal(sent[0].method, "GET");
  assert.equal(sent[0].redirect, "manual");
  assert.equal(sent[0].headers.get("X-Atlas-Proxy"), "s3cret");
  assert.equal(sent[0].headers.get("X-Atlas-Visitor"), "203.0.113.9");
  assert.equal(sent[0].headers.get("Accept"), "application/json");
});

test("throws away a secret or visitor the browser made up", async () => {
  origin();
  await visit("/atlas/repos", {
    headers: {
      "X-Atlas-Proxy": "guess",
      "X-Atlas-Visitor": "1.2.3.4",
      "CF-Connecting-IP": "203.0.113.9",
    },
  });

  assert.equal(sent[0].headers.get("X-Atlas-Proxy"), "s3cret");
  assert.equal(sent[0].headers.get("X-Atlas-Visitor"), "203.0.113.9");
});

test("a visitor Cloudflare did not name is not made up either", async () => {
  origin();
  await visit("/atlas/repos", { headers: { "X-Atlas-Visitor": "1.2.3.4" } });

  assert.equal(sent[0].headers.get("X-Atlas-Visitor"), null);
});

test("sends a question's body and hands back the stream as it is", async () => {
  origin(() => new Response("event: answer\ndata: {}\n\n", { headers: { "Content-Type": "text/event-stream" } }));
  const reply = await visit("/atlas/repos/django/ask/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question: "where?" }),
  });

  assert.equal(sent[0].method, "POST");
  assert.equal(await new Response(sent[0].body).text(), '{"question":"where?"}');
  assert.equal(reply.headers.get("Content-Type"), "text/event-stream");
  assert.match(await reply.text(), /event: answer/);
});

test("the redirect from /atlas to /atlas/ reaches the browser", async () => {
  origin(() => new Response(null, { status: 308, headers: { Location: "/atlas/" } }));
  const reply = await visit("/atlas");

  assert.equal(sent[0].url, "https://atlas-origin.example.com/atlas");
  assert.equal(reply.status, 308);
  assert.equal(reply.headers.get("Location"), "/atlas/");
});

test("nothing outside /atlas is passed on", async () => {
  origin();
  for (const path of ["/", "/atlasx", "/projects/atlas"]) {
    const reply = await visit(path);
    assert.equal(reply.status, 404);
  }
  assert.equal(sent.length, 0);
});

test("says so when the server cannot be reached or nothing is set", async () => {
  origin(() => {
    throw new TypeError("network");
  });
  const down = await visit("/atlas/repos");
  assert.equal(down.status, 503);
  assert.match((await down.json()).detail, /offline/);

  const unset = await worker.fetch(new Request("https://example.com/atlas/"), {});
  assert.equal(unset.status, 503);
});

test("a visitor gets a page when the tunnel is down, the page's own requests get JSON", async () => {
  // what Cloudflare sends back when no tunnel is connected
  origin(() => new Response("<html>error 1033</html>", { status: 530, headers: { "Content-Type": "text/html" } }));

  const page = await visit("/atlas/", { headers: { Accept: "text/html,application/xhtml+xml" } });
  assert.equal(page.status, 503);
  assert.equal(page.headers.get("Content-Type"), "text/html; charset=utf-8");
  assert.equal(page.headers.get("Cache-Control"), "no-store");
  assert.match(await page.text(), /Atlas is offline right now/);

  const api = await visit("/atlas/repos", { headers: { Accept: "application/json" } });
  assert.equal(api.status, 503);
  assert.match((await api.json()).detail, /offline/);
});

test("the server's own errors are passed on, not taken for it being down", async () => {
  const problem = JSON.stringify({ detail: "the Claude API is overloaded" });
  origin(() => new Response(problem, { status: 502, headers: { "Content-Type": "application/json" } }));

  const reply = await visit("/atlas/repos/django/ask", { method: "POST", body: "{}" });
  assert.equal(reply.status, 502);
  assert.equal(await reply.text(), problem);
});

test("Cloudflare's own JSON error counts as down", async () => {
  const cloudflare = JSON.stringify({ title: "Error 502: Bad gateway", status: 502, cloudflare_error: true });
  origin(() => new Response(cloudflare, { status: 502, headers: { "Content-Type": "application/json" } }));

  const reply = await visit("/atlas/repos", { headers: { Accept: "application/json" } });
  assert.equal(reply.status, 503);
  assert.match((await reply.json()).detail, /offline/);
});
