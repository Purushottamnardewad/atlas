// The Atlas mark: a map-maker's dividers standing on a sheet of chart paper.
// The legs make the letter A and the arc they have drawn is its crossbar.
export function Logo() {
  return (
    <svg className="logo" viewBox="0 0 32 32" aria-hidden="true">
      <defs>
        <linearGradient id="logo-paper" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fffdf8" />
          <stop offset="1" stopColor="#ebe4d6" />
        </linearGradient>
        <linearGradient id="logo-edge" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fff" />
          <stop offset="1" stopColor="#6b5a3a" stopOpacity="0.35" />
        </linearGradient>
        <linearGradient id="logo-ink" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#34405e" />
          <stop offset="1" stopColor="#111a2e" />
        </linearGradient>
        <radialGradient id="logo-brass" cx="0.35" cy="0.3" r="0.8">
          <stop offset="0" stopColor="#ffe29a" />
          <stop offset="1" stopColor="#c98a1e" />
        </radialGradient>
        <filter id="logo-lift" x="-20%" y="-20%" width="140%" height="150%">
          <feDropShadow dx="0" dy="0.8" stdDeviation="0.6" floodColor="#3a2c10" floodOpacity="0.3" />
        </filter>
        <clipPath id="logo-sheet">
          <rect width="32" height="32" rx="7.6" />
        </clipPath>
      </defs>

      <rect width="32" height="32" rx="7.6" fill="url(#logo-paper)" />

      {/* the chart's own lines, faint under everything else */}
      <g clipPath="url(#logo-sheet)" fill="none" stroke="#5b4a2a" strokeOpacity="0.13" strokeWidth="0.5">
        <path d="M-1 10.5Q16 7 33 10.5M-1 27Q16 23.5 33 27" />
        <path d="M7 -1Q4.5 16 7 33M25 -1Q27.5 16 25 33" />
      </g>

      <rect x="0.3" y="0.3" width="31.4" height="31.4" rx="7.3" fill="none" stroke="url(#logo-edge)" strokeWidth="0.6" />

      {/* the arc the dividers have drawn, running a little past each leg */}
      <path d="M7.2 18.3Q16 24.2 24.8 18.3" fill="none" stroke="#0a72f0" strokeWidth="1.7" strokeLinecap="round" />

      <g filter="url(#logo-lift)">
        {/* two legs, broad at the hinge and fine at the points */}
        <g fill="url(#logo-ink)">
          <path d="M14.5 7.7 17.3 9.1 10.5 25.6Q10 26.4 9.3 26.1 8.7 25.8 9 24.9Z" />
          <path d="M17.5 7.7 14.7 9.1 21.5 25.6Q22 26.4 22.7 26.1 23.3 25.8 23 24.9Z" />
          <circle cx="16" cy="8.2" r="2.8" />
        </g>
        <circle cx="16" cy="8.2" r="1.25" fill="url(#logo-brass)" />
      </g>
    </svg>
  );
}
