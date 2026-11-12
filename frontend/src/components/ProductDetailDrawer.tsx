import { useRef, useState } from "react";
import { useDialog } from "../hooks/useDialog";
import { motion } from "framer-motion";
import { X, Heart, ExternalLink, BellRing, ImageOff, CheckCircle2, Star, GitFork, Circle } from "lucide-react";
import type { Product } from "../types";
import { asRepoAttributes } from "../types";
import { api, ApiRequestError } from "../api/client";
import { useToast } from "../context/ToastContext";
import { RedirectFlight } from "./effects/RedirectFlight";

interface ProductDetailDrawerProps {
  product: Product;
  onClose: () => void;
  onToggleSave: (product: Product) => void;
}

export function ProductDetailDrawer({ product, onClose, onToggleSave }: ProductDetailDrawerProps) {
  const panelRef = useDialog<HTMLDivElement>(onClose);
  const [activeImage, setActiveImage] = useState(0);
  const [flying, setFlying] = useState(false);
  const [alertEmail, setAlertEmail] = useState("");
  const [alertSubmitting, setAlertSubmitting] = useState(false);
  const [alertCreated, setAlertCreated] = useState(false);
  const viewButtonRef = useRef<HTMLButtonElement>(null);
  const toast = useToast();
  const repo = asRepoAttributes(product.raw_attributes);

  function handleViewOnStore() {
    if (flying) return;
    setFlying(true);
  }

  function handleArrived() {
    window.open(product.original_url, "_blank", "noopener,noreferrer");
    setTimeout(() => setFlying(false), 150);
  }

  async function handleCreateAlert(e: React.FormEvent) {
    e.preventDefault();
    if (!alertEmail.trim()) return;
    setAlertSubmitting(true);
    try {
      await api.createAlert(product.id, alertEmail.trim());
      setAlertCreated(true);
      toast.show("We'll email you when it's back", "success");
    } catch (err) {
      toast.show(err instanceof ApiRequestError ? err.message : "Couldn't create that alert", "error");
    } finally {
      setAlertSubmitting(false);
    }
  }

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
        aria-labelledby="product-drawer-title"
        tabIndex={-1}
        initial={{ x: "100%" }}
        animate={{ x: 0 }}
        exit={{ x: "100%" }}
        transition={{ type: "spring", stiffness: 300, damping: 30 }}
        className="relative w-full max-w-md h-full bg-[var(--color-canvas)] border-l border-[var(--color-hairline)] overflow-y-auto outline-none"
      >
        <div className="sticky top-0 flex justify-end p-4 bg-gradient-to-b from-[var(--color-canvas)] to-transparent z-10">
          <button onClick={onClose} aria-label="Close product details" className="p-1.5 rounded-full bg-white/80 backdrop-blur shadow-soft hover:bg-white text-[var(--color-text-primary)] cursor-pointer">
            <X size={18} />
          </button>
        </div>

        <div className="px-6 -mt-8">
          <div className="aspect-square rounded-[28px] overflow-hidden bg-[var(--color-surface-sunken)] relative shadow-soft">
            {product.images.length > 0 ? (
              <img src={product.images[activeImage]} alt={product.name} className="w-full h-full object-cover" />
            ) : (
              <div className="w-full h-full flex items-center justify-center text-[var(--color-text-faint)]">
                <ImageOff size={28} />
              </div>
            )}
          </div>

          {product.images.length > 1 && (
            <div className="flex gap-2 mt-3 overflow-x-auto">
              {product.images.map((img, i) => (
                <button
                  key={img + i}
                  onClick={() => setActiveImage(i)}
                  className={`w-14 h-14 shrink-0 rounded-2xl overflow-hidden border-2 transition-colors cursor-pointer ${
                    i === activeImage ? "border-[var(--color-primary)]" : "border-transparent opacity-60 hover:opacity-100"
                  }`}
                >
                  <img src={img} alt="" className="w-full h-full object-cover" />
                </button>
              ))}
            </div>
          )}

          <div className="mt-5">
            {product.brand && <p className="text-xs text-[var(--color-text-faint)] uppercase tracking-wide">{product.brand}</p>}
            <h2 className="font-[family-name:var(--font-display)] font-semibold text-xl mt-1 leading-snug text-[var(--color-text-primary)]">{product.name}</h2>
            <div className="flex items-center gap-3 mt-2">
              {repo ? (
                <div className="flex items-center gap-3 text-[var(--color-text-muted)]">
                  <span className="flex items-center gap-1 text-sm font-[family-name:var(--font-mono)]">
                    <Star size={14} className="fill-[var(--color-signal-amber)] text-[var(--color-signal-amber)]" />
                    {repo.stars.toLocaleString()}
                  </span>
                  <span className="flex items-center gap-1 text-sm font-[family-name:var(--font-mono)]">
                    <GitFork size={13} />
                    {repo.forks.toLocaleString()}
                  </span>
                  {repo.language && (
                    <span className="flex items-center gap-1 text-sm">
                      <Circle size={9} className="fill-[var(--color-primary)] text-[var(--color-primary)]" />
                      {repo.language}
                    </span>
                  )}
                </div>
              ) : (
                <span className="font-[family-name:var(--font-mono)] text-lg text-[var(--color-text-primary)]">
                  {product.price != null ? `${product.currency ?? "₹"}${product.price.toLocaleString()}` : "Price unavailable"}
                </span>
              )}
              {product.availability === "out_of_stock" && (
                <span className="text-xs font-medium px-2.5 py-0.5 rounded-full bg-[var(--color-signal-coral)]/12 text-[var(--color-signal-coral)]">
                  {repo ? "Archived" : "Out of stock"}
                </span>
              )}
              {product.availability === "in_stock" && !repo && (
                <span className="text-xs font-medium px-2.5 py-0.5 rounded-full bg-[var(--color-signal-mint)]/15 text-[#3f8f68]">
                  In stock
                </span>
              )}
            </div>

            {product.tags.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-3">
                {product.tags.map((tag) => (
                  <span key={tag} className="text-[11px] font-[family-name:var(--font-mono)] px-2.5 py-1 rounded-full bg-[var(--color-surface-sunken)] border border-[var(--color-hairline)] text-[var(--color-text-muted)]">
                    {tag}
                  </span>
                ))}
              </div>
            )}

            {product.description && (
              <p className="text-sm text-[var(--color-text-muted)] leading-relaxed mt-4">{product.description}</p>
            )}

            {product.variants.length > 0 && (
              <div className="mt-4">
                <p className="text-xs text-[var(--color-text-faint)] mb-2">Variants</p>
                <div className="flex flex-wrap gap-1.5">
                  {product.variants.map((v) => (
                    <span
                      key={v.id}
                      className={`text-xs px-2.5 py-1 rounded-xl border ${
                        v.availability === "out_of_stock"
                          ? "border-[var(--color-hairline)] text-[var(--color-text-faint)] line-through"
                          : "border-[var(--color-hairline-strong)] text-[var(--color-text-primary)]"
                      }`}
                    >
                      {v.label}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="flex gap-2 mt-6">
            <button
              onClick={() => onToggleSave(product)}
              className={`relative flex items-center justify-center gap-2 px-4 py-3 rounded-2xl border-2 text-sm font-medium transition-colors cursor-pointer ${
                product.is_saved
                  ? "border-[var(--color-signal-coral)] text-[var(--color-signal-coral)] bg-[var(--color-signal-coral)]/8"
                  : "border-[var(--color-hairline)] text-[var(--color-text-primary)] hover:border-[var(--color-hairline-strong)]"
              }`}
            >
              <Heart size={16} className={product.is_saved ? "fill-current" : ""} />
              {product.is_saved ? "Saved" : "Save"}
            </button>
            <button
              ref={viewButtonRef}
              onClick={handleViewOnStore}
              disabled={flying}
              className="flex-1 flex items-center justify-center gap-2 py-3 rounded-2xl bg-[var(--color-primary)] hover:bg-[var(--color-primary-dim)] text-white text-sm font-medium shadow-soft transition-colors cursor-pointer disabled:opacity-80"
            >
              {!flying && (<><ExternalLink size={16} /> {repo ? "View on GitHub" : "View on store"}</>)}
              {flying && "Opening…"}
            </button>
          </div>

          {product.availability === "out_of_stock" && !repo && (
            <div className="mt-4 p-4 rounded-2xl bg-[var(--color-surface)] border border-[var(--color-hairline)] shadow-soft">
              {alertCreated ? (
                <div className="flex items-center gap-2 text-sm text-[#3f8f68]">
                  <CheckCircle2 size={16} /> We'll email you when it's back in stock
                </div>
              ) : (
                <form onSubmit={handleCreateAlert}>
                  <div className="flex items-center gap-2 text-sm font-medium mb-2 text-[var(--color-text-primary)]">
                    <BellRing size={15} className="text-[var(--color-signal-amber)]" />
                    Notify me when this is back
                  </div>
                  <div className="flex gap-2">
                    <input
                      type="email"
                      required
                      value={alertEmail}
                      onChange={(e) => setAlertEmail(e.target.value)}
                      placeholder="you@example.com"
                      className="flex-1 bg-[var(--color-canvas)] border border-[var(--color-hairline)] rounded-xl px-3 py-2 text-sm outline-none focus:border-[var(--color-primary)] text-[var(--color-text-primary)]"
                    />
                    <button
                      type="submit"
                      disabled={alertSubmitting}
                      className="px-3 py-2 rounded-xl bg-[var(--color-secondary-tint)] hover:bg-[var(--color-secondary)]/40 text-[var(--color-text-primary)] text-sm font-medium transition-colors cursor-pointer disabled:opacity-50"
                    >
                      {alertSubmitting ? "…" : "Notify"}
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}

          <div className="h-8" />
        </div>
      </motion.div>

      {flying && viewButtonRef.current && (
        <RedirectFlight
          originRect={viewButtonRef.current.getBoundingClientRect()}
          thumbnail={product.images[0] || null}
          accentColor="var(--color-primary)"
          onArrived={handleArrived}
        />
      )}
    </div>
  );
}
