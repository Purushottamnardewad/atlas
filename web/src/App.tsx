import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { flushSync } from "react-dom";
import { ApiError, listRepos, type Place, type Repo } from "./api";
import { AskView } from "./components/AskView";
import { ImpactView } from "./components/ImpactView";
import { Logo } from "./components/Logo";
import { SearchView } from "./components/SearchView";
import { SourcePanel } from "./components/SourcePanel";
import { count } from "./format";

const TABS = [
  { id: "ask", label: "Ask" },
  { id: "search", label: "Search" },
  { id: "impact", label: "Dependents" },
] as const;
type Tab = (typeof TABS)[number]["id"];

const REMEMBERED = "atlas.repo";

export function App() {
  const [repos, setRepos] = useState<Repo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(() => localStorage.getItem(REMEMBERED));
  const [tab, setTab] = useState<Tab>("ask");
  const [place, setPlace] = useState<Place | null>(null);

  useEffect(() => {
    const stop = new AbortController();
    listRepos(stop.signal)
      .then(setRepos)
      .catch((e) => {
        if (e instanceof ApiError) setError(e.message);
      });
    return () => stop.abort();
  }, []);

  const repo = repos?.find((r) => r.name === chosen) ?? repos?.[0] ?? null;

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

  return (
    <div className={place ? "page with-source" : "page"}>
      <main>
        <header className="top">
          <h1>
            <Logo />
            Atlas
          </h1>
          {repos && repos.length > 0 && repo && (
            <label className="repo">
              <select value={repo.name} onChange={(e) => choose(e.target.value)} aria-label="Repository">
                {repos.map((r) => (
                  <option key={r.name} value={r.name}>
                    {r.name}
                  </option>
                ))}
              </select>
              <span className="muted small">
                {count(repo.files, "file")}, {count(repo.symbols, "symbol")}
                {repo.commit && ` at ${repo.commit.slice(0, 8)}`}
                {!repo.embedded_with.length && ", keyword search only"}
              </span>
            </label>
          )}
        </header>

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {repos && !repos.length && (
          <p className="muted">
            Nothing is indexed yet. Run <code>atlas index &lt;path&gt;</code> and reload.
          </p>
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
              <AskView repo={repo} onOpen={show} />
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
  );
}
