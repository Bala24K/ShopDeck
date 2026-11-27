import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type TokenResponse } from "../api/client";
import { getToken, onTokenChange, setToken } from "./session";
import { AuthContext } from "./AuthContext";
import { SignInForm } from "./SignInForm";

/**
 * Decides whether the app can be shown:
 *  - the server enforces auth (any non-development deployment, or
 *    AUTH_REQUIRED=true) and there is no valid token -> sign-in screen;
 *  - otherwise the app, signed in or in anonymous local-development mode.
 * Any 401 from the API clears the token (session.handleUnauthorized), which
 * brings the sign-in screen back. Signing in or out drops all cached data
 * and remounts the app, so nothing from one account is shown to another.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [token, setTokenState] = useState<string | null>(() => getToken());
  const [dialog, setDialog] = useState(false);

  useEffect(() => onTokenChange((t) => {
    qc.clear();
    setTokenState(t);
  }), [qc]);

  const config = useQuery({ queryKey: ["auth-config"], queryFn: api.authConfig, staleTime: Infinity, retry: 1 });
  const me = useQuery({ queryKey: ["auth-me", token], queryFn: api.me, enabled: !!token, retry: false });

  const signedIn = useCallback((t: TokenResponse) => {
    setToken(t.access_token);
    setDialog(false);
  }, []);
  const signOut = useCallback(() => setToken(null), []);

  const required = config.data?.auth_required ?? false;
  const user = token && me.data ? me.data : null;
  const value = useMemo(() => ({ user, required, signOut, openSignIn: () => setDialog(true) }), [user, required, signOut]);

  if (config.isPending || (token && me.isPending)) {
    return <div role="status" className="min-h-screen grid place-items-center text-sm text-[var(--color-text-muted)]">Loading…</div>;
  }
  // If /auth/config itself fails, `required` stays false and the app shows;
  // protected calls then report their own errors, and a 401 signs out.
  if (required && !user) {
    return (
      <main className="min-h-screen grid place-items-center px-4 bg-[var(--color-canvas)]">
        <SignInForm onSignedIn={signedIn} />
      </main>
    );
  }
  return (
    <AuthContext.Provider value={value}>
      <div key={token ?? "anonymous"} className="contents">{children}</div>
      {dialog && (
        <div role="dialog" aria-modal="true" aria-label="Sign in" className="fixed inset-0 z-50 grid place-items-center bg-black/30 px-4"
          onKeyDown={(e) => { if (e.key === "Escape") setDialog(false); }}>
          <SignInForm onSignedIn={signedIn} onCancel={() => setDialog(false)} />
        </div>
      )}
    </AuthContext.Provider>
  );
}
