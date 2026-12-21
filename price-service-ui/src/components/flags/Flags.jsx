import { useId } from "react";

// Small, hand-drawn flag icons for exactly the 4 supported locales --
// deliberately not a dependency on a flag icon package (overkill for 4
// flags). Rendered as inline SVG rather than emoji glyphs: emoji flags
// render as bare ISO-code text on several platforms (notably Chrome on
// Windows/Linux), which made the previous emoji-based switcher silently
// lose its icon there.
//
// Each flag is its own component instance (not a shared <symbol>/<use>)
// so every render gets its own useId()-derived clipPath id -- the
// switcher renders a flag both in the closed trigger button and again
// inside the open option list, and duplicate SVG ids across those two
// DOM nodes would make the browser resolve both clipPaths to whichever
// one happens to be first.

function FlagDE({ title }) {
  return (
    <svg
      viewBox="0 0 20 15"
      width="20"
      height="15"
      aria-hidden={!title}
      role={title ? "img" : undefined}
      aria-label={title}
    >
      <rect width="20" height="5" y="0" fill="#000000" />
      <rect width="20" height="5" y="5" fill="#DD0000" />
      <rect width="20" height="5" y="10" fill="#FFCE00" />
    </svg>
  );
}

function FlagFR({ title }) {
  return (
    <svg
      viewBox="0 0 20 15"
      width="20"
      height="15"
      aria-hidden={!title}
      role={title ? "img" : undefined}
      aria-label={title}
    >
      <rect width="20" height="15" fill="#FFFFFF" />
      <rect width="6.67" height="15" x="0" fill="#0055A4" />
      <rect width="6.67" height="15" x="13.33" fill="#EF4135" />
    </svg>
  );
}

function FlagIT({ title }) {
  return (
    <svg
      viewBox="0 0 20 15"
      width="20"
      height="15"
      aria-hidden={!title}
      role={title ? "img" : undefined}
      aria-label={title}
    >
      <rect width="20" height="15" fill="#FFFFFF" />
      <rect width="6.67" height="15" x="0" fill="#009246" />
      <rect width="6.67" height="15" x="13.33" fill="#CE2B37" />
    </svg>
  );
}

function FlagGB({ title }) {
  const clipId = useId();
  return (
    <svg
      viewBox="0 0 20 15"
      width="20"
      height="15"
      aria-hidden={!title}
      role={title ? "img" : undefined}
      aria-label={title}
    >
      <defs>
        <clipPath id={clipId}>
          <rect width="20" height="15" />
        </clipPath>
      </defs>
      <g clipPath={`url(#${clipId})`}>
        <rect width="20" height="15" fill="#00247D" />
        <line
          x1="0"
          y1="0"
          x2="20"
          y2="15"
          stroke="#FFFFFF"
          strokeWidth="4.5"
        />
        <line
          x1="20"
          y1="0"
          x2="0"
          y2="15"
          stroke="#FFFFFF"
          strokeWidth="4.5"
        />
        <line
          x1="0"
          y1="0"
          x2="20"
          y2="15"
          stroke="#CF142B"
          strokeWidth="1.5"
        />
        <line
          x1="20"
          y1="0"
          x2="0"
          y2="15"
          stroke="#CF142B"
          strokeWidth="1.5"
        />
        <rect x="8" width="4" height="15" fill="#FFFFFF" />
        <rect y="5.5" width="20" height="4" fill="#FFFFFF" />
        <rect x="9" width="2" height="15" fill="#CF142B" />
        <rect y="6.5" width="20" height="2" fill="#CF142B" />
      </g>
    </svg>
  );
}

export const FLAGS_BY_LANGUAGE = {
  de: FlagDE,
  en: FlagGB,
  fr: FlagFR,
  it: FlagIT,
};
