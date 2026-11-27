import { useCallback, useEffect, useState } from "react";
import { AnimatePresence } from "framer-motion";
import { WifiOff, AlertTriangle } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Header, type View } from "./components/Header";
import { DeckRow } from "./components/DeckRow";
import { AddStoreModal } from "./components/AddStoreModal";
import { ConfirmRemoveDialog } from "./components/ConfirmRemoveDialog";
import { SearchBar } from "./components/SearchBar";
import { ResultsGrid } from "./components/ResultsGrid";
import { ProductDetailDrawer } from "./components/ProductDetailDrawer";
import { SavedDrawer } from "./components/SavedDrawer";
import { RAGDrawer } from "./components/RAGDrawer";
import { AskPanel } from "./components/knowledge/AskPanel";
import { OpsDashboard } from "./components/ops/OpsDashboard";
import { CatalogueTable } from "./components/catalogue/CatalogueTable";
import { ResearchView } from "./components/research/ResearchView";
import { ToastProvider, useToast } from "./context/ToastContext";
import { LiveProvider, useFallbackInterval } from "./context/LiveContext";
import { api, ApiRequestError } from "./api/client";
import type { Store, Product, SearchResultItem } from "./types";

const MAX_STORES = 8;
const VIEWS: View[] = ["deck", "research", "operations", "catalogue"];

function viewFromHash(): View {
  const v = window.location.hash.replace(/^#\/?/, "") as View;
  return VIEWS.includes(v) ? v : "deck";
}

function AppInner() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [view, setView] = useState<View>(viewFromHash);

  useEffect(() => {
    const onHash = () => setView(viewFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const navigate = (next: View) => {
    window.location.hash = next === "deck" ? "" : `/${next}`;
    setView(next);
  };

  // Server state. Store progress arrives over the event stream; polling is the fallback.
  const storesQuery = useQuery({ queryKey: ["stores"], queryFn: api.listStores, refetchInterval: useFallbackInterval(5000) });
  const savedQuery = useQuery({ queryKey: ["saved"], queryFn: api.listSaved });
  const stores = storesQuery.data ?? [];
  const saved = savedQuery.data ?? [];

  const [showAddStore, setShowAddStore] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<Store | null>(null);

  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchResultItem[]>([]);
  const [storesSearched, setStoresSearched] = useState(0);
  const [isSearching, setIsSearching] = useState(false);

  const [activeProduct, setActiveProduct] = useState<Product | null>(null);
  const [showSaved, setShowSaved] = useState(false);
  const [showRAG, setShowRAG] = useState(false);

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

  const handleStoreAdded = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ["jobs"] });
  }, [queryClient]);

  const handleStoreUpdated = useCallback((updated: Store) => {
    if (updated.status === "ready") toast.show(`${updated.name} is ready -- ${updated.product_count} products indexed`, "success");
    if (updated.status === "degraded") toast.show(`${updated.name} added with some issues`, "info");
  }, [toast]);

  const refreshMutation = useMutation({
    mutationFn: (id: string) => api.refreshStore(id),
    onSuccess: (res) => {
      toast.show(res.deduplicated ? "A refresh is already queued for this store" : "Refresh queued", "info");
      queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (err) => toast.show(err instanceof ApiRequestError ? err.message : "Couldn't refresh that store", "error"),
  });

  const removeMutation = useMutation({
    mutationFn: (id: string) => api.removeStore(id),
    onSuccess: (_data, id) => {
      queryClient.setQueryData<Store[]>(["stores"], (prev) => prev?.filter((s) => s.id !== id));
      queryClient.invalidateQueries({ queryKey: ["catalogue"] });
      toast.show("Store removed", "info");
      setRemoveTarget(null);
    },
    onError: (err) => toast.show(err instanceof ApiRequestError ? err.message : "Couldn't remove that store", "error"),
  });

  async function handleToggleSave(product: Product) {
    const optimisticNext = !product.is_saved;
    const applyToggle = (p: Product) => (p.id === product.id ? { ...p, is_saved: optimisticNext } : p);

    setResults((prev) => prev.map((r) => (r.product.id === product.id ? { ...r, product: applyToggle(r.product) } : r)));
    setActiveProduct((prev) => (prev && prev.id === product.id ? { ...prev, is_saved: optimisticNext } : prev));

    try {
      if (optimisticNext) {
        await api.saveProduct(product.id);
        toast.show("Saved", "success");
      } else {
        await api.unsaveProduct(product.id);
      }
      queryClient.invalidateQueries({ queryKey: ["saved"] });
    } catch (err) {
      setResults((prev) => prev.map((r) => (r.product.id === product.id ? { ...r, product: { ...r.product, is_saved: product.is_saved } } : r)));
      setActiveProduct((prev) => (prev && prev.id === product.id ? { ...prev, is_saved: product.is_saved } : prev));
      toast.show(err instanceof ApiRequestError ? err.message : "Couldn't update saved items", "error");
    }
  }

  if (storesQuery.isPending) {
    return (
      <div className="min-h-screen flex items-center justify-center" role="status" aria-label="Loading">
        <div className="w-6 h-6 border-2 border-[var(--color-hairline-strong)] border-t-[var(--color-primary)] rounded-full animate-spin" />
      </div>
    );
  }

  if (storesQuery.isError && !storesQuery.data) {
    const unreachable = storesQuery.error instanceof ApiRequestError && storesQuery.error.status === 0;
    return (
      <div className="min-h-screen flex flex-col items-center justify-center gap-3 text-center px-4" role="alert">
        {unreachable ? <WifiOff size={28} className="text-[var(--color-text-faint)]" aria-hidden="true" /> : <AlertTriangle size={28} className="text-[var(--color-signal-coral)]" aria-hidden="true" />}
        <p className="text-sm font-medium">{unreachable ? "Can't reach the ShopDeck server" : "The server returned an error"}</p>
        <p className="text-xs text-[var(--color-text-faint)] max-w-xs">
          {unreachable
            ? "Make sure the backend is running (uvicorn app.main:app), then retry."
            : storesQuery.error instanceof Error ? storesQuery.error.message : "Unknown error"}
        </p>
        <button
          onClick={() => storesQuery.refetch()}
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
        view={view}
        onNavigate={navigate}
      />

      {storesQuery.isError && (
        <p role="status" className="mb-2 text-xs text-[var(--color-signal-amber)]">
          Showing the last loaded data — the server isn't responding right now.
        </p>
      )}

      <main>
        {view === "deck" && (
          <>
            <section aria-labelledby="deck-heading">
              <div className="flex items-baseline justify-between">
                <h1 id="deck-heading" className="font-[family-name:var(--font-display)] font-semibold text-base">Your Deck</h1>
              </div>
              <DeckRow
                stores={stores}
                maxStores={MAX_STORES}
                onAddStore={() => setShowAddStore(true)}
                onRefreshStore={(id) => refreshMutation.mutate(id)}
                onRequestRemove={setRemoveTarget}
              />
            </section>

            <section className="mt-2 pb-20" aria-label="Search">
              <SearchBar onSearch={setQuery} isSearching={isSearching} disabled={stores.length === 0} />
              {query && !isSearching && results.length > 0 && (
                <AskPanel
                  title="Ask about these results"
                  hint={`Answered from the ${Math.min(results.length, 200)} products found for “${query}”, using what your stores publish about them.`}
                  placeholder="e.g. Which of these is cotton and in stock in size L?"
                  suggestions={["Which is the cheapest in stock?", "What materials are these made of?"]}
                  resetKey={query}
                  ask={(q) => api.askProducts(q, results.slice(0, 200).map((r) => r.product.id))}
                />
              )}
              <ResultsGrid
                results={results}
                query={query}
                isSearching={isSearching}
                storesSearched={storesSearched}
                onOpenProduct={setActiveProduct}
                onToggleSave={handleToggleSave}
              />
            </section>
          </>
        )}
        {view === "operations" && <OpsDashboard stores={stores} />}
        {view === "catalogue" && <CatalogueTable stores={stores} />}
        {view === "research" && <ResearchView />}
      </main>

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
            onConfirm={() => removeMutation.mutate(removeTarget.id)}
            isRemoving={removeMutation.isPending}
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
      <LiveProvider>
        <AppInner />
      </LiveProvider>
    </ToastProvider>
  );
}
