import { useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { Heart, ImageOff, Star, GitFork } from "lucide-react";
import type { Product } from "../types";
import { asRepoAttributes } from "../types";
import { Sparkle } from "./effects/Sparkle";
import { SaveBurst } from "./effects/SaveBurst";

interface ResultCardProps {
  item: { product: Product; store_name: string };
  onOpen: (product: Product) => void;
  onToggleSave: (product: Product) => void;
  index?: number;
  showSparkle?: boolean;
}

export function ResultCard({ item, onOpen, onToggleSave, index = 0, showSparkle = false }: ResultCardProps) {
  const { product, store_name } = item;
  const image = product.images[0];
  const repo = asRepoAttributes(product.raw_attributes);
  const [imageLoaded, setImageLoaded] = useState(false);
  const [burstKey, setBurstKey] = useState<number | null>(null);

  function handleHeartClick(e: React.MouseEvent) {
    e.stopPropagation();
    const wasSaved = product.is_saved;
    onToggleSave(product);
    if (!wasSaved) {
      setBurstKey(Date.now());
      window.setTimeout(() => setBurstKey(null), 750);
    }
  }

  return (
    <motion.div
      layout
      initial={{ opacity: 0, y: 14, scale: 0.96 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, y: -6, scale: 0.97 }}
      transition={{ duration: 0.32, delay: Math.min(index, 12) * 0.035, ease: [0.22, 1, 0.36, 1] }}
      onClick={() => onOpen(product)}
      role="button"
      tabIndex={0}
      aria-label={`${product.name} from ${store_name}`}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpen(product);
        }
      }}
      className="group relative cursor-pointer focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-primary)] bg-[var(--color-surface)] border border-[var(--color-hairline)] hover:border-[var(--color-primary)]/40 rounded-[26px] overflow-hidden shadow-soft hover:shadow-soft-lg transition-[box-shadow,border-color]"
    >
      {showSparkle && (
        <div className="absolute -top-2 -right-2 z-10 w-7 h-7">
          <Sparkle />
        </div>
      )}

      <div className="relative aspect-square bg-[var(--color-surface-sunken)] overflow-hidden">
        {image ? (
          <img
            src={image}
            alt={product.name}
            loading="lazy"
            onLoad={() => setImageLoaded(true)}
            className={`w-full h-full object-cover transition-opacity duration-500 ${imageLoaded ? "opacity-100" : "opacity-0"}`}
          />
        ) : (
          <div className="w-full h-full flex items-center justify-center text-[var(--color-text-faint)]">
            <ImageOff size={22} />
          </div>
        )}
        {product.availability === "out_of_stock" && (
          <div className="absolute top-2 left-2 px-2 py-0.5 rounded-full bg-[#382b4a]/75 backdrop-blur text-[10px] font-medium text-white">
            {repo ? "Archived" : "Out of stock"}
          </div>
        )}
        <button
          onClick={handleHeartClick}
          onKeyDown={(e) => e.stopPropagation()}
          aria-label={product.is_saved ? `Remove ${product.name} from saved` : `Save ${product.name}`}
          aria-pressed={product.is_saved}
          className="absolute top-2 right-2 w-8 h-8 rounded-full bg-white/90 backdrop-blur shadow-soft flex items-center justify-center hover:bg-white transition-colors cursor-pointer"
        >
          <motion.span
            key={product.is_saved ? "saved" : "unsaved"}
            initial={{ scale: 0.7 }}
            animate={{ scale: 1 }}
            transition={{ type: "spring", stiffness: 500, damping: 15 }}
            className="flex"
          >
            <Heart size={15} className={product.is_saved ? "fill-[var(--color-signal-coral)] text-[var(--color-signal-coral)]" : "text-[var(--color-text-muted)]"} />
          </motion.span>
          <AnimatePresence>{burstKey && <SaveBurst key={burstKey} />}</AnimatePresence>
        </button>
      </div>

      <div className="p-3.5">
        <div className="text-sm font-medium leading-snug line-clamp-2 text-[var(--color-text-primary)] group-hover:text-[var(--color-primary-dim)] transition-colors">
          {product.name}
        </div>
        {store_name && <div className="text-[11px] text-[var(--color-text-faint)] mt-1 truncate">{store_name}</div>}
        <div className="flex items-center justify-between mt-2">
          {repo ? (
            <div className="flex items-center gap-2.5 text-[var(--color-text-muted)]">
              <span className="flex items-center gap-1 text-xs font-[family-name:var(--font-mono)]">
                <Star size={12} className="fill-[var(--color-signal-amber)] text-[var(--color-signal-amber)]" />
                {repo.stars.toLocaleString()}
              </span>
              {repo.forks > 0 && (
                <span className="flex items-center gap-1 text-xs font-[family-name:var(--font-mono)]">
                  <GitFork size={11} />
                  {repo.forks.toLocaleString()}
                </span>
              )}
              {repo.language && (
                <span className="text-[11px] px-1.5 py-0.5 rounded-full bg-[var(--color-surface-sunken)]">{repo.language}</span>
              )}
            </div>
          ) : (
            <span className="font-[family-name:var(--font-mono)] text-sm text-[var(--color-text-primary)]">
              {product.price != null ? `${product.currency ?? "₹"}${product.price.toLocaleString()}` : "—"}
            </span>
          )}
        </div>
      </div>
    </motion.div>
  );
}
