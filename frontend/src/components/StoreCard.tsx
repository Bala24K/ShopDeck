import { useState, useRef, useEffect } from "react";
import { motion } from "framer-motion";
import { MoreVertical, RefreshCw, Trash2, AlertTriangle, Loader2, Code2 } from "lucide-react";
import type { Store } from "../types";

interface StoreCardProps {
  store: Store;
  rotation: number;
  onRefresh: (id: string) => void;
  onRequestRemove: (store: Store) => void;
}

const STATUS_LABEL: Record<Store["status"], string> = {
  pending: "Queued",
  connecting: "Connecting…",
  scanning: "Scanning…",
  parsing: "Parsing…",
  normalizing: "Normalizing…",
  indexing: "Indexing…",
  ready: "Ready",
  degraded: "Degraded",
  failed: "Failed",
};

const DEFAULT_ACCENT = "#A78BFA";

export function StoreCard({ store, rotation, onRefresh, onRequestRemove }: StoreCardProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [faviconFailed, setFaviconFailed] = useState(false);
  const [bannerFailed, setBannerFailed] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const isBusy = !["ready", "degraded", "failed"].includes(store.status);
  const accent = store.accent_color || DEFAULT_ACCENT;

  useEffect(() => {
    function onClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    }
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const initial = store.name.trim().charAt(0).toUpperCase() || "?";

  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 16, rotate: 0, scale: 0.9 }}
      animate={{ opacity: 1, y: 0, rotate: rotation, scale: 1 }}
      whileHover={{ rotate: 0, y: -8, scale: 1.035, zIndex: 20 }}
      exit={{ opacity: 0, scale: 0.85, y: 10 }}
      transition={{ type: "spring", stiffness: 300, damping: 26 }}
      className="group relative w-[168px] h-[204px] shrink-0 -ml-6 first:ml-0 origin-bottom"
      style={{ zIndex: 1 }}
    >
      <div className="relative w-full h-full rounded-[28px] border border-[var(--color-hairline)] bg-[var(--color-surface)] shadow-soft overflow-hidden flex flex-col group-hover:shadow-soft-lg group-hover:border-[var(--color-hairline-strong)] transition-shadow">
        {/* banner / identity strip */}
        <div
          className="relative h-16 shrink-0"
          style={
            store.banner_url && !bannerFailed
              ? undefined
              : { background: `linear-gradient(135deg, ${accent}, ${accent}99)` }
          }
        >
          {store.banner_url && !bannerFailed && (
            <img
              src={store.banner_url}
              alt=""
              onError={() => setBannerFailed(true)}
              className="w-full h-full object-cover"
            />
          )}
          <div className="absolute inset-0 bg-gradient-to-t from-white/10 to-transparent" />

          <div className="relative">
            <button
              onClick={(e) => { e.stopPropagation(); setMenuOpen((v) => !v); }}
              aria-label={`Actions for ${store.name}`}
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              className="absolute right-1.5 top-1.5 p-1 rounded-md text-white/90 hover:text-white hover:bg-black/15 cursor-pointer opacity-0 group-hover:opacity-100 focus-visible:opacity-100 transition-opacity"
            >
              <MoreVertical size={15} />
            </button>
          </div>
        </div>

        {/* favicon badge, overlapping banner/body seam */}
        <div className="relative px-4">
          <div
            className="absolute -top-5 w-10 h-10 rounded-2xl bg-white shadow-soft border border-[var(--color-hairline)] flex items-center justify-center overflow-hidden"
            style={{ borderColor: accent + "55" }}
          >
            {store.logo_url && !faviconFailed ? (
              <img
                src={store.logo_url}
                alt=""
                onError={() => setFaviconFailed(true)}
                className="w-6 h-6 object-contain"
              />
            ) : store.kind === "developer" ? (
              <Code2 size={18} style={{ color: accent }} />
            ) : (
              <span className="font-[family-name:var(--font-display)] font-semibold text-sm" style={{ color: accent }}>
                {initial}
              </span>
            )}
          </div>
        </div>

        <div className="relative" ref={menuRef}>
          {menuOpen && (
            <div className="absolute right-3 top-1 w-36 bg-[var(--color-surface-raised)] border border-[var(--color-hairline)] rounded-xl shadow-soft-lg py-1 z-30">
              <button
                onClick={() => { setMenuOpen(false); onRefresh(store.id); }}
                className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 text-[var(--color-text-muted)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-surface-sunken)] cursor-pointer"
              >
                <RefreshCw size={12} /> Refresh
              </button>
              <button
                onClick={() => { setMenuOpen(false); onRequestRemove(store); }}
                className="w-full text-left px-3 py-1.5 text-xs flex items-center gap-2 text-[var(--color-signal-coral)] hover:bg-[var(--color-surface-sunken)] cursor-pointer"
              >
                <Trash2 size={12} /> Remove
              </button>
            </div>
          )}
        </div>

        <div className="px-4 pt-3 flex-1 min-h-0">
          <div className="font-medium text-sm leading-snug line-clamp-2 text-[var(--color-text-primary)]">{store.name}</div>
          <div className="text-[11px] text-[var(--color-text-faint)] mt-0.5 truncate">{store.domain}</div>
        </div>

        <div className="px-4 pb-3.5 pt-2 border-t border-[var(--color-hairline)] flex items-center justify-between">
          <StatusPill status={store.status} isBusy={isBusy} />
          {store.status === "ready" || store.status === "degraded" ? (
            <span className="font-[family-name:var(--font-mono)] text-[11px] text-[var(--color-text-muted)]">
              {store.product_count} {store.kind === "developer" ? "repos" : "items"}
            </span>
          ) : null}
        </div>
      </div>
    </motion.div>
  );
}

function StatusPill({ status, isBusy }: { status: Store["status"]; isBusy: boolean }) {
  if (isBusy) {
    return (
      <span className="flex items-center gap-1 text-[11px] text-[var(--color-primary-dim)]">
        <Loader2 size={11} className="animate-spin" /> {STATUS_LABEL[status]}
      </span>
    );
  }
  if (status === "ready") {
    return (
      <span className="flex items-center gap-1 text-[11px] text-[var(--color-signal-mint)]">
        <span className="w-1.5 h-1.5 rounded-full bg-[var(--color-signal-mint)]" /> Ready
      </span>
    );
  }
  if (status === "degraded") {
    return (
      <span className="flex items-center gap-1 text-[11px] text-[var(--color-signal-amber)]">
        <AlertTriangle size={11} /> Degraded
      </span>
    );
  }
  return (
    <span className="flex items-center gap-1 text-[11px] text-[var(--color-signal-coral)]">
      <AlertTriangle size={11} /> Failed
    </span>
  );
}
