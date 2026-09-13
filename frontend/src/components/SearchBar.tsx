import { useState, useEffect, useRef } from "react";
import { Search, X, Loader2 } from "lucide-react";

interface SearchBarProps {
  onSearch: (query: string) => void;
  isSearching: boolean;
  disabled: boolean;
}

export function SearchBar({ onSearch, isSearching, disabled }: SearchBarProps) {
  const [value, setValue] = useState("");
  const debounceRef = useRef<number | null>(null);

  useEffect(() => {
    if (debounceRef.current) window.clearTimeout(debounceRef.current);
    if (!value.trim()) {
      onSearch("");
      return;
    }
    debounceRef.current = window.setTimeout(() => onSearch(value.trim()), 350);
    return () => {
      if (debounceRef.current) window.clearTimeout(debounceRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  return (
    <div
      className={`flex items-center gap-3 bg-[var(--color-surface)] border-2 rounded-2xl px-4 py-3.5 shadow-soft transition-colors ${
        disabled ? "border-[var(--color-hairline)] opacity-50" : "border-[var(--color-hairline)] focus-within:border-[var(--color-primary)]"
      }`}
    >
      {isSearching ? (
        <Loader2 size={18} className="text-[var(--color-primary)] animate-spin shrink-0" />
      ) : (
        <Search size={18} className="text-[var(--color-text-faint)] shrink-0" />
      )}
      <input
        value={value}
        onChange={(e) => setValue(e.target.value)}
        disabled={disabled}
        placeholder={disabled ? "Add a store to start searching your deck" : "What are you looking for?"}
        className="bg-transparent outline-none text-sm w-full placeholder:text-[var(--color-text-faint)] disabled:cursor-not-allowed text-[var(--color-text-primary)]"
      />
      {value && (
        <button onClick={() => setValue("")} className="text-[var(--color-text-faint)] hover:text-[var(--color-text-primary)] cursor-pointer shrink-0">
          <X size={16} />
        </button>
      )}
    </div>
  );
}
