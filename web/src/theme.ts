// Light or dark. The page follows the system until the reader picks one with
// the switch. The pick is kept in this browser's localStorage, and index.html
// applies it before the first paint so the page never flashes the other theme.

export type Theme = "light" | "dark";

const KEY = "atlas.theme";

export function picked(): Theme | null {
  try {
    const value = localStorage.getItem(KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

function system(): Theme {
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

/** The theme on screen now. */
export function current(): Theme {
  return picked() ?? system();
}

/** Show this theme and remember it. */
export function pick(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    // storage switched off: it still changes, only for this visit
  }
}

/** Calls back when the system setting changes while nothing was picked. */
export function onSystemChange(callback: () => void): () => void {
  const query = window.matchMedia?.("(prefers-color-scheme: dark)");
  if (!query) return () => {};
  const listener = () => {
    if (!picked()) callback();
  };
  query.addEventListener("change", listener);
  return () => query.removeEventListener("change", listener);
}
