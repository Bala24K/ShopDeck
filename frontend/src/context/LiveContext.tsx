import { createContext, useContext, type ReactNode } from "react";
import { useEventStream, type LiveState } from "../hooks/useEventStream";

const LiveContext = createContext<LiveState>("connecting");

export function LiveProvider({ children, enabled = true }: { children: ReactNode; enabled?: boolean }) {
  const state = useEventStream(enabled);
  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useLiveState(): LiveState {
  return useContext(LiveContext);
}

/** Polling interval to use for a query given the live state: none while the
 * event stream is delivering updates, `ms` otherwise (fallback). */
// eslint-disable-next-line react-refresh/only-export-components
export function useFallbackInterval(ms: number): number | false {
  return useLiveState() === "live" ? false : ms;
}
