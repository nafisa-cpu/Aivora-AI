import React from 'react'

export function AivoraLogo({ size = 34, showText = true, showTagline = false, className = '' }) {
  return (
    <div className={`inline-flex items-center gap-2.5 select-none ${className}`}>
      <svg
        width={size}
        height={size}
        viewBox="0 0 64 64"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-label="AIVORA logo"
        className="shrink-0 drop-shadow-[0_0_12px_rgba(34,211,238,0.35)]"
      >
        <defs>
          <linearGradient id="aivoraGrad1" x1="8" y1="8" x2="56" y2="56" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#22d3ee" />
            <stop offset="50%" stopColor="#3b82f6" />
            <stop offset="100%" stopColor="#8b5cf6" />
          </linearGradient>
          <linearGradient id="aivoraGrad2" x1="16" y1="48" x2="48" y2="16" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#8b5cf6" stopOpacity="0.9" />
            <stop offset="100%" stopColor="#22d3ee" stopOpacity="0.95" />
          </linearGradient>
        </defs>
        {/* Outer futuristic hexagonal prism */}
        <path
          d="M32 4L56 18V46L32 60L8 46V18L32 4Z"
          stroke="url(#aivoraGrad1)"
          strokeWidth="2.5"
          fill="#0b1120"
          fillOpacity="0.85"
        />
        {/* Inner neural A-crest & orbit */}
        <path
          d="M32 14L46 44H38.5L35.4 37H28.6L25.5 44H18L32 14Z"
          stroke="url(#aivoraGrad2)"
          strokeWidth="2.2"
          strokeLinejoin="round"
          fill="url(#aivoraGrad1)"
          fillOpacity="0.16"
        />
        {/* Crossbar & core spark node */}
        <path
          d="M27.5 32.5H36.5"
          stroke="#22d3ee"
          strokeWidth="2.2"
          strokeLinecap="round"
        />
        <circle cx="32" cy="24.5" r="2.6" fill="#22d3ee" />
        <circle cx="19.5" cy="24" r="1.8" fill="#8b5cf6" />
        <circle cx="44.5" cy="24" r="1.8" fill="#3b82f6" />
        <path
          d="M21 24.5L30 24.5M34 24.5L43 24.5"
          stroke="url(#aivoraGrad1)"
          strokeWidth="1.2"
          strokeOpacity="0.65"
        />
      </svg>
      {showText && (
        <div className="flex flex-col leading-none">
          <span className="text-lg font-bold tracking-wider bg-gradient-to-r from-cyan-300 via-blue-400 to-violet-400 bg-clip-text text-transparent">
            AIVORA
          </span>
          {showTagline && (
            <span className="text-[11px] tracking-wide text-slate-400 dark:text-slate-400 mt-0.5">
              Think Beyond. Ask Aivora.
            </span>
          )}
        </div>
      )}
    </div>
  )
}
