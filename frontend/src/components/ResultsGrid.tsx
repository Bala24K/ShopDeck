import { AnimatePresence } from "framer-motion";
import { SearchX } from "lucide-react";
import type { Product, SearchResultItem } from "../types";
import { ResultCard } from "./ResultCard";

interface ResultsGridProps {
  results: SearchResultItem[];
  query: string;
  isSearching: boolean;
  storesSearched: number;
  onOpenProduct: (product: Product) => void;
  onToggleSave: (product: Product) => void;
}

const GREAT_MATCH_THRESHOLD = 0.78;

export function ResultsGrid({ results, query, isSearching, storesSearched, onOpenProduct, onToggleSave }: ResultsGridProps) {
  if (!query) return null;

  if (isSearching && results.length === 0) {
    return (
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4 mt-6">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={i} className="animate-pulse">
            <div className="aspect-square rounded-[26px] bg-[var(--color-surface-sunken)]" />
            <div className="h-3.5 bg-[var(--color-surface-sunken)] rounded-full mt-3 w-4/5" />
            <div className="h-3 bg-[var(--color-surface-sunken)] rounded-full mt-2 w-2/5" />
          </div>
        ))}
      </div>
    );
  }

  if (!isSearching && results.length === 0) {
    return (
      <div className="flex flex-col items-center text-center py-16 gap-3">
        <SearchX size={26} className="text-[var(--color-text-faint)]" />
        <div>
          <p className="text-sm font-medium text-[var(--color-text-primary)]">No close matches found</p>
          <p className="text-xs text-[var(--color-text-faint)] mt-1">
            We searched {storesSearched} {storesSearched === 1 ? "store" : "stores"} in your deck.
          </p>
        </div>
        <div className="text-xs text-[var(--color-text-muted)] mt-1 space-y-1">
          <p>Try:</p>
          <ul className="space-y-0.5">
            <li>· using a broader description</li>
            <li>· removing a color or size from your query</li>
            <li>· checking for typos</li>
          </ul>
        </div>
      </div>
    );
  }

  return (
    <div className="mt-6">
      <p className="text-xs text-[var(--color-text-faint)] mb-3">
        {results.length} {results.length === 1 ? "match" : "matches"} across {storesSearched} {storesSearched === 1 ? "store" : "stores"}
      </p>
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-4">
        <AnimatePresence mode="popLayout">
          {results.map((item, i) => (
            <ResultCard
              key={item.product.id}
              item={item}
              onOpen={onOpenProduct}
              onToggleSave={onToggleSave}
              index={i}
              showSparkle={i === 0 && item.score >= GREAT_MATCH_THRESHOLD}
            />
          ))}
        </AnimatePresence>
      </div>
    </div>
  );
}
