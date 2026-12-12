// Links to one answer, like ?repo=django&q=Where+is+the+session+cookie+set%3F.
// Opening one shows the answer if the server kept it. It never asks a model:
// a question nobody has asked yet waits in the box for the reader to press Ask.

import type { Mode } from "./api";

export interface Shared {
  repo: string;
  question: string;
  mode: Mode;
}

const MODES: readonly string[] = ["auto", "search", "impact"];
// the server takes no longer question
const LONGEST = 2000;
const KEYS = ["repo", "q", "mode"];

export function readShared(search: string = window.location.search): Shared | null {
  const params = new URLSearchParams(search);
  const repo = params.get("repo")?.trim();
  const question = params.get("q")?.trim().slice(0, LONGEST);
  if (!repo || !question) return null;
  const mode = params.get("mode") ?? "auto";
  return { repo, question, mode: MODES.includes(mode) ? (mode as Mode) : "auto" };
}

/** Take the question out of the address once it is read, so a reload does not open it again. */
export function forgetShared(): void {
  const at = new URL(window.location.href);
  if (!KEYS.some((key) => at.searchParams.has(key))) return;
  for (const key of KEYS) at.searchParams.delete(key);
  window.history.replaceState(window.history.state, "", at);
}

export function linkTo(repo: string, question: string, mode: Mode): string {
  const at = new URL(window.location.pathname, window.location.origin);
  at.searchParams.set("repo", repo);
  at.searchParams.set("q", question);
  if (mode !== "auto") at.searchParams.set("mode", mode);
  return at.toString();
}
