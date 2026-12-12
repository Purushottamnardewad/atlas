import { useEffect, useState, type FormEvent } from "react";
import { ApiError, findSymbols, impact, type Impact, type Place, type Repo, type Sym } from "../api";
import { count } from "../format";
import { Dependents } from "./Dependents";
import { PlaceLink } from "./PlaceLink";
import { QualifiedName } from "./QualifiedName";

interface Props {
  repo: Repo;
  onOpen: (place: Place) => void;
}

// What depends on a symbol, read straight from the graph. No model involved.
export function ImpactView({ repo, onOpen }: Props) {
  const [name, setName] = useState("");
  const [depth, setDepth] = useState(2);
  const [suggestions, setSuggestions] = useState<Sym[]>([]);
  const [result, setResult] = useState<Impact | null>(null);
  const [candidates, setCandidates] = useState<Sym[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setResult(null);
    setCandidates([]);
    setError(null);
  }, [repo.name]);

  // names to complete to, a moment after typing stops
  useEffect(() => {
    const typed = name.trim();
    if (typed.length < 3) {
      setSuggestions([]);
      return;
    }
    const stop = new AbortController();
    const timer = setTimeout(() => {
      findSymbols(repo.name, typed, stop.signal)
        .then(setSuggestions)
        .catch(() => {});
    }, 200);
    return () => {
      clearTimeout(timer);
      stop.abort();
    };
  }, [repo.name, name]);

  async function look(symbol: string, steps: number) {
    if (!symbol.trim()) return;
    setBusy(true);
    setError(null);
    setCandidates([]);
    try {
      setResult(await impact(repo.name, symbol.trim(), steps));
    } catch (e) {
      setResult(null);
      if (e instanceof ApiError && e.candidates.length) setCandidates(e.candidates);
      else setError(e instanceof ApiError ? e.message : "something went wrong in the page");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void look(name, depth);
  }

  function pick(symbol: Sym) {
    setName(symbol.qualified_name);
    void look(symbol.qualified_name, depth);
  }

  return (
    <div>
      <form className="line" onSubmit={submit}>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="A function, method or class, like Model.save"
          aria-label="Symbol"
          list="symbol-names"
          maxLength={300}
          spellCheck={false}
        />
        <datalist id="symbol-names">
          {[...new Set(suggestions.map((s) => s.qualified_name))].map((qualified) => (
            <option key={qualified} value={qualified} />
          ))}
        </datalist>
        <select value={depth} onChange={(e) => setDepth(Number(e.target.value))} aria-label="How far to follow">
          <option value={1}>direct only</option>
          <option value={2}>two steps</option>
          <option value={3}>three steps</option>
        </select>
        <button type="submit" disabled={busy || !name.trim()}>
          {busy ? "Looking…" : "Find dependents"}
        </button>
      </form>
      <p className="muted small">Read from the call and import graph. Nothing here is written by a model.</p>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {candidates.length > 0 && (
        <div className="abstained">
          <p>That name fits more than one symbol. Pick the one you mean:</p>
          <ul className="rows">
            {candidates.map((c, i) => (
              <li key={`${c.qualified_name}:${c.path}:${i}`}>
                <button type="button" className="pick" onClick={() => pick(c)}>
                  <span className="kind">{c.kind}</span>
                  <QualifiedName name={c.qualified_name} />
                  <span className="muted"> {c.path}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {result && (
        <div className="answer">
          <p className="target">
            <span className="kind">{result.target.kind}</span> <QualifiedName name={result.target.qualified_name} />{" "}
            <PlaceLink
              place={{
                path: result.target.path,
                start: result.target.start_line,
                end: result.target.end_line,
              }}
              onOpen={onOpen}
            />
          </p>
          <p>
            {count(result.dependents.length, "dependent")} in {count(result.files, "file")}:{" "}
            {result.direct} direct, {result.in_tests} in tests.
          </p>
          <Dependents dependents={result.dependents} onOpen={onOpen} />
        </div>
      )}
    </div>
  );
}
