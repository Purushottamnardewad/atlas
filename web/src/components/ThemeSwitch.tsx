import { useEffect, useState } from "react";
import { current, onSystemChange, pick, type Theme } from "../theme";

// A pill with a knob: the knob sits on the left for light and slides right for dark
export function ThemeSwitch() {
  const [theme, setTheme] = useState<Theme>(current);
  useEffect(() => onSystemChange(() => setTheme(current())), []);

  const dark = theme === "dark";
  const flip = () => {
    const next: Theme = dark ? "light" : "dark";
    // colours ease over a moment rather than jump in brightness. the class
    // is only on while it happens, so nothing else is slowed down
    const root = document.documentElement;
    root.classList.add("theme-changing");
    pick(next);
    setTheme(next);
    window.setTimeout(() => root.classList.remove("theme-changing"), 400);
  };

  return (
    <button
      type="button"
      role="switch"
      aria-checked={dark}
      aria-label="Dark mode"
      title={dark ? "Switch to light mode" : "Switch to dark mode"}
      className={`theme-switch${dark ? " on" : ""}`}
      onClick={flip}
    >
      <svg className="sun" viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" strokeWidth="1.4" />
        <path
          d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M3.4 12.6l1.1-1.1M11.5 4.5l1.1-1.1"
          stroke="currentColor"
          strokeWidth="1.4"
          strokeLinecap="round"
        />
      </svg>
      <svg className="moon" viewBox="0 0 16 16" aria-hidden="true">
        <path
          d="M13.2 10.1A5.6 5.6 0 0 1 5.9 2.8a5.6 5.6 0 1 0 7.3 7.3Z"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.4"
          strokeLinejoin="round"
        />
      </svg>
      <span className="knob" />
    </button>
  );
}
