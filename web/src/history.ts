// Answers kept in the browser, so one that was paid for survives a reload and
// can be shown again for nothing. Nothing leaves the machine: this is the
// page's own localStorage.

import type { Answer, Mode } from "./api";

export interface Saved {
  id: string;
  repo: string;
  // the commit the repo was indexed at when this was answered. citations are
  // line numbers, and a re-index can move the lines under them
  commit: string | null;
  // when it was answered, in milliseconds
  at: number;
  answer: Answer;
  // what it was asked as, so a link to it asks the same. older entries have none
  mode?: Mode;
}

const KEY = "atlas.history";
// newest first, across all repos. an answer is a few kilobytes
const KEEP = 100;

export function load(): Saved[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(stored) ? stored.filter(usable) : [];
  } catch {
    // unreadable, or storage is switched off. start again rather than break the page
    return [];
  }
}

/** Keep an answer, newest first. The same question asked again replaces the old one. */
export function keep(
  list: Saved[],
  repo: string,
  commit: string | null,
  answer: Answer,
  at = Date.now(),
  mode: Mode = "auto",
): Saved[] {
  const entry: Saved = { id: `${at}-${Math.random().toString(36).slice(2, 8)}`, repo, commit, at, answer, mode };
  const others = list.filter((e) => !(e.repo === repo && e.answer.question === answer.question));
  return write([entry, ...others].slice(0, KEEP));
}

export function forget(list: Saved[], repo: string): Saved[] {
  return write(list.filter((e) => e.repo !== repo));
}

function write(list: Saved[]): Saved[] {
  // when storage is full, the oldest go first. the list in memory is kept either way
  for (let n = list.length; n >= 0; n--) {
    try {
      localStorage.setItem(KEY, JSON.stringify(list.slice(0, n)));
      break;
    } catch {
      // too big, or storage is switched off: try with one fewer
    }
  }
  return list;
}

function usable(entry: unknown): entry is Saved {
  if (typeof entry !== "object" || entry === null) return false;
  const e = entry as Partial<Saved>;
  return (
    typeof e.id === "string" &&
    typeof e.repo === "string" &&
    typeof e.at === "number" &&
    typeof e.answer?.question === "string" &&
    Array.isArray(e.answer.statements)
  );
}
