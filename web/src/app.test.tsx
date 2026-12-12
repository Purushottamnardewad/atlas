// The page end to end, against a pretend server.

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Answer, Job, Limits, Repo } from "./api";
import { App } from "./App";
import { readShared } from "./share";

const repo: Repo = {
  name: "django",
  commit: "abcdef1234",
  files: 2846,
  symbols: 40000,
  embedded_with: ["m"],
  root_path: "/code/django",
  cloned: false,
};

const answer: Answer = {
  question: "Where is the session cookie set?",
  mode: "search",
  status: "answered",
  reason: null,
  detail: "How the cookie is signed.",
  statements: [
    {
      text: "`process_response` sets the cookie with `set_cookie`.",
      citations: [
        { path: "django/contrib/sessions/middleware.py", start_line: 60, end_line: 71, status: "ok", symbols: [] },
      ],
      unsupported: [],
    },
    {
      text: "The name comes from `SESSION_COOKIE_NAME`.",
      citations: [
        { path: "django/contrib/sessions/middleware.py", start_line: 18, end_line: 18, status: "ok", symbols: [] },
      ],
      unsupported: ["SESSION_COOKIE_NAME"],
    },
  ],
  dropped: 1,
  repaired: true,
  excerpts: [],
  fetched: [],
  similarity: 0.82,
  target: null,
  dependents: [],
  candidates: [],
  usage: { model: "claude-opus-5-5", calls: 2, input_tokens: 9000, output_tokens: 700, cost_usd: 0.05 },
};

const local: Limits = {
  demo: false,
  manage_repos: true,
  asks_left_hour: null,
  asks_left_today: null,
  budget_reached: false,
  max_question: null,
  add_repos: true,
  add_paths: true,
  adds_left_today: null,
  repo_hours: null,
  max_repo_mb: null,
};

const demo: Limits = {
  ...local,
  demo: true,
  manage_repos: false,
  add_paths: false,
  asks_left_hour: 3,
  asks_left_today: 15,
  max_question: 300,
  adds_left_today: 2,
  repo_hours: 24,
  max_repo_mb: 50,
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const events = (...list: [string, unknown][]) =>
  new Response(list.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""), {
    headers: { "Content-Type": "text/event-stream" },
  });

type Route = (url: URL, init?: RequestInit) => Response | undefined;

// each test says what the server answers; anything else is a mistake in the page
function serve(...routes: Route[]) {
  return serveRepos(() => [repo], ...routes);
}

// the same, with the repo list read fresh each time it is asked for
function serveRepos(repos: () => Repo[], ...routes: Route[]) {
  const calls: { url: URL; init?: RequestInit }[] = [];
  vi.stubGlobal("fetch", async (input: string, init?: RequestInit) => {
    const url = new URL(input, "http://atlas.test");
    calls.push({ url, init });
    const method = init?.method ?? "GET";
    if (url.pathname === "/repos" && method === "GET") return json(repos());
    for (const route of routes) {
      const response = route(url, init);
      if (response) return response;
    }
    // no job running unless a test says so
    if (url.pathname === "/jobs" && method === "GET") return json([]);
    // not a demo unless a test says so
    if (url.pathname === "/limits") return json(local);
    throw new Error(`the page asked for ${url.pathname}, which this test did not expect`);
  });
  return calls;
}

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

test("asks, shows the stages, and opens the cited lines", async () => {
  const user = userEvent.setup();
  const calls = serve(
    (url) =>
      url.pathname === "/repos/django/ask/stream"
        ? events(
            ["routed", { mode: "search", target: null }],
            ["retrieved", { excerpts: [{}, {}], similarity: 0.82, dependents: 0 }],
            ["writing", { attempt: 1, model: "claude-opus-5-5" }],
            ["checked", { attempt: 1, statements: 3, citations: 3, failed_citations: 1, flagged_statements: 0, passed: false }],
            ["writing", { attempt: 2, model: "claude-opus-5-5" }],
            ["checked", { attempt: 2, statements: 2, citations: 2, failed_citations: 0, flagged_statements: 1, passed: false }],
            ["answer", answer],
          )
        : undefined,
    (url) =>
      url.pathname === "/repos/django/source"
        ? json({
            path: "django/contrib/sessions/middleware.py",
            start_line: 59,
            end_line: 61,
            line_count: 80,
            lines: [
              { number: 59, text: "else:" },
              { number: 60, text: "    response.set_cookie(" },
              { number: 61, text: "        settings.SESSION_COOKIE_NAME," },
            ],
          })
        : undefined,
  );
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?");
  await user.click(screen.getByRole("button", { name: "Ask" }));

  const progress = await screen.findByLabelText("Progress");
  await screen.findByText(/sets the cookie with/);
  expect(within(progress).getByText(/Found 2 pieces of code/)).toBeTruthy();
  expect(within(progress).getByText(/1 citation did not hold/)).toBeTruthy();
  expect(within(progress).getByText(/is writing again/)).toBeTruthy();

  // the statement the checker was unsure about says so
  expect(screen.getByText(/Check this one: `SESSION_COOKIE_NAME`/)).toBeTruthy();
  expect(screen.getByText(/1 statement left out/)).toBeTruthy();
  expect(screen.getByText(/claude-opus-5-5 · 2 calls · 9,000 tokens in, 700 out · \$0.050/)).toBeTruthy();

  const sent = calls.find((c) => c.url.pathname.endsWith("/ask/stream"));
  expect(sent?.url.searchParams.get("retriever")).toBe("hybrid");
  expect(JSON.parse(String(sent?.init?.body))).toEqual({
    question: "Where is the session cookie set?",
    mode: "auto",
  });

  await user.click(screen.getByRole("button", { name: "django/contrib/sessions/middleware.py:60-71" }));
  const panel = await screen.findByLabelText("Source");
  expect(await within(panel).findByText("response.set_cookie(", { exact: false })).toBeTruthy();
  const asked = calls.find((c) => c.url.pathname.endsWith("/source"));
  expect(asked?.url.searchParams.get("start")).toBe("52");
  expect(asked?.url.searchParams.get("end")).toBe("79");
});

test("says why when there is no answer", async () => {
  const user = userEvent.setup();
  serve((url) =>
    url.pathname.endsWith("/ask/stream")
      ? events(
          ["routed", { mode: "search", target: null }],
          ["retrieved", { excerpts: [], similarity: 0.41, dependents: 0 }],
          [
            "answer",
            {
              ...answer,
              status: "abstained",
              reason: "no_match",
              detail: "",
              statements: [],
              dropped: 0,
              repaired: false,
              usage: { model: null, calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: null },
            },
          ],
        )
      : undefined,
  );
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "How do I use Kafka?{Enter}");
  expect(await screen.findByText("No answer")).toBeTruthy();
  expect(screen.getByText(/No model was asked/)).toBeTruthy();
  expect(screen.getByText("No model call was made.")).toBeTruthy();
});

test("shows the server's reason when a question cannot be started", async () => {
  const user = userEvent.setup();
  serve((url) =>
    url.pathname.endsWith("/ask/stream") ? json({ detail: "no Claude API key." }, 503) : undefined,
  );
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "anything{Enter}");
  expect((await screen.findByRole("alert")).textContent).toBe("no Claude API key.");
});

test("an ambiguous symbol offers the ones it could be", async () => {
  const user = userEvent.setup();
  const target = { kind: "method", qualified_name: "ListView.get_queryset", path: "a.py", start_line: 1, end_line: 9 };
  serve((url) => {
    if (!url.pathname.endsWith("/impact")) return undefined;
    if (url.searchParams.get("symbol") === "get_queryset")
      return json({ detail: "more than one", candidates: [target, { ...target, qualified_name: "Other.get_queryset" }] }, 409);
    return json({
      target,
      depth: 2,
      min_confidence: "medium",
      dependents: [
        {
          symbol: { ...target, qualified_name: "ArchiveView.get" },
          distance: 1,
          confidence: "high",
          relation: "calls",
          path: "b.py",
          line: 40,
          via: "ListView.get_queryset",
          in_tests: false,
        },
      ],
      direct: 1,
      files: 1,
      in_tests: 0,
    });
  });
  render(<App />);

  await user.click(await screen.findByRole("tab", { name: "Dependents" }));
  await user.type(screen.getByLabelText("Symbol"), "get_queryset{Enter}");
  await user.click(await screen.findByRole("button", { name: /ListView\.get_queryset/ }));

  expect(await screen.findByText("ArchiveView.get")).toBeTruthy();
  expect(screen.getByText(/1 dependent in 1 file/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "b.py:40" })).toBeTruthy();
});

const lines = (url: URL) =>
  url.pathname === "/repos/django/source"
    ? json({
        path: "django/contrib/sessions/middleware.py",
        start_line: 59,
        end_line: 60,
        line_count: 80,
        lines: [
          { number: 59, text: "else:" },
          { number: 60, text: "    response.set_cookie(" },
        ],
      })
    : undefined;

const answered = (url: URL) =>
  url.pathname.endsWith("/ask/stream") ? events(["answer", answer]) : undefined;

test("stop hangs up on a question that is still out", async () => {
  const user = userEvent.setup();
  let hungUp = false;
  serve((url, init) => {
    if (!url.pathname.endsWith("/ask/stream")) return undefined;
    // says two stages and then nothing, like a model that is still writing
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        const say = (name: string, data: unknown) =>
          controller.enqueue(new TextEncoder().encode(`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`));
        say("routed", { mode: "search", target: null });
        say("writing", { attempt: 1, model: "claude-opus-5-5" });
        init?.signal?.addEventListener("abort", () => {
          hungUp = true;
          controller.error(new DOMException("aborted", "AbortError"));
        });
      },
    });
    return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
  });
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  await screen.findByText(/claude-opus-5-5 is writing/);
  expect(screen.queryByRole("button", { name: "Ask" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Stop" }));

  expect(hungUp).toBe(true);
  expect(await screen.findByText(/^Stopped\./)).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  // and the question can be asked again
  expect(screen.getByRole("button", { name: "Ask" })).toBeTruthy();
});

test("escape closes the source panel and the path can be copied from it", async () => {
  const user = userEvent.setup();
  serve(answered, lines);
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  const link = await screen.findByRole("button", { name: "django/contrib/sessions/middleware.py:60-71" });
  await user.click(link);
  const panel = await screen.findByLabelText("Source");

  await user.click(within(panel).getByRole("button", { name: "Copy path and lines" }));
  expect(await navigator.clipboard.readText()).toBe("django/contrib/sessions/middleware.py:60-71");
  expect(await within(panel).findByRole("button", { name: "Copied" })).toBeTruthy();

  await user.keyboard("{Escape}");
  expect(screen.queryByLabelText("Source")).toBeNull();

  // closing with the button hands the keyboard back to the link that opened it
  await user.click(link);
  await user.click(within(await screen.findByLabelText("Source")).getByRole("button", { name: "Close source" }));
  expect(screen.queryByLabelText("Source")).toBeNull();
  expect(document.activeElement).toBe(link);
});

test("an answer copies as text with the lines it cites", async () => {
  const user = userEvent.setup();
  serve(answered);
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  await user.click(await screen.findByRole("button", { name: "Copy answer" }));

  expect(await navigator.clipboard.readText()).toBe(
    [
      "Where is the session cookie set?",
      "",
      "1. `process_response` sets the cookie with `set_cookie`.",
      "   django/contrib/sessions/middleware.py:60-71",
      "2. The name comes from `SESSION_COOKIE_NAME`.",
      "   django/contrib/sessions/middleware.py:18",
      "",
      "Not covered: How the cookie is signed.",
    ].join("\n"),
  );
  expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
});

test("arrow keys move along the tabs", async () => {
  const user = userEvent.setup();
  serve();
  render(<App />);

  const ask = await screen.findByRole("tab", { name: "Ask" });
  ask.focus();
  await user.keyboard("{ArrowRight}");
  const search = screen.getByRole("tab", { name: "Search" });
  expect(search.getAttribute("aria-selected")).toBe("true");
  expect(document.activeElement).toBe(search);

  await user.keyboard("{ArrowLeft}{ArrowLeft}");
  const last = screen.getByRole("tab", { name: "Dependents" });
  expect(last.getAttribute("aria-selected")).toBe("true");
  expect(document.activeElement).toBe(last);

  await user.keyboard("{Home}");
  expect(ask.getAttribute("aria-selected")).toBe("true");
});

test("a paid answer survives a reload, and earlier ones open without asking again", async () => {
  const user = userEvent.setup();
  const calls = serve((url) =>
    url.pathname.endsWith("/ask/stream")
      ? events(["answer", answer])
      : undefined,
  );
  const first = render(<App />);
  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  await screen.findByText(/sets the cookie with/);
  first.unmount();

  // as after a reload: the answer is back and nothing was asked
  render(<App />);
  expect(await screen.findByText(/sets the cookie with/)).toBeTruthy();
  expect(screen.getByText(/^Saved today, .*Showing it again is free\.$/)).toBeTruthy();
  expect(calls.filter((c) => c.url.pathname.endsWith("/ask/stream"))).toHaveLength(1);

  // the list holds it, marked as the one on screen
  await user.click(screen.getByText("Earlier questions (1)"));
  const row = screen.getByRole("button", { name: /Where is the session cookie set\?.*\$0\.050/ });
  expect(row.getAttribute("aria-current")).toBe("true");

  // opening it from the list puts its question back in the box
  await user.clear(screen.getByLabelText("Question"));
  await user.click(row);
  expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("Where is the session cookie set?");
  expect(calls.filter((c) => c.url.pathname.endsWith("/ask/stream"))).toHaveLength(1);

  await user.click(screen.getByText("Earlier questions (1)"));
  await user.click(screen.getByRole("button", { name: "Clear history" }));
  expect(screen.queryByText(/Earlier questions/)).toBeNull();
});

test("an answer saved before a re-index says its lines may have moved", async () => {
  localStorage.setItem(
    "atlas.history",
    JSON.stringify([{ id: "1", repo: "django", commit: "0ldc0mm1t", at: Date.UTC(2026, 0, 2, 12), answer }]),
  );
  serve();
  render(<App />);

  expect(await screen.findByText(/sets the cookie with/)).toBeTruthy();
  expect(screen.getByText(/indexed again since then\. Cited lines may have moved/)).toBeTruthy();
  expect(screen.getByText(/^Saved Jan 2, /)).toBeTruthy();
});

const job = (over: Partial<Job>): Job => ({
  id: "j1",
  action: "add",
  repo: "hono",
  source: "/code/hono",
  embed: true,
  state: "running",
  stage: "indexing",
  done: 0,
  total: 0,
  detail: "",
  files: null,
  symbols: null,
  started: 1,
  finished: null,
  stopping: false,
  ...over,
});

const hono: Repo = { ...repo, name: "hono", files: 356, symbols: 2544, embedded_with: [], root_path: "/code/hono" };

test("adds a folder, follows the job, and opens the new repo", async () => {
  const user = userEvent.setup();
  let list = [repo];
  // what the job says at each look, the last one repeated
  const looks = [
    job({ stage: "embedding", files: 356, symbols: 2544, done: 1200, total: 3259 }),
    job({ state: "done", stage: "embedding", files: 356, symbols: 2544, done: 3259, total: 3259, finished: 2 }),
  ];
  const calls = serveRepos(
    () => list,
    (url, init) => {
      if (url.pathname === "/repos" && init?.method === "POST") return json(job({}), 202);
      if (url.pathname === "/jobs/j1") {
        const next = looks.length > 1 ? looks.shift()! : looks[0]!;
        if (next.files) list = [repo, { ...hono, embedded_with: next.state === "done" ? ["m"] : [] }];
        return json(next);
      }
      return undefined;
    },
  );
  render(<App />);

  await user.click(await screen.findByRole("button", { name: "Add or manage repositories" }));
  const sheet = screen.getByRole("dialog", { name: "Repositories" });
  await user.type(within(sheet).getByLabelText("Folder path"), "/code/hono");
  await user.click(within(sheet).getByRole("button", { name: "Add" }));

  const sent = calls.find((c) => c.url.pathname === "/repos" && c.init?.method === "POST");
  expect(JSON.parse(String(sent?.init?.body))).toEqual({ path: "/code/hono", name: null, embed: true });
  expect(new Headers(sent?.init?.headers).get("content-type")).toBe("application/json");

  expect(await within(sheet).findByText(/Building smart search: 1,200 of 3,259/, {}, { timeout: 4000 })).toBeTruthy();
  expect(within(sheet).getByText("Indexed 356 files, 2,544 symbols")).toBeTruthy();
  expect(await within(sheet).findByText("Added hono", {}, { timeout: 4000 })).toBeTruthy();
  expect(within(sheet).getByText("Smart search is ready")).toBeTruthy();

  await user.click(within(sheet).getByRole("button", { name: "Open hono" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect((screen.getByLabelText("Repository") as HTMLSelectElement).value).toBe("hono");
  expect(screen.getByText(/356 files, 2,544 symbols/)).toBeTruthy();
});

test("a git URL goes as a URL, and a refusal says why", async () => {
  const user = userEvent.setup();
  serve((url, init) =>
    url.pathname === "/repos" && init?.method === "POST"
      ? json({ detail: "give an https:// or ssh address, like https://github.com/encode/httpx" }, 422)
      : undefined,
  );
  render(<App />);

  await user.click(await screen.findByRole("button", { name: "Add or manage repositories" }));
  const sheet = screen.getByRole("dialog", { name: "Repositories" });
  await user.click(within(sheet).getByRole("radio", { name: "Git URL" }));
  await user.type(within(sheet).getByLabelText("Git URL"), "file:///etc");
  await user.click(within(sheet).getByRole("button", { name: "Add" }));

  expect((await within(sheet).findByRole("alert")).textContent).toMatch(/https:\/\/ or ssh/);
});

test("removing asks first, says what happens to the folder, and hides a stale open button", async () => {
  const user = userEvent.setup();
  let list = [repo, hono];
  const calls = serveRepos(
    () => list,
    (url, init) => {
      // the last job added hono, so its card offers to open it until it is gone
      if (url.pathname === "/jobs") return json([job({ state: "done", files: 356, symbols: 2544, finished: 2 })]);
      if (url.pathname === "/repos/hono" && init?.method === "DELETE") {
        list = [repo];
        return new Response(null, { status: 204 });
      }
      return undefined;
    },
  );
  render(<App />);

  await user.click(await screen.findByRole("button", { name: "Add or manage repositories" }));
  const sheet = screen.getByRole("dialog", { name: "Repositories" });
  expect(await within(sheet).findByRole("button", { name: "Open hono" })).toBeTruthy();
  const row = within(sheet).getByText("hono", { selector: "strong" }).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Remove" }));
  expect(within(row).getByText(/Your folder stays as it is/)).toBeTruthy();
  expect(calls.some((c) => c.init?.method === "DELETE")).toBe(false);

  await user.click(within(within(row).getByRole("group")).getByRole("button", { name: "Remove" }));
  expect(calls.some((c) => c.url.pathname === "/repos/hono" && c.init?.method === "DELETE")).toBe(true);
  await waitFor(() => expect(within(sheet).queryByText("hono", { selector: "strong" })).toBeNull());
  expect(within(sheet).queryByRole("button", { name: "Open hono" })).toBeNull();
});

test("escape closes the sheet, and the page behind it is out of reach while it is open", async () => {
  const user = userEvent.setup();
  serve();
  render(<App />);

  const opener = await screen.findByRole("button", { name: "Add or manage repositories" });
  await user.click(opener);
  expect(document.querySelector(".page")?.hasAttribute("inert")).toBe(true);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.querySelector(".page")?.hasAttribute("inert")).toBe(false);
  await waitFor(() => expect(document.activeElement).toBe(opener));
});

test("with nothing indexed, the page offers to add a repository", async () => {
  const user = userEvent.setup();
  serveRepos(() => []);
  render(<App />);

  await user.click(await screen.findByRole("button", { name: "Add a repository" }));
  expect(screen.getByRole("dialog", { name: "Repositories" })).toBeTruthy();
});

test("in demo mode questions left are counted and kept answers are free", async () => {
  const user = userEvent.setup();
  let left = 3;
  serve(
    (url) => (url.pathname === "/limits" ? json({ ...demo, asks_left_hour: left }) : undefined),
    (url) => {
      if (url.pathname !== "/repos/django/ask/stream") return undefined;
      left -= 1;
      return events(["answer", { ...answer, saved: true }]);
    },
  );
  render(<App />);

  expect(await screen.findByText("3 questions left this hour. Questions asked before are free.")).toBeTruthy();
  expect(screen.getByLabelText("Question").getAttribute("maxlength")).toBe("300");

  await user.type(screen.getByLabelText("Question"), "Where is the session cookie set?");
  await user.click(screen.getByRole("button", { name: "Ask" }));

  expect(await screen.findByText(/Asked before, so this answer was kept. No model call was made./)).toBeTruthy();
  expect(await screen.findByText("2 questions left this hour. Questions asked before are free.")).toBeTruthy();
});

test("in demo mode a refused question says why", async () => {
  const user = userEvent.setup();
  serve(
    (url) => (url.pathname === "/limits" ? json({ ...demo, budget_reached: true }) : undefined),
    (url) =>
      url.pathname === "/repos/django/ask/stream"
        ? json({ detail: "The demo has used today's budget for questions." }, 429)
        : undefined,
  );
  render(<App />);

  expect(await screen.findByText(/Today's budget for questions is used up/)).toBeTruthy();
  await user.type(screen.getByLabelText("Question"), "Where is the session cookie set?");
  await user.click(screen.getByRole("button", { name: "Ask" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/used today's budget/);
});

test("in demo mode the sheet takes a GitHub link and nothing else", async () => {
  const user = userEvent.setup();
  const added: Job = {
    id: "j1",
    action: "add",
    repo: "acme-shop",
    source: "https://github.com/acme/shop.git",
    embed: true,
    state: "done",
    stage: "embedding",
    done: 0,
    total: 0,
    detail: "acme-shop was already added. It is ready to use.",
    files: 12,
    symbols: 80,
    started: 0,
    finished: 1,
    stopping: false,
  };
  const calls = serve(
    (url) => (url.pathname === "/limits" ? json(demo) : undefined),
    (url, init) => (url.pathname === "/repos" && init?.method === "POST" ? json(added, 202) : undefined),
  );
  render(<App />);

  await user.click(await screen.findByRole("button", { name: "Add or manage repositories" }));
  const sheet = await screen.findByRole("dialog");
  expect(within(sheet).queryByRole("radio")).toBeNull();
  expect(within(sheet).queryByLabelText("Name")).toBeNull();
  expect(within(sheet).queryByRole("button", { name: "Remove" })).toBeNull();
  expect(within(sheet).getByText(/removed after 24 hours.*up to 50 MB.*2 more today/i)).toBeTruthy();

  await user.type(within(sheet).getByLabelText("GitHub link"), "https://github.com/acme/shop");
  await user.click(within(sheet).getByRole("button", { name: "Add" }));

  expect(await within(sheet).findByText(/already added/)).toBeTruthy();
  const sent = calls.find((c) => c.url.pathname === "/repos" && c.init?.method === "POST");
  expect(JSON.parse(String(sent?.init?.body))).toMatchObject({ url: "https://github.com/acme/shop" });
});

test("with Turnstile on, a question carries a fresh token", async () => {
  const user = userEvent.setup();
  // Cloudflare's script, already loaded: every run hands out a new token
  let issued = 0;
  let onToken: (token: string) => void = () => {};
  vi.stubGlobal("turnstile", {
    render: (_box: HTMLElement, options: { callback: (token: string) => void }) => {
      onToken = options.callback;
      return "w1";
    },
    reset: () => {},
    execute: () => onToken(`token-${++issued}`),
  });
  const calls = serve(answered, (url) =>
    url.pathname === "/limits" ? json({ ...demo, turnstile_site_key: "site-key" }) : undefined,
  );
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  await screen.findByText(/sets the cookie/);
  await user.type(screen.getByLabelText("Question"), "What depends on get_user_model?{Enter}");
  await waitFor(() => expect(calls.filter((c) => c.url.pathname.endsWith("/ask/stream"))).toHaveLength(2));

  const tokens = calls
    .filter((c) => c.url.pathname.endsWith("/ask/stream"))
    .map((c) => new Headers(c.init?.headers).get("X-Turnstile-Token"));
  expect(tokens).toEqual(["token-1", "token-2"]);
});

test("without Turnstile no token is sent", async () => {
  const user = userEvent.setup();
  const calls = serve(answered);
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  await screen.findByText(/sets the cookie/);

  const sent = calls.find((c) => c.url.pathname.endsWith("/ask/stream"));
  expect(new Headers(sent?.init?.headers).get("X-Turnstile-Token")).toBeNull();
});

const streams = (calls: { url: URL; init?: RequestInit }[]) => calls.filter((c) => c.url.pathname.endsWith("/ask/stream"));

test("a shared link shows the kept answer without asking anew, then leaves the address", async () => {
  window.history.replaceState(null, "", "/?repo=django&q=Where+is+the+session+cookie+set%3F");
  const calls = serve((url) =>
    url.pathname.endsWith("/ask/stream") ? events(["answer", { ...answer, saved: true }]) : undefined,
  );
  render(<App />);

  await screen.findByText(/sets the cookie/);
  const sent = streams(calls);
  expect(sent).toHaveLength(1);
  expect(sent[0]?.url.searchParams.get("kept_only")).toBe("true");
  expect(new Headers(sent[0]?.init?.headers).get("X-Turnstile-Token")).toBeNull();
  expect(JSON.parse(String(sent[0]?.init?.body))).toEqual({ question: "Where is the session cookie set?", mode: "auto" });
  expect(window.location.search).toBe("");
});

test("a shared link to a question nobody has asked waits in the box", async () => {
  window.history.replaceState(null, "", "/?repo=django&q=How+are+signals+sent%3F&mode=search");
  const calls = serve((url) =>
    url.pathname.endsWith("/ask/stream") ? json({ detail: "nobody has asked this yet" }, 404) : undefined,
  );
  render(<App />);

  expect(await screen.findByText("Nobody has asked this yet. Press Ask to ask it.")).toBeTruthy();
  expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("How are signals sent?");
  expect((screen.getByLabelText(/Treat as/) as HTMLSelectElement).value).toBe("search");
  expect(streams(calls)).toHaveLength(1);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a shared link to a repo this site does not have opens nothing", async () => {
  window.history.replaceState(null, "", "/?repo=flask&q=Where+are+routes+matched%3F");
  const calls = serve();
  render(<App />);

  await screen.findByLabelText("Question");
  expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("");
  expect(streams(calls)).toHaveLength(0);
});

test("an answer copies as a link that opens it again", async () => {
  const user = userEvent.setup();
  serve(answered);
  render(<App />);

  await user.type(await screen.findByLabelText("Question"), "Where is the session cookie set?{Enter}");
  await user.click(await screen.findByRole("button", { name: "Copy link" }));

  const link = new URL(await navigator.clipboard.readText());
  expect(readShared(link.search)).toEqual({ repo: "django", question: "Where is the session cookie set?", mode: "auto" });
});

test("the page says what Atlas is and links to its source", async () => {
  serve();
  render(<App />);

  expect(await screen.findByText(/Every file:line is checked against the source/)).toBeTruthy();
  const link = screen.getByRole("link", { name: "Source on GitHub" });
  expect(link.getAttribute("href")).toBe("https://github.com/Purushottamnardewad/atlas");
  expect(link.getAttribute("rel")).toBe("noreferrer");
});
