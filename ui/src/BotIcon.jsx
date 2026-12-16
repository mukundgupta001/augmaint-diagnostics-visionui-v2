import React, { useId } from "react";

// Diagnostics Assistant mark: an AI robot head (glowing visor, antenna) wearing a support headset with a mic,
// i.e. "AI + human assistance". Pure SVG, scales from the 24 px avatar to the 64 px launcher.
export default function BotIcon({ size = 32, animated = false, title = "Diagnostics Assistant" }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 64 64" role="img" aria-label={title} className={animated ? "bot-anim" : undefined}>
      <defs>
        <radialGradient id={`bg${id}`} cx="35%" cy="30%" r="75%">
          <stop offset="0" stopColor="#3b4bd8" /><stop offset=".55" stopColor="#1c1f8a" /><stop offset="1" stopColor="#0b0d4a" />
        </radialGradient>
        <linearGradient id={`head${id}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#ffffff" /><stop offset="1" stopColor="#d7defc" />
        </linearGradient>
        <linearGradient id={`visor${id}`} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#0a1240" /><stop offset="1" stopColor="#1a2a7a" />
        </linearGradient>
        <filter id={`glow${id}`} x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="1.4" result="b" /><feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
        </filter>
      </defs>
      <circle cx="32" cy="32" r="31" fill={`url(#bg${id})`} />
      <circle cx="32" cy="32" r="29.5" fill="none" stroke="#5eead4" strokeOpacity=".35" strokeWidth="1" strokeDasharray="3 4" className="bot-ring" />
      {/* antenna */}
      <line x1="32" y1="13" x2="32" y2="18" stroke="#c7d2fe" strokeWidth="2" strokeLinecap="round" />
      <circle cx="32" cy="11.5" r="2.6" fill="#22d3ee" filter={`url(#glow${id})`} className="bot-dot" />
      {/* headset band */}
      <path d="M15.5 33 C15.5 21 23 16.5 32 16.5 C41 16.5 48.5 21 48.5 33" fill="none" stroke="#a5b4fc" strokeWidth="2.6" strokeLinecap="round" />
      {/* head */}
      <rect x="18.5" y="19.5" width="27" height="24" rx="9" fill={`url(#head${id})`} />
      {/* visor + eyes */}
      <rect x="21.5" y="25" width="21" height="10.5" rx="5.2" fill={`url(#visor${id})`} />
      <g filter={`url(#glow${id})`} className="bot-eyes">
        <rect x="25.2" y="28" width="4.6" height="4.6" rx="2.3" fill="#5eead4" />
        <rect x="34.2" y="28" width="4.6" height="4.6" rx="2.3" fill="#5eead4" />
      </g>
      {/* ear cups */}
      <rect x="12.5" y="28" width="6.5" height="11" rx="3.2" fill="#22d3ee" />
      <rect x="45" y="28" width="6.5" height="11" rx="3.2" fill="#22d3ee" />
      {/* mic boom: the "human support" cue */}
      <path d="M15.8 39 C16 46 21 48.5 27 48.5" fill="none" stroke="#a5b4fc" strokeWidth="2.2" strokeLinecap="round" />
      <circle cx="28.6" cy="48.5" r="2.4" fill="#22d3ee" />
      {/* chat spark */}
      <path d="M40 46.5 h8.5 a2.5 2.5 0 0 1 2.5 2.5 v2.2 a2.5 2.5 0 0 1 -2.5 2.5 h-4.8 l-2.6 2.3 v-2.3 h-1.1 a2.5 2.5 0 0 1 -2.5 -2.5 v-2.2 a2.5 2.5 0 0 1 2.5 -2.5z" fill="#fff" />
      <circle cx="42.4" cy="50.1" r=".9" fill="#1c1f8a" /><circle cx="44.6" cy="50.1" r=".9" fill="#1c1f8a" /><circle cx="46.8" cy="50.1" r=".9" fill="#1c1f8a" />
    </svg>
  );
}
