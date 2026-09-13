import { useEffect, useState } from "react";
import { motion } from "framer-motion";
import { Globe2 } from "lucide-react";

interface RedirectFlightProps {
  originRect: DOMRect;
  thumbnail: string | null;
  accentColor: string;
  onArrived: () => void;
}

const TARGET = { x: -28, y: 28 }; // offset from top-right viewport corner

/**
 * A small "folded card" launches from wherever the user clicked (the
 * View on Store button) and arcs toward a browser icon in the corner —
 * standing in for "this is headed to a new tab" — before the real
 * redirect fires. Purely decorative overlay; positioned via the real
 * button's bounding rect so it always starts from the right spot
 * regardless of scroll or drawer layout.
 */
export function RedirectFlight({ originRect, thumbnail, accentColor, onArrived }: RedirectFlightProps) {
  const [showTarget, setShowTarget] = useState(false);

  const startX = originRect.left + originRect.width / 2;
  const startY = originRect.top + originRect.height / 2;
  const targetX = window.innerWidth + TARGET.x;
  const targetY = TARGET.y;
  const arcPeakY = Math.min(startY, targetY) - 110;

  useEffect(() => {
    const t = setTimeout(() => setShowTarget(true), 80);
    return () => clearTimeout(t);
  }, []);

  return (
    <div className="fixed inset-0 z-[70] pointer-events-none">
      {/* target browser icon, top-right corner */}
      <motion.div
        initial={{ opacity: 0, scale: 0.5 }}
        animate={{ opacity: showTarget ? 1 : 0, scale: showTarget ? 1 : 0.5 }}
        transition={{ duration: 0.2 }}
        className="fixed w-11 h-11 rounded-2xl flex items-center justify-center shadow-soft-lg"
        style={{ right: 16, top: 16, background: accentColor }}
      >
        <Globe2 size={18} className="text-white" />
      </motion.div>

      {/* flying folded card */}
      <motion.div
        initial={{ x: startX, y: startY, scale: 1, rotate: 0, opacity: 1, borderRadius: 16 }}
        animate={{
          x: [startX, (startX + targetX) / 2, targetX],
          y: [startY, arcPeakY, targetY],
          scale: [1, 0.55, 0.15],
          rotate: [0, -18, 40],
          opacity: [1, 1, 0],
          borderRadius: [16, 20, 24],
        }}
        transition={{ duration: 0.75, ease: [0.32, 0.72, 0.35, 1], times: [0, 0.55, 1] }}
        onAnimationComplete={onArrived}
        className="fixed w-16 h-16 -ml-8 -mt-8 overflow-hidden shadow-soft-lg border-2 border-white"
        style={{ background: accentColor }}
      >
        {thumbnail && <img src={thumbnail} alt="" className="w-full h-full object-cover" />}
      </motion.div>
    </div>
  );
}
