import { useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { X, Link2, CheckCircle2, XCircle } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiRequestError } from "../api/client";
import type { Store } from "../types";
import { useDialog } from "../hooks/useDialog";
import { useFallbackInterval } from "../context/LiveContext";
import { Pinwheel } from "./mascot/Pinwheel";
import { PaperBoat } from "./mascot/PaperBoat";

interface AddStoreModalProps {
  onClose: () => void;
  onStoreAdded: (store: Store) => void;
  onStoreUpdated: (store: Store) => void;
}

const STAGE_ORDER: Store["status"][] = ["connecting", "scanning", "parsing", "normalizing", "indexing", "ready"];

const STAGE_LABEL: Record<string, string> = {
  connecting: "Connecting",
  scanning: "Scanning",
  parsing: "Parsing",
  normalizing: "Normalizing",
  indexing: "Indexing",
  ready: "Ready",
};

const BOAT_COLORS = ["#F7C9DD", "#A9D4EE", "#C9B6FF", "#FBE3A3", "#F7C9DD", "#B7E4C7"];

function stageIndexOf(status: Store["status"]): number {
  if (status === "pending") return 0;
  const i = STAGE_ORDER.indexOf(status);
  return i === -1 ? 0 : i;
}

const TERMINAL: Store["status"][] = ["ready", "degraded", "failed"];

export function AddStoreModal({ onClose, onStoreAdded, onStoreUpdated }: AddStoreModalProps) {
  const [url, setUrl] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [created, setCreated] = useState<Store | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reportedStatus = useRef<string | null>(null);
  const queryClient = useQueryClient();
  const panelRef = useDialog<HTMLDivElement>(onClose, !submitting);

  // Progress comes from the shared stores cache, which the event stream keeps
  // live; only while the stream is down does this fall back to polling.
  const fallback = useFallbackInterval(1000);
  const tracking = created !== null && !TERMINAL.includes(created.status);
  const { data: stores } = useQuery({
    queryKey: ["stores"],
    queryFn: api.listStores,
    enabled: created !== null,
    refetchInterval: tracking ? fallback : false,
  });
  const store = (created && stores?.find((s) => s.id === created.id)) || created;

  useEffect(() => {
    if (!store || !created) return;
    if (TERMINAL.includes(store.status) && reportedStatus.current !== store.status) {
      reportedStatus.current = store.status;
      setSubmitting(false);
      if (store.status !== created.status || store !== created) onStoreUpdated(store);
    }
  }, [store, created, onStoreUpdated]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!url.trim() || submitting) return;
    setError(null);
    setSubmitting(true);

    let normalizedUrl = url.trim();
    if (!/^https?:\/\//i.test(normalizedUrl)) normalizedUrl = `https://${normalizedUrl}`;

    try {
      const added = await api.addStore(normalizedUrl);
      queryClient.setQueryData<Store[]>(["stores"], (prev) => (prev ? [...prev.filter((s) => s.id !== added.id), added] : [added]));
      setCreated(added);
      onStoreAdded(added);
      if (added.status === "failed") {
        reportedStatus.current = "failed";
        setSubmitting(false);
      }
    } catch (err) {
      setSubmitting(false);
      setError(err instanceof ApiRequestError ? err.message : "Something went wrong adding this store");
    }
  }

  const stageIndex = store ? stageIndexOf(store.status) : -1;
  const isDone = store ? (store.status === "ready" || store.status === "degraded") : false;
  const isFailed = store?.status === "failed";
  const currentLabel = store ? STAGE_LABEL[STAGE_ORDER[Math.min(stageIndex, STAGE_ORDER.length - 1)]] : "";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        onClick={submitting ? undefined : onClose}
        className="absolute inset-0 bg-[#382b4a]/35 backdrop-blur-sm"
      />
      <motion.div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="add-store-title"
        tabIndex={-1}
        initial={{ opacity: 0, scale: 0.92, y: 16 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        exit={{ opacity: 0, scale: 0.94, y: 10 }}
        transition={{ type: "spring", stiffness: 280, damping: 24 }}
        className="relative w-full max-w-md bg-[var(--color-surface-raised)] border border-[var(--color-hairline)] rounded-[32px] shadow-soft-xl p-6 overflow-hidden"
      >
        <div className="flex items-center justify-between mb-5">
          <h2 id="add-store-title" className="font-[family-name:var(--font-display)] font-semibold text-lg text-[var(--color-text-primary)]">
            Add a store to your deck
          </h2>
          {!submitting && (
            <button onClick={onClose} aria-label="Close dialog" className="p-1 rounded-full text-[var(--color-text-faint)] hover:text-[var(--color-text-primary)] hover:bg-[var(--color-surface-sunken)] cursor-pointer">
              <X size={18} />
            </button>
          )}
        </div>

        {!store && (
          <form onSubmit={handleSubmit}>
            <label htmlFor="add-store-url" className="text-xs text-[var(--color-text-muted)] mb-1.5 block">Store URL</label>
            <div className="relative flex items-center gap-2 bg-[var(--color-surface)] border-2 border-[var(--color-hairline)] rounded-2xl px-3.5 py-3 focus-within:border-[var(--color-primary)] transition-colors overflow-hidden">
              <Link2 size={15} className="text-[var(--color-text-faint)] shrink-0" />
              <input
                id="add-store-url"
                data-autofocus
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://example-store.com or github.com/org"
                className="bg-transparent outline-none text-sm w-full placeholder:text-[var(--color-text-faint)] text-[var(--color-text-primary)]"
              />
              {url.trim() && (
                <motion.div
                  className="absolute bottom-0 left-0 h-[2px] bg-[var(--color-primary)]"
                  initial={{ width: "0%" }}
                  animate={{ width: "100%" }}
                  transition={{ duration: 1.4, repeat: Infinity, ease: "linear" }}
                  style={{ opacity: 0.5 }}
                />
              )}
            </div>
            {error && <p role="alert" className="text-xs text-[var(--color-signal-coral)] mt-2">{error}</p>}
            <button
              type="submit"
              disabled={!url.trim() || submitting}
              className="mt-4 w-full py-3 rounded-2xl bg-[var(--color-primary)] hover:bg-[var(--color-primary-dim)] disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium shadow-soft transition-colors cursor-pointer"
            >
              Add Store
            </button>
          </form>
        )}

        {store && !isFailed && (
          <div>
            <p className="sr-only" aria-live="polite">{isDone ? `${store.name} is ready` : `${currentLabel}`}</p>
            <div className="relative h-40 flex items-center justify-center">
              <Pinwheel size={92} spinning={!isDone} speedSeconds={isDone ? 999 : 1.1} />
              <AnimatePresence>
                {isDone && (
                  <motion.div
                    initial={{ scale: 0, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    transition={{ type: "spring", stiffness: 400, damping: 15, delay: 0.15 }}
                    className="absolute top-6 w-7 h-7 rounded-full bg-[var(--color-signal-mint)] flex items-center justify-center shadow-soft"
                  >
                    <CheckCircle2 size={16} className="text-white" />
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            <div className="relative h-16 -mt-2">
              <div className="absolute inset-x-0 top-1/2 h-8 -translate-y-1/2 rounded-full bg-gradient-to-r from-[var(--color-blue-tint)] via-[var(--color-blue)]/25 to-[var(--color-blue-tint)]" />
              <div className="relative h-full flex items-center justify-center overflow-hidden">
                <AnimatePresence mode="wait">
                  {!isDone ? (
                    <motion.div
                      key={STAGE_ORDER[stageIndex]}
                      initial={{ x: -70, opacity: 0, rotate: -6 }}
                      animate={{ x: 0, opacity: 1, rotate: 0, y: [0, -4, 0] }}
                      exit={{ x: 70, opacity: 0, rotate: 6 }}
                      transition={{
                        x: { duration: 0.45, ease: [0.32, 0.72, 0.35, 1] },
                        opacity: { duration: 0.3 },
                        y: { duration: 1.6, repeat: Infinity, ease: "easeInOut" },
                      }}
                      className="flex flex-col items-center gap-1"
                    >
                      <PaperBoat color={BOAT_COLORS[stageIndex]} size={46} />
                      <span className="text-xs font-medium text-[var(--color-text-primary)]">{currentLabel}…</span>
                    </motion.div>
                  ) : (
                    <motion.div
                      key="ready"
                      initial={{ x: -70, opacity: 0 }}
                      animate={{ x: 0, opacity: 1, y: [0, -4, 0] }}
                      transition={{
                        x: { duration: 0.45 },
                        y: { duration: 1.8, repeat: Infinity, ease: "easeInOut" },
                      }}
                      className="flex flex-col items-center gap-1"
                    >
                      <PaperBoat color="#B7E4C7" size={46} />
                      <span className="text-xs font-medium text-[#3f8f68]">
                        {store.status === "degraded" ? "Ready (with issues)" : "Ready"}
                      </span>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            </div>

            <div className="flex items-center justify-center gap-1.5 mt-2">
              {STAGE_ORDER.map((s, i) => (
                <div
                  key={s}
                  className="h-1.5 rounded-full transition-all duration-300"
                  style={{
                    width: i === stageIndex && !isDone ? 18 : 6,
                    background: i < stageIndex || isDone ? "var(--color-signal-mint)" : i === stageIndex ? "var(--color-primary)" : "var(--color-hairline-strong)",
                  }}
                />
              ))}
            </div>

            {store.status === "degraded" && (
              <p className="text-xs text-[var(--color-signal-amber)] text-center mt-3">{store.status_detail}</p>
            )}

            {isDone && (
              <button
                onClick={onClose}
                className="mt-5 w-full py-3 rounded-2xl bg-[var(--color-surface-sunken)] hover:bg-[var(--color-hairline)] text-[var(--color-text-primary)] text-sm font-medium transition-colors cursor-pointer"
              >
                Done
              </button>
            )}
          </div>
        )}

        {isFailed && store && (
          <div className="flex flex-col items-center text-center py-4">
            <div className="w-14 h-14 rounded-full bg-[var(--color-signal-coral)]/12 flex items-center justify-center mb-3">
              <XCircle size={26} className="text-[var(--color-signal-coral)]" />
            </div>
            <p className="text-sm font-medium text-[var(--color-text-primary)]">Couldn't add this store</p>
            <p className="text-xs text-[var(--color-text-muted)] mt-1 max-w-xs">{store.status_detail}</p>
            <button
              onClick={onClose}
              className="mt-5 w-full py-3 rounded-2xl bg-[var(--color-surface-sunken)] hover:bg-[var(--color-hairline)] text-[var(--color-text-primary)] text-sm font-medium transition-colors cursor-pointer"
            >
              Close
            </button>
          </div>
        )}
      </motion.div>
    </div>
  );
}
