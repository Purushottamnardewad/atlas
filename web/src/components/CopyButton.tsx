import { useEffect, useRef, useState } from "react";

interface Props {
  text: string;
  // what it copies, for the tooltip and for screen readers
  label: string;
  // a round glyph button, where there is no room for words
  icon?: boolean;
}

// how long the button says it worked
const SHOWN_FOR = 1600;

export function CopyButton({ text, label, icon = false }: Props) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  // the browser only hands the clipboard to pages on https or on this machine
  if (!navigator.clipboard) return null;

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      return;
    }
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), SHOWN_FOR);
  }

  const says = copied ? "Copied" : label;
  return (
    <button
      type="button"
      className={`quiet copy${icon ? " glyph" : ""}${copied ? " copied" : ""}`}
      onClick={copy}
      title={says}
      aria-label={icon ? says : undefined}
    >
      {icon ? (
        <svg viewBox="0 0 16 16" aria-hidden="true">
          {copied ? (
            <path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          ) : (
            <g fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round">
              <rect x="5.5" y="5.5" width="8" height="8" rx="2" />
              <path d="M10.5 3.2A1.8 1.8 0 0 0 9 2.5H4.5a2 2 0 0 0-2 2V9a1.8 1.8 0 0 0 .7 1.5" strokeLinecap="round" />
            </g>
          )}
        </svg>
      ) : (
        says
      )}
      {icon && (
        <span className="sr" role="status">
          {copied ? "Copied" : ""}
        </span>
      )}
    </button>
  );
}
