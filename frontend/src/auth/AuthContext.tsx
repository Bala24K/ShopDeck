import { createContext, useContext } from "react";
import type { AuthUser } from "../api/client";

export interface AuthState {
  /** The signed-in account, or null (anonymous local-development mode). */
  user: AuthUser | null;
  /** The server requires a token for everything that touches user data. */
  required: boolean;
  signOut: () => void;
  openSignIn: () => void;
}

export const AuthContext = createContext<AuthState>({ user: null, required: false, signOut: () => {}, openSignIn: () => {} });

export function useAuth(): AuthState {
  return useContext(AuthContext);
}
