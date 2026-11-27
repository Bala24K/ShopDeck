import { useState } from "react";
import { ApiRequestError, api, type TokenResponse } from "../api/client";

/** Email + password sign-in, with a switch to create an account. New
 * accounts are always ordinary users; roles are granted by an administrator. */
export function SignInForm({ onSignedIn, onCancel }: { onSignedIn: (t: TokenResponse) => void; onCancel?: () => void }) {
  const [mode, setMode] = useState<"signin" | "register">("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const token = mode === "signin" ? await api.login(email.trim(), password) : await api.register(email.trim(), password);
      onSignedIn(token);
    } catch (err) {
      setError(err instanceof ApiRequestError ? err.message : "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  }

  const title = mode === "signin" ? "Sign in to ShopDeck" : "Create your ShopDeck account";
  return (
    <form onSubmit={submit} aria-labelledby="signin-title" className="w-full max-w-sm space-y-3 rounded-2xl border border-[var(--color-hairline)] bg-[var(--color-surface)] p-6 shadow-sm">
      <h1 id="signin-title" className="font-[family-name:var(--font-display)] text-lg font-semibold">{title}</h1>
      <label className="block text-sm">
        <span className="block mb-1 text-[var(--color-text-muted)]">Email</span>
        <input type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)}
          className="w-full rounded-xl border border-[var(--color-hairline-strong)] px-3 py-2 bg-[var(--color-surface)]" />
      </label>
      <label className="block text-sm">
        <span className="block mb-1 text-[var(--color-text-muted)]">Password</span>
        <input type="password" required minLength={mode === "register" ? 8 : 6}
          autoComplete={mode === "signin" ? "current-password" : "new-password"}
          value={password} onChange={(e) => setPassword(e.target.value)}
          className="w-full rounded-xl border border-[var(--color-hairline-strong)] px-3 py-2 bg-[var(--color-surface)]" />
      </label>
      {error && <p role="alert" className="text-xs text-[var(--color-signal-coral)]">{error}</p>}
      <button type="submit" disabled={busy}
        className="w-full rounded-xl bg-[var(--color-primary)] py-2 text-sm font-medium text-white disabled:opacity-50 cursor-pointer">
        {busy ? "Please wait…" : mode === "signin" ? "Sign in" : "Create account"}
      </button>
      <div className="flex items-center justify-between text-xs">
        <button type="button" onClick={() => { setMode(mode === "signin" ? "register" : "signin"); setError(null); }}
          className="underline text-[var(--color-text-muted)] cursor-pointer">
          {mode === "signin" ? "Create an account" : "I already have an account"}
        </button>
        {onCancel && <button type="button" onClick={onCancel} className="text-[var(--color-text-muted)] cursor-pointer">Cancel</button>}
      </div>
    </form>
  );
}
