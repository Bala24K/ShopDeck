import { useEffect, useState, useCallback } from "react";
import { AnimatePresence } from "framer-motion";
import { WifiOff } from "lucide-react";
import { Header } from "./components/Header";
import { DeckRow } from "./components/DeckRow";
import { AddStoreModal } from "./components/AddStoreModal";
import { ConfirmRemoveDialog } from "./components/ConfirmRemoveDialog";
import { SearchBar } from "./components/SearchBar";
import { ResultsGrid } from "./components/ResultsGrid";
import { ProductDetailDrawer } from "./components/ProductDetailDrawer";
import { SavedDrawer } from "./components/SavedDrawer";
import { RAGDrawer } from "./components/RAGDrawer";
import { ToastProvider, useToast } from "./context/ToastContext";
import { api, ApiRequestError } from "./api/client";
import type { Store, Product, SearchResultItem, SavedProductEntry } from "./types";

const MAX_STORES = 8;

function AppInner() {
  const toast = useToast();

  const [stores, setStores] = useState<Store[]>([]);
  const [storesLoaded, setStoresLoaded] = useState(false);
  const [backendUnreachable, setBackendUnreachable] = useState(false);

  const [showAddStore, setShowAddStore] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<Store | null>(null);
  const [isRemoving, setIsRemoving] = useState(false);

  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResultItem[]>([]);
  const [storesSearched, setStoresSearched] = useState(0);
  const [isSearching, setIsSearching] = useState(false);

  const [activeProduct, setActiveProduct] = useState<Product | null>(null);
  const [saved, setSaved] = useState<SavedProductEntry[]>([]);
  const [showSaved, setShowSaved] = useState(false);
  const [showRAG, setShowRAG] = useState(false);

  const loadStores = useCallback(async () => {
    try {
      const data = await api.listStores();
      setStores(data);
      setBackendUnreachable(false);
    } catch (err) {
      if (err instanceof ApiRequestError && err.status === 0) setBackendUnreachable(true);
    } finally {
      setStoresLoaded(true);
    }
  }, []);

  const loadSaved = useCallback(async () => {
    try {
      setSaved(await api.listSaved());
    } catch {
      // non-critical -- saved panel just stays empty until next successful load
    }
  }, []);

  useEffect(() => {
    loadStores();
    loadSaved();
  }, [loadStores, loadSaved]);

  useEffect(() => {
    if (!query) {
      setResults([]);
      return;
    }
    let cancelled = false;
    setIsSearching(true);
    api
      .search(query)
      .then((res) => {
        if (cancelled) return;
        setResults(res.results);
        setStoresSearched(res.stores_searched);
      })
      .catch((err) => {
        if (cancelled) return;
        toast.show(err instanceof ApiRequestError ? err.message : "Search failed", "error");
        setResults([]);
      })
      .finally(() => {
        if (!cancelled) setIsSearching(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);

  function handleStoreAdded(store: Store) {
    setStores((prev) => [...prev, store]);
  }

  function handleStoreUpdated(updated: Store) {
    setStores((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
    if (updated.status === "ready") toast.show(`${updated.name} is ready -- ${updated.product_count} products indexed`, "success");
    if (updated.status === "degraded") toast.show(`${updated.name} added with some issues`, "info");
  }

  async function handleRefreshStore(id: string) {
    try {
      await api.refreshStore(id);
      toast.show("Refreshing store...", "info");
      let attempts = 0;
      const interval = setInterval(async () => {
        attempts += 1;
        const updated = await api.listStores();
        const match = updated.find((s) => s.id === id);
        if (match) setStores((prev) => prev.map((s) => (s.id === id ? match : s)));
        if (!match || match.status === "ready" || match.status === "degraded" || match.status === "failed" || attempts > 15) {
          clearInterval(interval);
        }
      }, 700);
    } catch (err) {
      toast.show(err instanceof ApiRequestError ? err.message : "Couldn't refresh that store", "error");
    }
  }

  async function handleConfirmRemove() {
    if (!removeTarget) return;
    setIsRemoving(true);
    try {
      await api.removeStore(removeTarget.id);
      setStores((prev) => prev.filter((s) => s.id !== removeTarget.id));
      toast.show("Store removed", "info");
      setRemoveTarget(null);
    } catch (err) {
      toast.show(err instanceof ApiRequestError ? err.message : "Couldn't remove that store", "error");
    } finally {
      setIsRemoving(false);
    }
  }

  async function handleToggleSave(product: Product) {
    const optimisticNext = !product.is_saved;
    const applyToggle = (p: Product) => (p.id === product.id ? { ...p, is_saved: optimisticNext } : p);

    setResults((prev) => prev.map((r) => ({ ...r, product: applyToggle(r.product) })));
    setActiveProduct((prev) => (prev && prev.id === product.id ? { ...prev, is_saved: optimisticNext } : prev));

    try {
      if (optimisticNext) {
        await api.saveProduct(product.id);
        toast.show("Saved", "success");
      } else {
        await api.unsaveProduct(product.id);
      }
      loadSaved();
    } catch (err) {
      setResults((prev) => prev.map((r) => ({ ...r, product: r.product.id === product.id ? { ...r.product, is_saved: product.is_saved } : r.product })));
      setActiveProduct((prev) => (prev && prev.id === product.id ? { ...prev, is_saved: product.is_saved } : prev));
      toast.show(err instanceof ApiRequestError ? err.message : "Couldn't update saved items", "error");
    }
  }

  if (!storesLoaded) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="w-6 h-6 border-2 border-[var(--color-hairline-strong)] border-t-[var(--color-primary)] rounded-full animate-spin" />
      </div>
    );
  }

  if (backendUnreachable) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center gap-3 text-center px-4">
        <WifiOff size={28} className="text-[var(--color-text-faint)]" />
        <p className="text-sm font-medium">Can't reach the ShopDeck server</p>
        <p className="text-xs text-[var(--color-text-faint)] max-w-xs">
          Make sure the backend is running (uvicorn app.main:app), then reload this page.
        </p>
        <button
          onClick={() => { setStoresLoaded(false); loadStores(); }}
          className="mt-2 px-4 py-2.5 rounded-2xl bg-[var(--color-primary)] hover:bg-[var(--color-primary-dim)] text-white text-sm font-medium shadow-soft transition-colors cursor-pointer"
        >
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="min-h-screen max-w-5xl mx-auto px-5">
      <Header
        storeCount={stores.length}
        maxStores={MAX_STORES}
        savedCount={saved.length}
        onOpenSaved={() => setShowSaved(true)}
        onOpenRAG={() => setShowRAG(true)}
      />

      <section>
        <div className="flex items-baseline justify-between">
          <h1 className="font-[family-name:var(--font-display)] font-semibold text-base">Your Deck</h1>
        </div>
        <DeckRow
          stores={stores}
          maxStores={MAX_STORES}
          onAddStore={() => setShowAddStore(true)}
          onRefreshStore={handleRefreshStore}
          onRequestRemove={setRemoveTarget}
        />
      </section>

      <section className="mt-2 pb-20">
        <SearchBar onSearch={setQuery} isSearching={isSearching} disabled={stores.length === 0} />
        <ResultsGrid
          results={results}
          query={query}
          isSearching={isSearching}
          storesSearched={storesSearched}
          onOpenProduct={setActiveProduct}
          onToggleSave={handleToggleSave}
        />
      </section>

      <AnimatePresence>
        {showAddStore && (
          <AddStoreModal
            onClose={() => setShowAddStore(false)}
            onStoreAdded={handleStoreAdded}
            onStoreUpdated={handleStoreUpdated}
          />
        )}
      </AnimatePresence>

      <AnimatePresence>
        {removeTarget && (
          <ConfirmRemoveDialog
            store={removeTarget}
            onCancel={() => setRemoveTarget(null)}
            onConfirm={handleConfirmRemove}
            isRemoving={isRemoving}
          />
        )}
      </AnimatePresence>

      <AnimatePresence>
        {activeProduct && (
          <ProductDetailDrawer
            product={activeProduct}
            onClose={() => setActiveProduct(null)}
            onToggleSave={handleToggleSave}
          />
        )}
      </AnimatePresence>

      <AnimatePresence>
        {showSaved && (
          <SavedDrawer
            saved={saved}
            onClose={() => setShowSaved(false)}
            onOpenProduct={setActiveProduct}
            onToggleSave={handleToggleSave}
          />
        )}
      </AnimatePresence>

      <RAGDrawer
        isOpen={showRAG}
        onClose={() => setShowRAG(false)}
      />
    </div>
  );
}

export default function App() {
  return (
    <ToastProvider>
      <AppInner />
    </ToastProvider>
  );
}
