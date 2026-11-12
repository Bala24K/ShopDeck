import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, ArrowUp, ArrowUpDown, RefreshCw } from "lucide-react";
import { api, ApiRequestError } from "../../api/client";
import type { CatalogueQuery, CatalogueRow, CatalogueSort, Store } from "../../types";
import { formatPrice, formatRelative } from "../../lib/format";

export const ROW_HEIGHT = 40;
const PAGE_SIZE = 200;

interface Props {
  stores: Store[];
}

const COLUMNS: { key: string; label: string; sort?: CatalogueSort; width: string; align?: "right" }[] = [
  { key: "name", label: "Product", sort: "name", width: "minmax(220px, 3fr)" },
  { key: "store", label: "Store", width: "minmax(120px, 1.2fr)" },
  { key: "price", label: "Price", sort: "price", width: "110px", align: "right" },
  { key: "availability", label: "Availability", width: "120px" },
  { key: "updated", label: "Updated", sort: "updated", width: "110px" },
];
const GRID_TEMPLATE = COLUMNS.map((c) => c.width).join(" ");

function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return debounced;
}

export function CatalogueTable({ stores }: Props) {
  const [search, setSearch] = useState("");
  const [storeId, setStoreId] = useState("");
  const [availability, setAvailability] = useState("");
  const [minPrice, setMinPrice] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [sort, setSort] = useState<CatalogueSort>("name");
  const [order, setOrder] = useState<"asc" | "desc">("asc");
  const [activeIndex, setActiveIndex] = useState(0);
  const debouncedSearch = useDebounced(search, 300);

  const query: CatalogueQuery = useMemo(() => ({
    q: debouncedSearch.trim() || undefined,
    storeId: storeId || undefined,
    availability: availability || undefined,
    minPrice: minPrice === "" ? undefined : Number(minPrice),
    maxPrice: maxPrice === "" ? undefined : Number(maxPrice),
    sort,
    order,
  }), [debouncedSearch, storeId, availability, minPrice, maxPrice, sort, order]);

  const catalogue = useInfiniteQuery({
    queryKey: ["catalogue", query],
    queryFn: ({ pageParam }) => api.catalogue(query, pageParam, PAGE_SIZE),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData, // keep showing the old rows while a new filter loads
  });

  const rows: CatalogueRow[] = useMemo(() => catalogue.data?.pages.flatMap((p) => p.items) ?? [], [catalogue.data]);
  const total = catalogue.data?.pages[0]?.total ?? null;
  const hasMore = Boolean(catalogue.hasNextPage);

  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: hasMore ? rows.length + 1 : rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 12,
  });
  const virtualItems = virtualizer.getVirtualItems();

  // Infinite loading: fetch the next keyset page when the loader row comes into view.
  const lastVisible = virtualItems.length ? virtualItems[virtualItems.length - 1].index : -1;
  useEffect(() => {
    if (lastVisible >= rows.length - 1 && hasMore && !catalogue.isFetchingNextPage) {
      catalogue.fetchNextPage();
    }
  }, [lastVisible, rows.length, hasMore, catalogue]);

  // Reset keyboard position when the result set changes.
  useEffect(() => setActiveIndex(0), [query]);

  function toggleSort(next: CatalogueSort) {
    if (sort === next) setOrder((o) => (o === "asc" ? "desc" : "asc"));
    else {
      setSort(next);
      setOrder(next === "updated" ? "desc" : "asc");
    }
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }

  function focusRow(index: number) {
    const clamped = Math.max(0, Math.min(index, rows.length - 1));
    setActiveIndex(clamped);
    virtualizer.scrollToIndex(clamped, { align: "auto" });
    requestAnimationFrame(() => {
      scrollRef.current?.querySelector<HTMLElement>(`[data-row-index="${clamped}"]`)?.focus();
    });
  }

  function onGridKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const page = Math.max(1, Math.floor((scrollRef.current?.clientHeight ?? 400) / ROW_HEIGHT) - 1);
    const moves: Record<string, number> = {
      ArrowDown: activeIndex + 1, ArrowUp: activeIndex - 1,
      PageDown: activeIndex + page, PageUp: activeIndex - page,
      Home: 0, End: rows.length - 1,
    };
    if (e.key in moves && rows.length) {
      e.preventDefault();
      focusRow(moves[e.key]);
    } else if (e.key === "Enter" && rows[activeIndex]) {
      e.preventDefault();
      window.open(rows[activeIndex].original_url, "_blank", "noopener,noreferrer");
    }
  }

  const sortIcon = (col: CatalogueSort) =>
    sort !== col ? <ArrowUpDown size={12} aria-hidden="true" className="opacity-40" />
      : order === "asc" ? <ArrowUp size={12} aria-hidden="true" /> : <ArrowDown size={12} aria-hidden="true" />;

  const inputCls = "rounded-lg border border-[var(--color-hairline)] bg-[var(--color-surface)] px-2 py-1.5 text-xs";

  return (
    <div className="pb-20">
      <div className="flex items-center justify-between mt-2">
        <h1 className="font-[family-name:var(--font-display)] font-semibold text-base">Catalogue</h1>
        <span className="text-xs text-[var(--color-text-muted)] tabular-nums" aria-live="polite">
          {catalogue.isFetching && !catalogue.isFetchingNextPage ? "Updating… " : ""}
          {total != null ? `${rows.length.toLocaleString()} of ${total.toLocaleString()} products` : ""}
        </span>
      </div>

      <form className="flex flex-wrap gap-2 mt-3 items-end" role="search" onSubmit={(e) => e.preventDefault()}>
        <label className="flex flex-col gap-0.5 text-xs grow min-w-48">
          <span className="text-[var(--color-text-muted)]">Search</span>
          <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Name, brand, description" className={inputCls} />
        </label>
        <label className="flex flex-col gap-0.5 text-xs">
          <span className="text-[var(--color-text-muted)]">Store</span>
          <select value={storeId} onChange={(e) => setStoreId(e.target.value)} className={inputCls}>
            <option value="">All stores</option>
            {stores.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-0.5 text-xs">
          <span className="text-[var(--color-text-muted)]">Availability</span>
          <select value={availability} onChange={(e) => setAvailability(e.target.value)} className={inputCls}>
            <option value="">Any</option>
            <option value="in_stock">In stock</option>
            <option value="out_of_stock">Out of stock</option>
            <option value="unknown">Unknown</option>
          </select>
        </label>
        <label className="flex flex-col gap-0.5 text-xs w-24">
          <span className="text-[var(--color-text-muted)]">Min price</span>
          <input type="number" min={0} value={minPrice} onChange={(e) => setMinPrice(e.target.value)} className={inputCls} />
        </label>
        <label className="flex flex-col gap-0.5 text-xs w-24">
          <span className="text-[var(--color-text-muted)]">Max price</span>
          <input type="number" min={0} value={maxPrice} onChange={(e) => setMaxPrice(e.target.value)} className={inputCls} />
        </label>
      </form>

      {catalogue.isError && (
        <div role="alert" className="mt-3 flex items-center gap-2 text-xs text-[var(--color-signal-coral)]">
          {catalogue.error instanceof ApiRequestError ? catalogue.error.message : "Couldn't load the catalogue."}
          <button onClick={() => catalogue.refetch()} className="inline-flex items-center gap-1 underline cursor-pointer">
            <RefreshCw size={12} aria-hidden="true" /> Try again
          </button>
        </div>
      )}

      <div
        role="grid"
        aria-label="Catalogue products"
        aria-rowcount={(total ?? rows.length) + 1}
        aria-busy={catalogue.isFetching}
        className="mt-3 rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] overflow-hidden text-xs"
        onKeyDown={onGridKeyDown}
      >
        <div role="row" aria-rowindex={1} className="grid bg-[var(--color-surface-sunken)] text-[var(--color-text-muted)] border-b border-[var(--color-hairline)]" style={{ gridTemplateColumns: GRID_TEMPLATE }}>
          {COLUMNS.map((col) => (
            <div
              key={col.key}
              role="columnheader"
              aria-sort={col.sort && sort === col.sort ? (order === "asc" ? "ascending" : "descending") : col.sort ? "none" : undefined}
              className={`px-3 py-2 font-medium ${col.align === "right" ? "text-right" : ""}`}
            >
              {col.sort ? (
                <button onClick={() => toggleSort(col.sort!)} className={`inline-flex items-center gap-1 cursor-pointer hover:text-[var(--color-text-primary)] ${col.align === "right" ? "flex-row-reverse" : ""}`}>
                  {col.label} {sortIcon(col.sort)}
                </button>
              ) : col.label}
            </div>
          ))}
        </div>

        <div ref={scrollRef} className="relative overflow-auto" style={{ height: "min(65vh, 640px)" }} data-testid="catalogue-scroll">
          {catalogue.isPending ? (
            <p className="p-6 text-center text-[var(--color-text-faint)]">Loading catalogue…</p>
          ) : rows.length === 0 && !catalogue.isError ? (
            <p className="p-6 text-center text-[var(--color-text-faint)]">No products match these filters.</p>
          ) : (
            <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
              {virtualItems.map((item) => {
                const row = rows[item.index];
                const style = { position: "absolute" as const, top: 0, left: 0, right: 0, height: item.size, transform: `translateY(${item.start}px)`, gridTemplateColumns: GRID_TEMPLATE };
                if (!row) {
                  return (
                    <div key="loader" role="row" style={style} className="grid items-center text-[var(--color-text-faint)]">
                      <div role="gridcell" className="px-3">{catalogue.isFetchingNextPage ? "Loading more…" : ""}</div>
                    </div>
                  );
                }
                const active = item.index === activeIndex;
                return (
                  <div
                    key={row.id}
                    role="row"
                    aria-rowindex={item.index + 2}
                    aria-selected={active}
                    data-row-index={item.index}
                    tabIndex={active ? 0 : -1}
                    onClick={() => setActiveIndex(item.index)}
                    onFocus={() => setActiveIndex(item.index)}
                    style={style}
                    className={`grid items-center border-b border-[var(--color-hairline)] outline-none ${active ? "bg-[var(--color-primary)]/8 ring-1 ring-inset ring-[var(--color-primary)]/40" : "hover:bg-[var(--color-surface-sunken)]"}`}
                  >
                    <div role="gridcell" className="px-3 truncate font-medium text-[var(--color-text-primary)]" title={row.name}>
                      {row.name}
                      {row.brand && <span className="ml-1.5 text-[var(--color-text-faint)] font-normal">{row.brand}</span>}
                    </div>
                    <div role="gridcell" className="px-3 truncate text-[var(--color-text-muted)]">{row.store_name}</div>
                    <div role="gridcell" className="px-3 text-right tabular-nums">{formatPrice(row.price, row.currency)}</div>
                    <div role="gridcell" className="px-3">
                      <span className={row.availability === "in_stock" ? "text-[#2f7a55]" : row.availability === "out_of_stock" ? "text-[#a3392d]" : "text-[var(--color-text-faint)]"}>
                        {row.availability.replace("_", " ")}
                      </span>
                    </div>
                    <div role="gridcell" className="px-3 text-[var(--color-text-muted)]" title={row.last_updated}>{formatRelative(row.last_updated)}</div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
      <p className="mt-2 text-[11px] text-[var(--color-text-faint)]">
        Keyboard: ↑/↓ move, PgUp/PgDn page, Home/End jump, Enter opens the product page.
      </p>
    </div>
  );
}
