import { useState } from "react";
import { dollars, when } from "../format";
import type { Saved } from "../history";

interface Props {
  // this repo's, newest first
  entries: Saved[];
  // the question whose answer is on screen
  current: string | null;
  onShow: (entry: Saved) => void;
  onClear: () => void;
}

// Questions asked before in this browser. Opening one shows the answer that was
// kept, and asks nothing.
export function History({ entries, current, onShow, onClear }: Props) {
  const [open, setOpen] = useState(false);
  if (!entries.length) return null;
  return (
    <details className="history" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>Earlier questions ({entries.length})</summary>
      <ul className="rows">
        {entries.map((entry) => (
          <li key={entry.id}>
            <button
              type="button"
              className="pick"
              aria-current={entry.answer.question === current || undefined}
              onClick={() => {
                setOpen(false);
                onShow(entry);
              }}
            >
              <span className="history-question">{entry.answer.question}</span>
              <span className="muted small">{about(entry)}</span>
            </button>
          </li>
        ))}
      </ul>
      <button type="button" className="quiet" onClick={onClear}>
        Clear history
      </button>
    </details>
  );
}

function about({ at, answer }: Saved): string {
  const parts = [when(at)];
  if (answer.status !== "answered") parts.push("no answer");
  if (answer.usage.cost_usd !== null) parts.push(dollars(answer.usage.cost_usd));
  return parts.join(" · ");
}
