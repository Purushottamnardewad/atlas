import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, source, type Place, type Source } from "../api";
import { where } from "../format";
import { highlight, languageOf } from "../highlight";
import { CopyButton } from "./CopyButton";

// lines shown around the ones that were asked for, and how many more a click adds
const AROUND = 8;
const MORE = 40;
// the server hands back at most this many lines of a file at once
const LIMIT = 400;

interface Props {
  repo: string;
  place: Place;
  onClose: () => void;
}

export function SourcePanel({ repo, place, onClose }: Props) {
  const [above, setAbove] = useState(AROUND);
  const [below, setBelow] = useState(AROUND);
  const [loaded, setLoaded] = useState<Source | null>(null);
  const [error, setError] = useState<string | null>(null);
  const first = useRef<HTMLTableRowElement>(null);
  // scroll to the cited lines when a new place opens, not when more lines load
  const scrolled = useRef<Place | null>(null);

  useEffect(() => {
    setAbove(AROUND);
    setBelow(AROUND);
    setLoaded(null);
  }, [repo, place]);

  useEffect(() => {
    const stop = new AbortController();
    setError(null);
    source(repo, place.path, Math.max(1, place.start - above), place.end + below, stop.signal)
      .then(setLoaded)
      .catch((e) => {
        if (e instanceof ApiError) setError(e.message);
      });
    return () => stop.abort();
  }, [repo, place, above, below]);

  const painted = useMemo(
    () =>
      loaded ? highlight(loaded.lines.map((line) => line.text), languageOf(loaded.path), loaded.start_line === 1) : [],
    [loaded],
  );

  // the panel sits beside the page, not over it, so Escape closes it from anywhere
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (loaded && scrolled.current !== place) {
      scrolled.current = place;
      first.current?.scrollIntoView?.({ block: "center" });
    }
  }, [loaded, place]);

  return (
    <aside className="source" aria-label="Source">
      <header>
        <code title={place.path}>{where(place)}</code>
        <div className="actions">
          <CopyButton text={where(place)} label="Copy path and lines" icon />
          <button
            type="button"
            className="quiet glyph close"
            onClick={onClose}
            aria-label="Close source"
            title="Close (Esc)"
          >
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <path d="M1.5 1.5l9 9m0-9l-9 9" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
            </svg>
          </button>
        </div>
      </header>
      {error && <p className="error">{error}</p>}
      {loaded && (
        <div className="source-body">
          {loaded.start_line > 1 && canGrow(loaded) && (
            <button type="button" className="more" onClick={() => setAbove(above + MORE)}>
              Show earlier lines
            </button>
          )}
          <table>
            <tbody>
              {loaded.lines.map((line, i) => {
                const cited = line.number >= place.start && line.number <= place.end;
                return (
                  <tr
                    key={line.number}
                    className={cited ? "cited" : undefined}
                    ref={line.number === place.start ? first : undefined}
                  >
                    <td className="number">{line.number}</td>
                    <td className="text">
                      {painted[i]?.map((token, j) =>
                        token.kind ? (
                          <span key={j} className={`tk-${token.kind}`}>
                            {token.text}
                          </span>
                        ) : (
                          <Fragment key={j}>{token.text}</Fragment>
                        ),
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {loaded.end_line < loaded.line_count && canGrow(loaded) && (
            <button type="button" className="more" onClick={() => setBelow(below + MORE)}>
              Show later lines
            </button>
          )}
        </div>
      )}
      {!loaded && !error && <p className="muted pad">Loading…</p>}
      <footer className="muted">As indexed. This is the text the citations were checked against.</footer>
    </aside>
  );
}

const canGrow = (loaded: Source) => loaded.lines.length + MORE <= LIMIT;
