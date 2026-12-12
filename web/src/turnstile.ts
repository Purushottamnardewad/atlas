// Cloudflare Turnstile: a one-time token that shows a person is asking. Only
// used when the server says it is on. Most visitors never see it. Cloudflare
// shows a box to click only when something looks off.

interface TurnstileApi {
  render(box: HTMLElement, options: Record<string, unknown>): string;
  execute(id: string): void;
  reset(id: string): void;
}

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
const FAILED = "Atlas couldn't check that you're a person. Reload the page and try again.";

/** Turnstile could not be loaded or did not give a token. Its message is for the reader. */
export class TokenError extends Error {}

let loading: Promise<TurnstileApi> | null = null;
let widget: { id: string; key: string } | null = null;
let waiting: { resolve: (token: string) => void; reject: (error: TokenError) => void } | null = null;

// the script is only fetched the first time a token is needed
function load(): Promise<TurnstileApi> {
  if (window.turnstile) return Promise.resolve(window.turnstile);
  loading ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SCRIPT;
    script.async = true;
    script.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new TokenError(FAILED)));
    script.onerror = () => {
      loading = null;
      reject(new TokenError(FAILED));
    };
    document.head.append(script);
  });
  return loading;
}

function settle(token: string | null) {
  const current = waiting;
  waiting = null;
  if (!current) return;
  if (token) current.resolve(token);
  else current.reject(new TokenError(FAILED));
}

/** A fresh token for one request. Each works once, so every request gets its own. */
export async function personToken(siteKey: string): Promise<string> {
  const api = await load();
  // a request still waiting for its token gives way to the new one
  waiting?.reject(new TokenError(FAILED));
  waiting = null;
  if (!widget || widget.key !== siteKey) {
    const box = document.createElement("div");
    box.className = "turnstile";
    document.body.append(box);
    const id = api.render(box, {
      sitekey: siteKey,
      appearance: "interaction-only",
      execution: "execute",
      callback: (token: string) => settle(token),
      "error-callback": () => {
        settle(null);
        return true;
      },
      "timeout-callback": () => settle(null),
    });
    widget = { id, key: siteKey };
  } else {
    api.reset(widget.id);
  }
  const { id } = widget;
  return new Promise((resolve, reject) => {
    waiting = { resolve, reject };
    api.execute(id);
  });
}
