import { QueryClient } from "@tanstack/react-query";
import { ApiRequestError } from "../api/client";

/** Server-state defaults: short staleness (live data arrives via SSE),
 * bounded retries with exponential backoff, and no retries for 4xx (a
 * retry can't fix a bad request). */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        retry: (failureCount, error) => {
          if (error instanceof ApiRequestError && error.status >= 400 && error.status < 500) return false;
          return failureCount < 2;
        },
        retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 8000),
        refetchOnWindowFocus: true,
      },
      mutations: { retry: false },
    },
  });
}
