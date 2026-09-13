interface PaperButterflyProps {
  color?: string;
  size?: number;
  className?: string;
}

/** A small folded-paper butterfly silhouette, echoing the origami
 * reference — used as the particle in the save-heart burst effect
 * rather than a generic star/dot, to keep the paper-craft motif
 * consistent across the app's little moments of delight. */
export function PaperButterfly({ color = "#A78BFA", size = 18, className = "" }: PaperButterflyProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 100 100" className={className}>
      <path d="M50 46 C40 20 5 15 8 40 C10 58 32 58 50 46 Z" fill={color} />
      <path d="M50 46 C60 20 95 15 92 40 C90 58 68 58 50 46 Z" fill={color} opacity="0.85" />
      <path d="M50 50 C42 66 14 74 18 58 C20 48 36 48 50 50 Z" fill={color} opacity="0.7" />
      <path d="M50 50 C58 66 86 74 82 58 C80 48 64 48 50 50 Z" fill={color} opacity="0.6" />
      <rect x="48" y="30" width="4" height="38" rx="2" fill={color} opacity="0.9" />
    </svg>
  );
}
