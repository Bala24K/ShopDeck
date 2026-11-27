import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { MessageSquareText, Send } from "lucide-react";
import { GroundedAnswer } from "./GroundedAnswer";
import type { RAGResponse } from "./types";

/** "Ask about these products": a question box whose answer is grounded in
 * the knowledge documents generated from the products currently shown. */
export function AskPanel({ title, hint, placeholder, suggestions = [], ask, resetKey }: {
  title: string;
  hint: string;
  placeholder: string;
  suggestions?: string[];
  ask: (question: string) => Promise<RAGResponse>;
  /** changes when the product set changes, clearing a stale answer */
  resetKey?: string;
}) {
  const [question, setQuestion] = useState("");
  // The product set a question was asked about; an answer or error for an
  // older set is not shown once the results change.
  const [askedFor, setAskedFor] = useState<string | undefined>(undefined);
  const mutation = useMutation({ mutationFn: ask });
  const fresh = askedFor === (resetKey ?? "");
  const current = fresh ? mutation.data : undefined;
  const headingId = `ask-${title.replace(/\W+/g, "-").toLowerCase()}`;

  function submit(q: string) {
    const text = q.trim();
    if (text.length < 2 || mutation.isPending) return;
    setQuestion(text);
    setAskedFor(resetKey ?? "");
    mutation.mutate(text);
  }

  return (
    <section aria-labelledby={headingId} data-testid="ask-panel"
      className="mt-3 rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface-raised)] p-3 space-y-2">
      <div>
        <h3 id={headingId} className="text-sm font-medium inline-flex items-center gap-1.5">
          <MessageSquareText size={15} aria-hidden="true" className="text-[var(--color-primary)]" /> {title}
        </h3>
        <p className="text-[11px] text-[var(--color-text-muted)]">{hint}</p>
      </div>
      <form onSubmit={(e) => { e.preventDefault(); submit(question); }} className="flex gap-2">
        <label className="sr-only" htmlFor={`${headingId}-input`}>{title}</label>
        <input id={`${headingId}-input`} value={question} onChange={(e) => setQuestion(e.target.value)} placeholder={placeholder}
          maxLength={2000}
          className="flex-1 min-w-0 px-3 py-2 rounded-xl border border-[var(--color-hairline-strong)] bg-[var(--color-surface)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)]" />
        <button type="submit" disabled={mutation.isPending || question.trim().length < 2}
          className="px-3 py-2 rounded-xl bg-[var(--color-primary)] text-white text-sm font-medium inline-flex items-center gap-1 disabled:opacity-50 cursor-pointer">
          {mutation.isPending ? "Reading sources…" : <><Send size={14} aria-hidden="true" /> Ask</>}
        </button>
      </form>
      {suggestions.length > 0 && !current && !mutation.isPending && (
        <div className="flex flex-wrap gap-1.5">
          {suggestions.map((s) => (
            <button key={s} type="button" onClick={() => submit(s)}
              className="px-2 py-0.5 rounded-full border border-[var(--color-hairline-strong)] text-[11px] text-[var(--color-text-muted)] hover:bg-[var(--color-secondary-tint)] cursor-pointer">
              {s}
            </button>
          ))}
        </div>
      )}
      {mutation.isError && fresh && (
        <p role="alert" className="text-xs text-[var(--color-signal-coral)]">{mutation.error instanceof Error ? mutation.error.message : "The question could not be answered."}</p>
      )}
      {current && <GroundedAnswer response={current} />}
    </section>
  );
}
