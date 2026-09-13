interface PinwheelProps {
  size?: number;
  spinning?: boolean;
  speedSeconds?: number;
  showStick?: boolean;
  className?: string;
}

const BLADE_COLORS = [
  "var(--color-primary)",
  "var(--color-secondary)",
  "var(--color-blue)",
  "#FBE3A3", // warm cream-gold, fourth blade — keeps the toy-pinwheel feel from the reference photo
];

const BLADE_POINTS = "100,100 106,26 166,32 148,92";

/**
 * A four-bladed paper pinwheel toy, like the reference photo — pinned at
 * the center, mounted on a short stick, spinning while a store is being
 * added. Each blade is a slightly twisted kite shape (not a plain
 * triangle) to read as folded paper rather than a flat icon.
 */
export function Pinwheel({ size = 120, spinning = true, speedSeconds = 1.6, showStick = true, className = "" }: PinwheelProps) {
  const viewBoxHeight = showStick ? 260 : 210;
  return (
    <svg
      width={size}
      height={size * (viewBoxHeight / 200)}
      viewBox={`0 0 200 ${viewBoxHeight}`}
      className={className}
      style={{ overflow: "visible" }}
    >
      {showStick && (
        <>
          <rect x="94" y="150" width="12" height="95" rx="6" fill="#D9C4A8" />
          <rect x="94" y="150" width="12" height="95" rx="6" fill="url(#stickShade)" opacity="0.5" />
        </>
      )}

      {/* blades */}
      <g
        style={{
          transformOrigin: "100px 100px",
          animation: spinning ? `pinwheel-spin ${speedSeconds}s linear infinite` : undefined,
        }}
      >
        {BLADE_COLORS.map((color, i) => (
          <polygon
            key={i}
            points={BLADE_POINTS}
            fill={color}
            transform={`rotate(${i * 90} 100 100)`}
            stroke="rgba(255,255,255,0.35)"
            strokeWidth="1.5"
          />
        ))}
      </g>

      {/* center pin */}
      <circle cx="100" cy="100" r="13" fill="#FFF7EC" stroke="#E8D9BE" strokeWidth="2" />
      <circle cx="100" cy="100" r="4" fill="#D9C4A8" />

      <defs>
        <linearGradient id="stickShade" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stopColor="#00000000" />
          <stop offset="100%" stopColor="#00000022" />
        </linearGradient>
      </defs>

      <style>{`
        @keyframes pinwheel-spin {
          from { transform: rotate(0deg); }
          to { transform: rotate(360deg); }
        }
      `}</style>
    </svg>
  );
}
