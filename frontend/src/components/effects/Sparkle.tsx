export function Sparkle({ className = "" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      className={`animate-sparkle ${className}`}
      style={{ filter: "drop-shadow(0 0 4px rgba(167,139,250,0.7))" }}
    >
      <path
        d="M12 0 L14.2 9.8 L24 12 L14.2 14.2 L12 24 L9.8 14.2 L0 12 L9.8 9.8 Z"
        fill="var(--color-primary)"
      />
    </svg>
  );
}
