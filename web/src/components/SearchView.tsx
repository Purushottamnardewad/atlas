import { useEffect, useState, type FormEvent } from "react";
import { ApiError, retrieverFor, search, type Place, type Repo, type SearchResult } from "../api";
import { PlaceLink } from "./PlaceLink";
import { QualifiedName } from "./QualifiedName";

interface Props {
  repo: Repo;
  onOpen: (place: Place) => void;
}

// Ranked symbols for a question. No model writes anything, so this is free and fast.
export function SearchView({ repo, onOpen }: Props) {
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setResult(null);
    setError(null);
  }, [repo.name]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!question.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await search(repo.name, question.trim(), retrieverFor(repo)));
    } catch (e) {
      setResult(null);
      setError(e instanceof ApiError ? e.message : "something went wrong in the page");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <form className="line" onSubmit={submit}>
        <input
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="What are you looking for?"
          aria-label="Search"
          maxLength={2000}
        />
        <button type="submit" disabled={busy || !question.trim()}>
          {busy ? "Searching…" : "Search"}
        </button>
      </form>
      <p className="muted small">
        Free. This is the search every answer starts from ({retrieverFor(repo)}).
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && !result.hits.length && <p className="muted">Nothing found.</p>}
      {result && result.hits.length > 0 && (
        <ol className="rows numbered">
          {result.hits.map((hit, i) => (
            <li key={`${hit.qualified_name}:${hit.path}:${hit.start_line}:${i}`}>
              <div className="row-main">
                <span className="kind">{hit.kind}</span>
                <QualifiedName name={hit.qualified_name} />
                {hit.in_tests && <span className="tag">test</span>}
              </div>
              {hit.signature && <pre className="signature">{hit.signature}</pre>}
              <div className="row-sub">
                <PlaceLink place={{ path: hit.path, start: hit.start_line, end: hit.end_line }} onOpen={onOpen} />
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
