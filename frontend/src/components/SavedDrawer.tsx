import { useDialog } from "../hooks/useDialog";
import { motion } from "framer-motion";
import { X, Heart } from "lucide-react";
import type { SavedProductEntry, Product } from "../types";
import { ResultCard } from "./ResultCard";

interface SavedDrawerProps {
  saved: SavedProductEntry[];
  onClose: () => void;
  onOpenProduct: (product: Product) => void;
  onToggleSave: (product: Product) => void;
}

export function SavedDrawer({ saved, onClose, onOpenProduct, onToggleSave }: SavedDrawerProps) {
  const panelRef = useDialog<HTMLDivElement>(onClose);
  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        onClick={onClose}
        className="absolute inset-0 bg-[#382b4a]/35 backdrop-blur-sm"
      />
      <motion.div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="saved-drawer-title"
        tabIndex={-1}
        initial={{ x: "100%" }}
        animate={{ x: 0 }}
        exit={{ x: "100%" }}
        transition={{ type: "spring", stiffness: 300, damping: 30 }}
        className="relative w-full max-w-md h-full bg-[var(--color-canvas)] border-l border-[var(--color-hairline)] overflow-y-auto p-6 outline-none"
      >
        <div className="flex items-center justify-between mb-5">
          <h2 id="saved-drawer-title" className="font-[family-name:var(--font-display)] font-semibold text-lg text-[var(--color-text-primary)]">Saved</h2>
          <button onClick={onClose} aria-label="Close saved items" className="p-1.5 rounded-full text-[var(--color-text-faint)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-surface-sunken)] cursor-pointer">
            <X size={18} />
          </button>
        </div>

        {saved.length === 0 ? (
          <div className="flex flex-col items-center text-center py-16 gap-3">
            <Heart size={26} className="text-[var(--color-text-faint)]" />
            <div>
              <p className="text-sm font-medium text-[var(--color-text-primary)]">Nothing saved yet</p>
              <p className="text-xs text-[var(--color-text-faint)] mt-1">Tap the heart on any result to save it here</p>
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-4">
            {saved.map((s, i) => (
              <ResultCard
                key={s.id}
                item={{ product: s.product, store_name: "" }}
                onOpen={onOpenProduct}
                onToggleSave={onToggleSave}
                index={i}
              />
            ))}
          </div>
        )}
      </motion.div>
    </div>
  );
}
