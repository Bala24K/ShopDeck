import { AnimatePresence } from "framer-motion";
import { Layers } from "lucide-react";
import type { Store } from "../types";
import { StoreCard } from "./StoreCard";
import { AddStoreCard } from "./AddStoreCard";

const FAN_ANGLES = [-6, -3.5, -1.5, 1.5, 3.5, 6, 8, 10]; // up to 8 stores + add-card

interface DeckRowProps {
  stores: Store[];
  maxStores: number;
  onAddStore: () => void;
  onRefreshStore: (id: string) => void;
  onRequestRemove: (store: Store) => void;
}

export function DeckRow({ stores, maxStores, onAddStore, onRefreshStore, onRequestRemove }: DeckRowProps) {
  if (stores.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-14 gap-3 border-2 border-dashed border-[var(--color-hairline)] rounded-[28px] bg-[var(--color-surface)]/50">
        <Layers size={28} className="text-[var(--color-text-faint)]" />
        <div className="text-center">
          <p className="text-sm font-medium text-[var(--color-text-primary)]">Your deck is empty</p>
          <p className="text-xs text-[var(--color-text-faint)] mt-1">Add a store to start searching across it</p>
        </div>
        <button
          onClick={onAddStore}
          className="mt-2 px-4 py-2.5 rounded-2xl bg-[var(--color-primary)] hover:bg-[var(--color-primary-dim)] text-white text-sm font-medium shadow-soft transition-colors cursor-pointer"
        >
          + Add your first store
        </button>
      </div>
    );
  }

  // Center the fan angles around the actual card count so a 2-store deck
  // doesn't look lopsided.
  const total = stores.length + 1; // +1 for the Add Store slot
  const start = Math.floor((FAN_ANGLES.length - total) / 2);
  const angles = FAN_ANGLES.slice(Math.max(start, 0), Math.max(start, 0) + total);

  return (
    <div className="flex items-end pt-4 pb-6 overflow-x-auto overflow-y-visible px-2">
      <AnimatePresence mode="popLayout">
        {stores.map((store, i) => (
          <StoreCard
            key={store.id}
            store={store}
            rotation={angles[i] ?? 0}
            onRefresh={onRefreshStore}
            onRequestRemove={onRequestRemove}
          />
        ))}
      </AnimatePresence>
      <AddStoreCard
        rotation={angles[stores.length] ?? 0}
        onClick={onAddStore}
        disabled={stores.length >= maxStores}
      />
    </div>
  );
}
