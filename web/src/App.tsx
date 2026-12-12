import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { flushSync } from "react-dom";
import {
  ApiError,
  getJob,
  getLimits,
  listJobs,
  listRepos,
  type Job,
  type Limits,
  type Place,
  type Repo,
} from "./api";
import { AskView } from "./components/AskView";
import { ImpactView } from "./components/ImpactView";
import { Logo } from "./components/Logo";
import { RepoSheet } from "./components/RepoSheet";
import { SearchView } from "./components/SearchView";
import { SourcePanel } from "./components/SourcePanel";
import { ThemeSwitch } from "./components/ThemeSwitch";
import { count } from "./format";
import { forgetShared, readShared } from "./share";

const TABS = [
  { id: "ask", label: "Ask" },
  { id: "search", label: "Search" },
  { id: "impact", label: "Dependents" },
] as const;
type Tab = (typeof TABS)[number]["id"];

const REMEMBERED = "atlas.repo";
// where Atlas itself lives
const SOURCE = "https://github.com/Purushottamnardewad/atlas";
// how often a running job is looked at, in milliseconds
const POLL = 700;

export function App() {
  const [repos, setRepos] = useState<Repo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  // a link to one answer picks its repo and is read once
  const [shared, setShared] = useState(() => readShared());
  const [chosen, setChosen] = useState<string | null>(() => shared?.repo ?? localStorage.getItem(REMEMBERED));
  const [tab, setTab] = useState<Tab>("ask");
  const [place, setPlace] = useState<Place | null>(null);
  const [managing, setManaging] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [limits, setLimits] = useState<Limits | null>(null);
  // an older server has no /limits and lets repositories be managed
  const canAdd = limits?.add_repos ?? true;

  function readLimits(signal?: AbortSignal) {
    getLimits(signal)
      .then(setLimits)
      .catch(() => {
        // nothing to show. questions go ahead and the server says if one is refused
      });
  }

  function reload(signal?: AbortSignal) {
    listRepos(signal)
      .then((list) => {
        setRepos(list);
        setError(null);
      })
      .catch((e) => {
        if (e instanceof ApiError) setError(e.message);
      });
  }

  useEffect(() => {
    forgetShared();
    const stop = new AbortController();
    reload(stop.signal);
    readLimits(stop.signal);
    // a repo may be being added from before this page was loaded
    listJobs(stop.signal)
      .then((list) => setJob(list[0] ?? null))
      .catch(() => {
        // an older server has no jobs. nothing to show
      });
    return () => stop.abort();
  }, []);

  // follow a running job. the repo list changes when indexing lands and again
  // when the vectors are done, so it is read again at each change of stage
  useEffect(() => {
    if (job?.state !== "running") return;
    const timer = window.setTimeout(() => {
      getJob(job.id)
        .then((next) => {
          if (next.stage !== job.stage || next.state !== job.state) reload();
          setJob(next);
        })
        .catch(() => setJob({ ...job }));
    }, POLL);
    return () => window.clearTimeout(timer);
  }, [job]);

  // the sheet gives the keyboard back to whatever opened it
  const sheetOpener = useRef<HTMLElement | null>(null);
  function manage(open: boolean) {
    if (open && document.activeElement instanceof HTMLElement) sheetOpener.current = document.activeElement;
    setManaging(open);
    if (!open) window.setTimeout(() => sheetOpener.current?.focus({ preventScroll: true }));
  }

  const repo = repos?.find((r) => r.name === chosen) ?? repos?.[0] ?? null;

  // a link to a repo this site does not have opens nothing
  useEffect(() => {
    if (shared && repos && !repos.some((r) => r.name === shared.repo)) setShared(null);
  }, [shared, repos]);

  // what was clicked to open the source panel, so the keyboard can go back to it
  const opener = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (place) return;
    const from = opener.current;
    opener.current = null;
    // only when closing left the focus nowhere, as the close button does
    if (from?.isConnected && document.activeElement === document.body) from.focus({ preventScroll: true });
  }, [place]);

  // The source panel slides in and out, and the column moves aside for it,
  // where the browser can animate between two layouts. Elsewhere it just changes.
  function show(next: Place | null) {
    if (next && document.activeElement instanceof HTMLElement) opener.current = document.activeElement;
    const moves = (place === null) !== (next === null);
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (!moves || still || !document.startViewTransition) {
      setPlace(next);
      return;
    }
    document.startViewTransition(() => flushSync(() => setPlace(next)));
  }

  function choose(name: string) {
    localStorage.setItem(REMEMBERED, name);
    setChosen(name);
    // the lines on show belong to the repo we are leaving
    show(null);
  }

  // arrow keys move along the tabs, as in any segmented control
  function step(event: KeyboardEvent<HTMLElement>) {
    const at = TABS.findIndex((t) => t.id === tab);
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: TABS.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = (to + TABS.length) % TABS.length;
    const chosen = TABS[next];
    if (!chosen) return;
    setTab(chosen.id);
    event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]')[next]?.focus();
  }

  const working = job?.state === "running" ? job : null;

  return (
    <>
      <div className={place ? "page with-source" : "page"} inert={managing || undefined}>
        <main>
          <header className="top">
            <h1>
              <Logo />
              Atlas
            </h1>
            {repos && repos.length > 0 && repo && (
              <div className="repo">
                <select value={repo.name} onChange={(e) => choose(e.target.value)} aria-label="Repository">
                  {repos.map((r) => (
                    <option key={r.name} value={r.name}>
                      {r.name}
                    </option>
                  ))}
                </select>
                {canAdd && (
                  <button
                    type="button"
                    className="quiet glyph"
                    onClick={() => manage(true)}
                    aria-label="Add or manage repositories"
                    title="Add or manage repositories"
                  >
                    <svg viewBox="0 0 12 12" aria-hidden="true">
                      <path d="M6 1.5v9M1.5 6h9" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
                    </svg>
                  </button>
                )}
                {working ? (
                  <button type="button" className="quiet job-chip" onClick={() => manage(true)}>
                    {working.action === "add" ? "Adding" : "Refreshing"} {working.repo}
                    {working.stage === "embedding" && working.total > 0
                      ? ` · ${Math.floor((100 * working.done) / working.total)}%`
                      : "…"}
                  </button>
                ) : (
                  <span className="muted small">
                    {count(repo.files, "file")}, {count(repo.symbols, "symbol")}
                    {repo.commit && ` at ${repo.commit.slice(0, 8)}`}
                    {!repo.embedded_with.length && ", keyword search only"}
                  </span>
                )}
              </div>
            )}
            <div className="top-end">
              <a className="source-link" href={SOURCE} target="_blank" rel="noreferrer" aria-label="Source on GitHub" title="Source on GitHub">
                <svg viewBox="0 0 16 16" aria-hidden="true">
                  <path
                    fill="currentColor"
                    d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"
                  />
                </svg>
              </a>
              <ThemeSwitch />
            </div>
          </header>
          <p className="intro">Ask about a codebase you didn't write. Every file:line is checked against the source.</p>

          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          {repos && !repos.length && (
            <div className="empty">
              <h2>Nothing is indexed yet</h2>
              {canAdd ? (
                <>
                  <p className="muted">
                    {limits?.add_paths === false
                      ? "Add a public GitHub repository to get started."
                      : "Add a git repository to get started. Use a folder on this Mac or a git URL."}
                  </p>
                  <button type="button" className="primary" onClick={() => manage(true)}>
                    {working ? `Adding ${working.repo}…` : "Add a repository"}
                  </button>
                </>
              ) : (
                <p className="muted">No repositories are set up on this server yet.</p>
              )}
            </div>
          )}
          {!repos && !error && <p className="muted">Loading…</p>}

          {repo && (
            <>
              <nav
                className="tabs"
                role="tablist"
                onKeyDown={step}
                style={{ "--count": TABS.length, "--at": TABS.findIndex((t) => t.id === tab) } as CSSProperties}
              >
                <span className="thumb" aria-hidden="true" />
                {TABS.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    role="tab"
                    aria-selected={tab === t.id}
                    tabIndex={tab === t.id ? 0 : -1}
                    className={tab === t.id ? "tab on" : "tab"}
                    onClick={() => setTab(t.id)}
                  >
                    {t.label}
                  </button>
                ))}
              </nav>
              {/* all three stay mounted so switching tabs does not throw away a paid answer */}
              <section hidden={tab !== "ask"}>
                <AskView
                  repo={repo}
                  onOpen={show}
                  limits={limits}
                  onAsked={() => readLimits()}
                  shared={shared?.repo === repo.name ? shared : null}
                  onShared={() => setShared(null)}
                />
              </section>
              <section hidden={tab !== "search"}>
                <SearchView repo={repo} onOpen={show} />
              </section>
              <section hidden={tab !== "impact"}>
                <ImpactView repo={repo} onOpen={show} />
              </section>
            </>
          )}
        </main>
        {repo && place && <SourcePanel repo={repo.name} place={place} onClose={() => show(null)} />}
      </div>
      {managing && canAdd && (
        <RepoSheet
          repos={repos ?? []}
          job={job}
          limits={limits}
          onJob={(next) => {
            setJob(next);
            // a repo somebody else added is ready at once, with no job to follow
            if (next.state !== "running") reload();
            readLimits();
          }}
          onChanged={() => reload()}
          onChoose={(name) => {
            choose(name);
            manage(false);
          }}
          onClose={() => manage(false)}
        />
      )}
    </>
  );
}
