// Everything the UI knows about the HTTP API: the shapes it sends back and
// the calls that fetch them. The shapes mirror src/atlas/api/schemas.py.

import { EventParser } from "./sse";

export interface Repo {
  name: string;
  commit: string | null;
  files: number;
  symbols: number;
  // models every chunk has a vector from. empty means keyword search only
  embedded_with: string[];
  // the folder it was indexed from, and whether Atlas cloned it there
  root_path: string;
  cloned: boolean;
}

// adding or refreshing a repo, which runs on the server in the background
export interface Job {
  id: string;
  action: "add" | "refresh";
  repo: string;
  source: string;
  embed: boolean;
  state: "running" | "done" | "failed" | "cancelled";
  stage: "starting" | "cloning" | "updating" | "indexing" | "embedding";
  done: number;
  total: number;
  detail: string;
  files: number | null;
  symbols: number | null;
  started: number;
  finished: number | null;
  stopping: boolean;
}

export type RepoOrigin = { path: string } | { url: string };

export interface Sym {
  kind: string;
  qualified_name: string;
  path: string;
  start_line: number;
  end_line: number;
  signature?: string | null;
}

export interface SearchHit extends Sym {
  score: number;
  in_tests: boolean;
}

export interface SearchResult {
  question: string;
  retriever: string;
  hits: SearchHit[];
}

export interface Dependent {
  symbol: Sym;
  distance: number;
  confidence: string;
  relation: string;
  path: string;
  line: number;
  via: string;
  in_tests: boolean;
}

export interface Impact {
  target: Sym;
  depth: number;
  min_confidence: string;
  dependents: Dependent[];
  direct: number;
  files: number;
  in_tests: number;
}

export interface SourceLine {
  number: number;
  text: string;
}

export interface Source {
  path: string;
  start_line: number;
  end_line: number;
  line_count: number;
  lines: SourceLine[];
}

export interface Citation {
  path: string;
  start_line: number;
  end_line: number;
  status: string;
  symbols: string[];
}

export interface Statement {
  text: string;
  citations: Citation[];
  unsupported: string[];
}

export interface Excerpt {
  path: string;
  start_line: number;
  end_line: number;
  kind: string;
  qualified_name: string;
}

export interface Usage {
  model: string | null;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
}

// what the server allows, from /limits. a public demo limits questions
export interface Limits {
  demo: boolean;
  manage_repos: boolean;
  asks_left_hour: number | null;
  asks_left_today: number | null;
  budget_reached: boolean;
  max_question: number | null;
  // whether repositories can be added at all, and from a folder on the server
  add_repos: boolean;
  add_paths: boolean;
  // demo only: public GitHub repos the visitor may still add today, how long one stays and how big
  adds_left_today: number | null;
  repo_hours: number | null;
  max_repo_mb: number | null;
  // demo with Turnstile on: the public key to get a token with
  turnstile_site_key?: string | null;
}

export interface Answer {
  question: string;
  mode: string;
  status: "answered" | "abstained";
  reason: string | null;
  detail: string;
  statements: Statement[];
  dropped: number;
  repaired: boolean;
  excerpts: Excerpt[];
  // names of the excerpts the search did not find, fetched because the first draft asked
  fetched: string[];
  similarity: number | null;
  target: Sym | null;
  dependents: Dependent[];
  candidates: Sym[];
  usage: Usage;
  // a demo answer kept from when somebody asked the same before. no model call this time
  saved?: boolean;
}

export type Mode = "auto" | "search" | "impact";

export interface Checked {
  attempt: number;
  statements: number;
  citations: number;
  failed_citations: number;
  flagged_statements: number;
  passed: boolean;
}

export type AskEvent =
  | { type: "routed"; mode: string; target: Sym | null }
  | { type: "retrieved"; excerpts: Excerpt[]; similarity: number | null; dependents: number }
  | { type: "writing"; attempt: number; model: string | null }
  | { type: "fetched"; symbols: string[] }
  | ({ type: "checked" } & Checked)
  | { type: "answer"; answer: Answer }
  | { type: "error"; detail: string };

// a place in the indexed code: what a citation, a search hit or a dependent points at
export interface Place {
  path: string;
  start: number;
  end: number;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    // an ambiguous symbol comes back with the symbols it could have meant
    readonly candidates: Sym[] = [],
  ) {
    super(message);
  }
}

// the API sits where the page was served from: under /atlas when the page was
// built for that path. set VITE_API_BASE when the API is somewhere else
const BASE = (import.meta.env.VITE_API_BASE ?? import.meta.env.BASE_URL).replace(/\/$/, "");

function url(path: string, params: Record<string, string | number | undefined> = {}): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) query.set(key, String(value));
  }
  const text = query.toString();
  return `${BASE}${path}${text ? `?${text}` : ""}`;
}

async function failure(response: Response): Promise<ApiError> {
  let detail = `the server answered ${response.status}`;
  let candidates: Sym[] = [];
  try {
    const body = await response.json();
    if (typeof body.detail === "string") detail = body.detail;
    // FastAPI reports a bad parameter as a list of problems
    else if (Array.isArray(body.detail) && body.detail[0]?.msg) detail = body.detail[0].msg;
    if (Array.isArray(body.candidates)) candidates = body.candidates;
  } catch {
    // not JSON, so there is nothing better to say than the status
  }
  return new ApiError(detail, response.status, candidates);
}

async function request(input: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("could not reach the Atlas server. Is `atlas serve` running?", 0);
  }
  if (!response.ok) throw await failure(response);
  return response;
}

async function get<T>(input: string, signal?: AbortSignal): Promise<T> {
  return (await request(input, { signal })).json();
}

const repoPath = (repo: string) => `/repos/${encodeURIComponent(repo)}`;

export const listRepos = (signal?: AbortSignal) => get<Repo[]>(url("/repos"), signal);
export const getLimits = (signal?: AbortSignal) => get<Limits>(url("/limits"), signal);

// the header that carries a Turnstile token, when the server asks for one
const withToken = (token?: string): Record<string, string> => (token ? { "X-Turnstile-Token": token } : {});

async function send<T>(method: "POST" | "DELETE", path: string, body?: unknown, token?: string): Promise<T> {
  const response = await request(url(path), {
    method,
    // the server only takes changes as JSON, which another site cannot send here
    headers: body === undefined ? undefined : { "Content-Type": "application/json", ...withToken(token) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return response.status === 204 ? (undefined as T) : response.json();
}

export const addRepo = (origin: RepoOrigin, name: string, embed: boolean, token?: string) =>
  send<Job>("POST", "/repos", { ...origin, name: name.trim() || null, embed }, token);
export const refreshRepo = (repo: string, embed = true) =>
  send<Job>("POST", `${repoPath(repo)}/refresh`, { embed });
export const removeRepo = (repo: string) => send<void>("DELETE", repoPath(repo));
export const listJobs = (signal?: AbortSignal) => get<Job[]>(url("/jobs"), signal);
export const getJob = (id: string, signal?: AbortSignal) =>
  get<Job>(url(`/jobs/${encodeURIComponent(id)}`), signal);
export const stopJob = (id: string) => send<Job>("DELETE", `/jobs/${encodeURIComponent(id)}`);

export const search = (repo: string, q: string, retriever: string, signal?: AbortSignal) =>
  get<SearchResult>(url(`${repoPath(repo)}/search`, { q, retriever, k: 15 }), signal);

export const findSymbols = (repo: string, q: string, signal?: AbortSignal) =>
  get<Sym[]>(url(`${repoPath(repo)}/symbols`, { q, limit: 8 }), signal);

export const impact = (repo: string, symbol: string, depth: number, signal?: AbortSignal) =>
  get<Impact>(url(`${repoPath(repo)}/impact`, { symbol, depth }), signal);

export const source = (repo: string, path: string, start: number, end: number, signal?: AbortSignal) =>
  get<Source>(url(`${repoPath(repo)}/source`, { path, start, end }), signal);

// the retriever a repo can be searched with: vectors when it has them
export const retrieverFor = (repo: Repo) => (repo.embedded_with.length ? "hybrid" : "keyword");

/**
 * Ask a question and hear about each stage as it happens. Resolves once the
 * stream ends; the last event is always `answer` or `error`.
 */
export async function ask(
  repo: string,
  question: string,
  mode: Mode,
  retriever: string,
  onEvent: (event: AskEvent) => void,
  signal?: AbortSignal,
  token?: string,
  // only a kept answer, as for a shared link. the server asks no model and says 404 instead
  keptOnly = false,
): Promise<void> {
  const params = { retriever, kept_only: keptOnly ? "true" : undefined };
  const response = await request(url(`${repoPath(repo)}/ask/stream`, params), {
    method: "POST",
    headers: { "Content-Type": "application/json", ...withToken(token) },
    body: JSON.stringify({ question, mode }),
    signal,
  });
  if (!response.body) throw new ApiError("the server sent an empty reply", response.status);

  let finished = false;
  const parser = new EventParser(({ event, data }) => {
    const body = JSON.parse(data);
    if (event === "answer") onEvent({ type: "answer", answer: body });
    else if (
      event === "routed" ||
      event === "retrieved" ||
      event === "writing" ||
      event === "fetched" ||
      event === "checked" ||
      event === "error"
    )
      onEvent({ type: event, ...body });
    // anything else is a stage this UI does not know yet. skip it
    if (event === "answer" || event === "error") finished = true;
  });

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parser.feed(value);
  }
  if (!finished) onEvent({ type: "error", detail: "the connection closed before the answer arrived" });
}
