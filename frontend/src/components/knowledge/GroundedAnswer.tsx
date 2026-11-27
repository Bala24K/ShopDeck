import { useState } from "react";
import { BookOpen, ChevronDown, ChevronUp, ExternalLink, ShieldAlert, ShieldCheck } from "lucide-react";
import { KIND_LABELS, SECTION_LABELS, type RAGResponse } from "./types";

/** Renders a RAG answer with its verified citations (linked to the product
 * page for product sources) and the retrieved evidence kept separate. */
export function GroundedAnswer({ response, defaultShowEvidence = false }: { response: RAGResponse; defaultShowEvidence?: boolean }) {
  const [showEvidence, setShowEvidence] = useState(defaultShowEvidence);
  const cited = new Map(response.citations.map((c) => [c.source_index, c]));
  const uniqueCitations = [...cited.values()];

  return (
    <div data-testid="grounded-answer" className="rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] p-4 space-y-3">
      <div className="flex items-center justify-between gap-2 text-[11px] text-[var(--color-text-faint)]">
        {response.grounded ? (
          <span className="inline-flex items-center gap-1 text-[#2f8f62] font-medium"><ShieldCheck size={13} aria-hidden="true" /> Grounded in {uniqueCitations.length} source{uniqueCitations.length === 1 ? "" : "s"}</span>
        ) : (
          <span className="inline-flex items-center gap-1 text-[var(--color-signal-amber)] font-medium"><ShieldAlert size={13} aria-hidden="true" /> No supporting source found</span>
        )}
        <span>{Math.round(response.latency_ms)} ms · {response.model_used}</span>
      </div>

      <p className="text-sm leading-relaxed whitespace-pre-wrap">{response.answer}</p>
      {response.warning && <p role="note" className="text-[11px] text-[var(--color-signal-amber)]">{response.warning}</p>}

      {uniqueCitations.length > 0 && (
        <ol aria-label="Sources" className="flex flex-wrap gap-1.5 pt-2 border-t border-[var(--color-hairline)]">
          {uniqueCitations.map((c) => (
            <li key={c.source_index}>
              {c.source_uri ? (
                <a href={c.source_uri} target="_blank" rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] bg-[var(--color-secondary-tint)] hover:underline">
                  [{c.source_index}] {c.document_title} <ExternalLink size={11} aria-hidden="true" />
                  <span className="sr-only">(opens the {KIND_LABELS[c.source_kind].toLowerCase()} page)</span>
                </a>
              ) : (
                <span className="inline-flex px-2 py-0.5 rounded-md text-[11px] bg-[var(--color-secondary-tint)]">
                  [{c.source_index}] {c.document_title}{c.page_number ? ` (p.${c.page_number})` : ""}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}

      {response.evidence.length > 0 && (
        <div>
          <button type="button" onClick={() => setShowEvidence((v) => !v)} aria-expanded={showEvidence}
            className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--color-primary)] cursor-pointer">
            <BookOpen size={13} aria-hidden="true" />
            {showEvidence ? "Hide retrieved evidence" : `Show ${response.evidence.length} retrieved passages`}
            {showEvidence ? <ChevronUp size={13} aria-hidden="true" /> : <ChevronDown size={13} aria-hidden="true" />}
          </button>
          {showEvidence && (
            <ul className="mt-2 space-y-2 max-h-72 overflow-y-auto">
              {response.evidence.map((e) => (
                <li key={e.chunk_id} className="rounded-xl border border-[var(--color-hairline)] bg-[var(--color-surface-raised)] p-2.5 text-[11px] space-y-1">
                  <div className="flex justify-between gap-2 font-medium">
                    <span>[{e.source_index}] {e.document_title}</span>
                    <span className="text-[var(--color-text-faint)] whitespace-nowrap">
                      {KIND_LABELS[e.source_kind]}{e.section ? ` · ${SECTION_LABELS[e.section] ?? e.section}` : ""}
                      {cited.has(e.source_index) ? " · cited" : ""}
                    </span>
                  </div>
                  <p className="text-[var(--color-text-muted)] whitespace-pre-wrap">{stripHeader(e)}</p>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

// Product chunks start with a "<product> · <source> · <section>" header line
// that is already shown above the passage.
function stripHeader(e: RAGResponse["evidence"][number]): string {
  if (e.source_kind === "upload") return e.content;
  const nl = e.content.indexOf("\n");
  return nl > 0 ? e.content.slice(nl + 1) : e.content;
}
