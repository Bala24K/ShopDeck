// Access-token storage for the API client. Kept in localStorage so a reload
// stays signed in; every access is guarded because storage can be blocked
// (private windows, disabled site data). The token is a bearer JWT issued by
// /auth/login or /auth/register.

const KEY = "shopdeck.access_token";
type Listener = (token: string | null) => void;

let memoryToken: string | null = null;
const listeners = new Set<Listener>();

function read(): string | null {
  try {
    return window.localStorage.getItem(KEY);
  } catch {
    return memoryToken;
  }
}

export function getToken(): string | null {
  return read() ?? memoryToken;
}

export function setToken(token: string | null): void {
  memoryToken = token;
  try {
    if (token) window.localStorage.setItem(KEY, token);
    else window.localStorage.removeItem(KEY);
  } catch {
    // storage unavailable: the in-memory copy still works for this tab
  }
  listeners.forEach((l) => l(token));
}

export function onTokenChange(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Called by the API client when the server rejects the current token. */
export function handleUnauthorized(): void {
  if (getToken()) setToken(null);
  window.dispatchEvent(new CustomEvent("shopdeck:unauthorized"));
}
