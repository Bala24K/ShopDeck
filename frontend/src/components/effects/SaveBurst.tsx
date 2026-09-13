import { useMemo } from "react";
import { motion } from "framer-motion";
import { PaperButterfly } from "../mascot/PaperButterfly";

const PARTICLE_COLORS = ["#A78BFA", "#F2968F", "#A9D4EE", "#F7C9DD"];

interface Particle {
  id: number;
  angle: number;
  distance: number;
  rotation: number;
  color: string;
  isSpark: boolean;
  delay: number;
}

/** Rendered once per save action, over the heart button; unmounts itself
 * (parent removes it after ~800ms) via the onDone-less "just let
 * AnimatePresence exit" pattern — see ResultCard/ProductDetailDrawer for
 * how it's triggered. */
export function SaveBurst() {
  const particles = useMemo<Particle[]>(() => {
    return Array.from({ length: 7 }).map((_, i) => ({
      id: i,
      angle: (360 / 7) * i + (Math.random() * 24 - 12),
      distance: 22 + Math.random() * 16,
      rotation: Math.random() * 180 - 90,
      color: PARTICLE_COLORS[i % PARTICLE_COLORS.length],
      isSpark: i % 3 === 0,
      delay: Math.random() * 0.06,
    }));
  }, []);

  return (
    <div className="absolute inset-0 pointer-events-none overflow-visible">
      {particles.map((p) => {
        const rad = (p.angle * Math.PI) / 180;
        const x = Math.cos(rad) * p.distance;
        const y = Math.sin(rad) * p.distance;
        return (
          <motion.div
            key={p.id}
            initial={{ x: 0, y: 0, scale: 0, opacity: 1, rotate: 0 }}
            animate={{ x, y, scale: p.isSpark ? [0, 1.2, 0.8] : [0, 1, 0.9], opacity: 0, rotate: p.rotation }}
            transition={{ duration: 0.7, delay: p.delay, ease: "easeOut" }}
            className="absolute top-1/2 left-1/2"
          >
            {p.isSpark ? (
              <div
                className="w-1.5 h-1.5 rounded-full -translate-x-1/2 -translate-y-1/2"
                style={{ background: p.color, boxShadow: `0 0 6px ${p.color}` }}
              />
            ) : (
              <PaperButterfly color={p.color} size={14} className="-translate-x-1/2 -translate-y-1/2" />
            )}
          </motion.div>
        );
      })}
    </div>
  );
}
