import { useState } from "react";
import { useDialog } from "../hooks/useDialog";
import { motion, AnimatePresence } from "framer-motion";
import { X, Sparkles, Send, FileText } from "lucide-react";
import { api } from "../api/client";
import { GroundedAnswer } from "./knowledge/GroundedAnswer";
import type { AskScope, RAGResponse } from "./knowledge/types";

const SCOPES: { key: AskScope; label: string }[] = [
  { key: "all", label: "Everything" },
  { key: "deck", label: "My deck products" },
  { key: "research", label: "Research listings" },
  { key: "documents", label: "Uploaded documents" },
];

interface RAGDrawerProps {
  isOpen: boolean;
  onClose: () => void;
}

export function RAGDrawer({ isOpen, onClose }: RAGDrawerProps) {
  const panelRef = useDialog<HTMLDivElement>(onClose, true, isOpen);
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [response, setResponse] = useState<RAGResponse | null>(null);
  const [scope, setScope] = useState<AskScope>("all");
  const [error, setError] = useState<string | null>(null);

  // Document ingestion form state
  const [docTitle, setDocTitle] = useState("");
  const [docContent, setDocContent] = useState("");
  const [ingesting, setIngesting] = useState(false);
  const [ingestSuccess, setIngestSuccess] = useState<string | null>(null);

  async function handleAsk(e: React.FormEvent) {
    e.preventDefault();
    if (!question.trim() || loading) return;
    setLoading(true);
    setError(null);
    try {
      const data = await api.askRAG(question, 6, scope);
      setResponse(data);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to query GenAI RAG engine");
    } finally {
      setLoading(false);
    }
  }

  async function handleIngest(e: React.FormEvent) {
    e.preventDefault();
    if (!docTitle.trim() || !docContent.trim() || ingesting) return;
    setIngesting(true);
    setIngestSuccess(null);
    try {
      await api.ingestText(docTitle, docContent, `${docTitle.toLowerCase().replace(/\s+/g, "_")}.txt`);
      setIngestSuccess(`"${docTitle}" indexed into PostgreSQL vector database.`);
      setDocTitle("");
      setDocContent("");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Document ingestion failed");
    } finally {
      setIngesting(false);
    }
  }

  return (
    <AnimatePresence>
      {isOpen && (
        <div className="fixed inset-0 z-50 overflow-hidden flex justify-end">
          {/* Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-black/30 backdrop-blur-xs"
          />

          {/* Drawer Panel */}
          <motion.div
            ref={panelRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="rag-drawer-title"
            tabIndex={-1}
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", damping: 28, stiffness: 280 }}
            className="relative w-full max-w-xl bg-white shadow-2xl z-10 flex flex-col h-full overflow-hidden border-l border-[var(--color-border)]"
          >
            {/* Header */}
            <div className="px-6 py-4 border-b border-[var(--color-border)] flex items-center justify-between bg-[var(--color-surface)]">
              <div className="flex items-center gap-2">
                <Sparkles className="text-[var(--color-primary)] w-5 h-5" />
                <h2 id="rag-drawer-title" className="font-[family-name:var(--font-display)] font-semibold text-lg text-[var(--color-text-primary)]">
                  GenAI & Grounded RAG
                </h2>
              </div>
              <button
                onClick={onClose}
                aria-label="Close AI assistant"
                className="p-1.5 rounded-lg text-[var(--color-text-muted)] hover:bg-[var(--color-secondary-tint)] transition-colors cursor-pointer"
              >
                <X size={18} />
              </button>
            </div>

            {/* Scrollable Content */}
            <div className="flex-1 overflow-y-auto p-6 space-y-6">
              {/* Question Input */}
              <form onSubmit={handleAsk} className="space-y-3">
                <label className="block text-xs font-semibold uppercase tracking-wider text-[var(--color-text-muted)]">
                  Ask about your products and documents
                </label>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    placeholder="e.g. Which of my saved tees is 100% cotton?"
                    className="flex-1 px-4 py-2.5 rounded-xl border border-[var(--color-border)] focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)] text-sm"
                  />
                  <button
                    type="submit"
                    disabled={loading || !question.trim()}
                    className="px-4 py-2.5 bg-[var(--color-primary)] text-white rounded-xl font-medium text-sm flex items-center gap-1.5 hover:opacity-90 disabled:opacity-50 cursor-pointer"
                  >
                    {loading ? "Synthesizing..." : <><Send size={15} /> Ask</>}
                  </button>
                </div>
                <div role="radiogroup" aria-label="Search in" className="flex flex-wrap gap-1.5">
                  {SCOPES.map((o) => (
                    <button key={o.key} type="button" role="radio" aria-checked={scope === o.key} onClick={() => setScope(o.key)}
                      className={`px-2.5 py-1 rounded-full text-[11px] border cursor-pointer ${scope === o.key ? "bg-[var(--color-primary)] text-white border-[var(--color-primary)]" : "border-[var(--color-border)] text-[var(--color-text-muted)]"}`}>
                      {o.label}
                    </button>
                  ))}
                </div>
                <p className="text-[11px] text-[var(--color-text-faint)]">
                  Deck products and research listings are turned into documents automatically after each store refresh and search.
                </p>
              </form>

              {error && (
                <div className="p-3 bg-red-50 text-red-700 text-xs rounded-xl border border-red-200">
                  {error}
                </div>
              )}

              {response && <GroundedAnswer response={response} defaultShowEvidence />}

              {/* Ingest Document Section */}
              <div className="pt-4 border-t border-[var(--color-border)] space-y-3">
                <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-[var(--color-text-muted)]">
                  <FileText size={14} />
                  Ingest Enterprise Document
                </div>

                <form onSubmit={handleIngest} className="space-y-3">
                  <input
                    type="text"
                    value={docTitle}
                    onChange={(e) => setDocTitle(e.target.value)}
                    placeholder="Document Title (e.g. Q3 R&D Roadmap)"
                    className="w-full px-3 py-2 text-xs rounded-xl border border-[var(--color-border)] focus:outline-none focus:ring-1 focus:ring-[var(--color-primary)]"
                  />
                  <textarea
                    rows={3}
                    value={docContent}
                    onChange={(e) => setDocContent(e.target.value)}
                    placeholder="Paste text or markdown content..."
                    className="w-full px-3 py-2 text-xs rounded-xl border border-[var(--color-border)] focus:outline-none focus:ring-1 focus:ring-[var(--color-primary)] font-[family-name:var(--font-mono)]"
                  />
                  <button
                    type="submit"
                    disabled={ingesting || !docTitle.trim() || !docContent.trim()}
                    className="w-full py-2 bg-[var(--color-secondary-tint)] text-[var(--color-text-primary)] hover:bg-[var(--color-primary)] hover:text-white transition-colors text-xs font-medium rounded-xl cursor-pointer disabled:opacity-50"
                  >
                    {ingesting ? "Chunking & Vector Indexing..." : "Parse, Chunk & Index with pgvector"}
                  </button>
                  {ingestSuccess && (
                    <p className="text-xs text-emerald-600 font-medium">{ingestSuccess}</p>
                  )}
                </form>
              </div>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
