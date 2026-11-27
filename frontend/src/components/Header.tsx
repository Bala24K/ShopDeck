import { Heart, LogIn, LogOut, Sparkles } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { Pinwheel } from "./mascot/Pinwheel";
import { useLiveState } from "../context/LiveContext";

export type View = "deck" | "operations" | "catalogue" | "research";

interface HeaderProps {
  storeCount: number;
  maxStores: number;
  savedCount: number;
  onOpenSaved: () => void;
  onOpenRAG?: () => void;
  view: View;
  onNavigate: (view: View) => void;
}

const TABS: { view: View; label: string }[] = [
  { view: "deck", label: "Deck" },
  { view: "research", label: "Research" },
  { view: "catalogue", label: "Catalogue" },
  { view: "operations", label: "Operations" },
];

export function Header({ storeCount, maxStores, savedCount, onOpenSaved, onOpenRAG, view, onNavigate }: HeaderProps) {
  const live = useLiveState();
  const auth = useAuth();
  return (
    <header className="flex flex-wrap items-center justify-between gap-3 py-6">
      <div className="flex items-center gap-2.5">
        <div className="w-9 h-9 -m-1 shrink-0 flex items-center justify-center overflow-visible" aria-hidden="true">
          <Pinwheel size={34} spinning={false} showStick={false} className="drop-shadow-sm" />
        </div>
        <span className="font-[family-name:var(--font-display)] font-semibold text-lg tracking-tight text-[var(--color-text-primary)]">
          ShopDeck
        </span>
        <span className="hidden sm:inline text-xs font-[family-name:var(--font-mono)] text-[var(--color-text-faint)] ml-1" aria-label={`${storeCount} of ${maxStores} stores`}>
          {storeCount}/{maxStores}
        </span>
        <span
          className={`ml-1 w-2 h-2 rounded-full ${live === "live" ? "bg-[var(--color-signal-mint)]" : live === "polling" ? "bg-[var(--color-signal-amber)]" : "bg-[var(--color-hairline-strong)]"}`}
          title={live === "live" ? "Live updates connected" : live === "polling" ? "Live updates unavailable, polling" : "Connecting to live updates"}
          role="img"
          aria-label={live === "live" ? "Live updates connected" : live === "polling" ? "Live updates unavailable, polling" : "Connecting to live updates"}
        />
      </div>

      <nav aria-label="Primary" className="order-3 sm:order-none w-full sm:w-auto">
        <ul className="flex gap-1 rounded-2xl bg-[var(--color-surface-sunken)] p-1 text-sm">
          {TABS.map((tab) => (
            <li key={tab.view}>
              <a
                href={tab.view === "deck" ? "#" : `#/${tab.view}`}
                onClick={(e) => { e.preventDefault(); onNavigate(tab.view); }}
                aria-current={view === tab.view ? "page" : undefined}
                className={`block px-3 py-1.5 rounded-xl transition-colors ${view === tab.view ? "bg-[var(--color-surface)] text-[var(--color-text-primary)] shadow-xs font-medium" : "text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)]"}`}
              >
                {tab.label}
              </a>
            </li>
          ))}
        </ul>
      </nav>

      <div className="flex items-center gap-1.5">
        {onOpenRAG && (
          <button
            onClick={onOpenRAG}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm font-medium bg-[var(--color-primary)] text-white hover:opacity-90 transition-all cursor-pointer shadow-xs"
          >
            <Sparkles size={15} aria-hidden="true" />
            <span>Ask AI / RAG</span>
          </button>
        )}

        <button
          onClick={onOpenSaved}
          aria-label={`Saved items (${savedCount})`}
          className="relative flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-secondary-tint)] transition-colors cursor-pointer"
        >
          <Heart size={16} aria-hidden="true" />
          <span className="hidden sm:inline">Saved</span>
          {savedCount > 0 && (
            <span className="font-[family-name:var(--font-mono)] text-[10px] text-[var(--color-text-faint)]" aria-hidden="true">
              {savedCount}
            </span>
          )}
        </button>

        {auth.user ? (
          <button
            onClick={auth.signOut}
            title={`Signed in as ${auth.user.email}`}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-secondary-tint)] transition-colors cursor-pointer"
          >
            <LogOut size={16} aria-hidden="true" />
            <span className="hidden md:inline max-w-[12rem] truncate" aria-hidden="true">{auth.user.email}</span>
            <span className="sr-only">Sign out ({auth.user.email})</span>
          </button>
        ) : !auth.required && (
          <button
            onClick={auth.openSignIn}
            title="Local mode: you're using the shared default account. Sign in to use your own."
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl text-sm text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-secondary-tint)] transition-colors cursor-pointer"
          >
            <LogIn size={16} aria-hidden="true" />
            <span>Sign in</span>
          </button>
        )}
      </div>
    </header>
  );
}
