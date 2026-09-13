import { motion } from "framer-motion";
import { Plus } from "lucide-react";

export function AddStoreCard({ rotation, onClick, disabled }: { rotation: number; onClick: () => void; disabled: boolean }) {
  return (
    <motion.button
      layout
      initial={{ opacity: 0, y: 16, rotate: 0, scale: 0.9 }}
      animate={{ opacity: 1, y: 0, rotate: rotation, scale: 1 }}
      whileHover={disabled ? {} : { rotate: 0, y: -8, scale: 1.04, zIndex: 20 }}
      transition={{ type: "spring", stiffness: 300, damping: 26 }}
      onClick={onClick}
      disabled={disabled}
      className="relative w-[168px] h-[204px] shrink-0 -ml-6 origin-bottom rounded-[28px] border-2 border-dashed border-[var(--color-hairline-strong)] bg-[var(--color-surface-sunken)]/40 flex flex-col items-center justify-center gap-2 text-[var(--color-text-faint)] hover:text-[var(--color-primary)] hover:border-[var(--color-primary)] hover:bg-[var(--color-primary-tint)] transition-colors disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:text-[var(--color-text-faint)] disabled:hover:border-[var(--color-hairline-strong)] cursor-pointer"
      style={{ zIndex: 1 }}
    >
      <Plus size={22} />
      <span className="text-xs font-medium">{disabled ? "Deck full" : "Add Store"}</span>
    </motion.button>
  );
}
