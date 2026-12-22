// Inline SVG logo mark (also the source for public/favicon.svg -- the two
// must stay visually identical, see public/favicon.svg's comment).
export default function BrandMark({ size = 28 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 28 28"
      aria-hidden="true"
      focusable="false"
      className="brand-mark"
    >
      <circle cx="14" cy="14" r="14" fill="#15396b" />
      <g
        transform="translate(2,2)"
        fill="none"
        stroke="#ffffff"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M8 22h8" />
        <path d="M7 10h10" />
        <path d="M12 15v7" />
        <path d="M12 15a5 5 0 0 0 5-5c0-2-.5-4-2-8H9c-1.5 4-2 6-2 8a5 5 0 0 0 5 5" />
      </g>
    </svg>
  );
}
