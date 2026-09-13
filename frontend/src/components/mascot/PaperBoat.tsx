import { shade } from "../../lib/color";

interface PaperBoatProps {
  color?: string;
  size?: number;
  className?: string;
}

/**
 * A stylized folded-paper boat, echoing the classic origami sailor-hat
 * fold: a raised center peak with two swept wing facets behind it and a
 * hull made of two front facets. Four flat polygons, shaded from one
 * base color so any accent color in the palette can be dropped in.
 */
export function PaperBoat({ color = "#F7C9DD", size = 64, className = "" }: PaperBoatProps) {
  const peak = shade(color, 0.25);
  const wingLeft = shade(color, 0.08);
  const wingRight = shade(color, -0.05);
  const hullLeft = shade(color, -0.18);
  const hullRight = shade(color, -0.3);

  return (
    <svg width={size} height={size * 0.72} viewBox="0 0 200 145" className={className}>
      {/* back wings */}
      <polygon points="100,12 18,72 58,118" fill={wingLeft} />
      <polygon points="100,12 182,72 142,118" fill={wingRight} />
      {/* hull front facets */}
      <polygon points="100,12 58,118 100,133" fill={hullLeft} />
      <polygon points="100,12 100,133 142,118" fill={hullRight} />
      {/* peak sliver for a crisp fold highlight */}
      <polygon points="100,12 92,40 108,40" fill={peak} />
    </svg>
  );
}
