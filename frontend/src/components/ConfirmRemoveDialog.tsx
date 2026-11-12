import { motion } from "framer-motion";
import { AlertTriangle } from "lucide-react";
import type { Store } from "../types";
import { useDialog } from "../hooks/useDialog";

interface ConfirmRemoveDialogProps {
  store: Store;
  onCancel: () => void;
  onConfirm: () => void;
  isRemoving: boolean;
}

export function ConfirmRemoveDialog({ store, onCancel, onConfirm, isRemoving }: ConfirmRemoveDialogProps) {
  const panelRef = useDialog<HTMLDivElement>(onCancel, !isRemoving);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        onClick={isRemoving ? undefined : onCancel}
        className="absolute inset-0 bg-[#382b4a]/35 backdrop-blur-sm"
        aria-hidden="true"
      />
      <motion.div
        ref={panelRef}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-remove-title"
        aria-describedby="confirm-remove-body"
        tabIndex={-1}
        initial={{ opacity: 0, scale: 0.95, y: 12 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        exit={{ opacity: 0, scale: 0.96, y: 8 }}
        transition={{ type: "spring", stiffness: 340, damping: 28 }}
        className="relative w-full max-w-sm bg-[var(--color-surface-raised)] border border-[var(--color-hairline)] rounded-3xl shadow-soft-xl p-6 outline-none"
      >
        <div className="w-11 h-11 rounded-2xl bg-[var(--color-signal-coral)]/15 flex items-center justify-center mb-3" aria-hidden="true">
          <AlertTriangle size={20} className="text-[var(--color-signal-coral)]" />
        </div>
        <h2 id="confirm-remove-title" className="font-[family-name:var(--font-display)] font-semibold text-base mb-1.5 text-[var(--color-text-primary)]">
          Remove "{store.name}"?
        </h2>
        <p id="confirm-remove-body" className="text-sm text-[var(--color-text-muted)] leading-relaxed">
          This removes the store and its {store.product_count} indexed products from your deck. Saved items and alert history for its products will also be removed.
        </p>
        <div className="flex gap-2 mt-5">
          <button
            data-autofocus
            onClick={onCancel}
            disabled={isRemoving}
            className="flex-1 py-2.5 rounded-2xl bg-[var(--color-surface-sunken)] hover:bg-[var(--color-hairline)] text-[var(--color-text-primary)] text-sm font-medium transition-colors cursor-pointer disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            onClick={onConfirm}
            disabled={isRemoving}
            className="flex-1 py-2.5 rounded-2xl bg-[var(--color-signal-coral)] hover:brightness-105 text-white text-sm font-medium transition-[filter] cursor-pointer disabled:opacity-50"
          >
            {isRemoving ? "Removing…" : "Remove Store"}
          </button>
        </div>
      </motion.div>
    </div>
  );
}
