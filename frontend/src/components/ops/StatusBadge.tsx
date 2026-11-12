const TONES: Record<string, string> = {
  completed: "bg-[var(--color-signal-mint)]/20 text-[#2f7a55]",
  success: "bg-[var(--color-signal-mint)]/20 text-[#2f7a55]",
  ready: "bg-[var(--color-signal-mint)]/20 text-[#2f7a55]",
  processing: "bg-[var(--color-blue)]/20 text-[#2c5f86]",
  pending: "bg-[var(--color-surface-sunken)] text-[var(--color-text-muted)]",
  partial: "bg-[var(--color-signal-amber)]/20 text-[#8a6418]",
  degraded: "bg-[var(--color-signal-amber)]/20 text-[#8a6418]",
  skipped: "bg-[var(--color-surface-sunken)] text-[var(--color-text-muted)]",
  failed: "bg-[var(--color-signal-coral)]/20 text-[#a3392d]",
  dead: "bg-[#382b4a] text-white",
};

export function StatusBadge({ status }: { status: string | null }) {
  const label = status ?? "running";
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-medium whitespace-nowrap ${TONES[label] ?? TONES.pending}`}>
      {label}
    </span>
  );
}
