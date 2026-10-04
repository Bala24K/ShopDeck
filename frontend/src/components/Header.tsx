import { Heart, Settings, Sparkles } from "lucide-react";
import { Pinwheel } from "./mascot/Pinwheel";

interface HeaderProps {
  storeCount: number;
  maxStores: number;
  savedCount: number;
  onOpenSaved: () => void;
  onOpenRAG?: () => void;
}

export function Header({ storeCount, maxStores, savedCount, onOpenSaved, onOpenRAG }: HeaderProps) {
  return (
    <header className="flex items-center justify-between py-6">
      <div className="flex items-center gap-2.5">
        <div className="w-9 h-9 -m-1 shrink-0 flex items-center justify-center overflow-visible">
          <Pinwheel size={34} spinning={false} showStick={false} className="drop-shadow-sm" />
        </div>
        <span className="font-[family-name:var(--font-display)] font-semibold text-lg tracking-tight text-[var(--color-text-primary)]">
          ShopDeck
        </span>
        <span className="hidden sm:inline text-xs font-[family-name:var(--font-mono)] text-[var(--color-text-faint)] ml-1">
          {storeCount}/{maxStores}
        </span>
      </div>

      <div className="flex items-center gap-1.5">
        {onOpenRAG && (
          <button
            onClick={onOpenRAG}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm font-medium bg-[var(--color-primary)] text-white hover:opacity-90 transition-all cursor-pointer shadow-xs"
          >
            <Sparkles size={15} />
            <span>Ask AI / RAG</span>
          </button>
        )}

        <button
          onClick={onOpenSaved}
          className="relative flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-secondary-tint)] transition-colors cursor-pointer"
        >
          <Heart size={16} />
          <span className="hidden sm:inline">Saved</span>
          {savedCount > 0 && (
            <span className="font-[family-name:var(--font-mono)] text-[10px] text-[var(--color-text-faint)]">
              {savedCount}
            </span>
          )}
        </button>
        <button className="p-2 rounded-xl text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-secondary-tint)] transition-colors cursor-pointer">
          <Settings size={16} />
        </button>
      </div>
    </header>
  );
}
