import {
  type Mutation,
  MutationCache,
  QueryCache,
  QueryClient,
} from "@tanstack/react-query";

import { createMutationErrorHandler } from "#/lib/toasts";

import type { CacheTag } from "./cache-tags";
import { invalidateTags } from "./cache-tags";
import { API_ERROR_CODES, ApiError } from "./client";
import { showPendingWritesIn } from "./optimistic-patch";

// Type-register the shape of `meta` on mutations so callers get
// strongly-typed `meta: { errorLabel }` / `meta: { suppressErrorToast }`.
declare module "@tanstack/react-query" {
  interface Register {
    mutationMeta: {
      /** Toast title shown by the global MutationCache.onError handler. */
      errorLabel?: string;
      /** Skip the global toast (caller shows an inline error instead). */
      suppressErrorToast?: boolean;
      /**
       * Cache tags this write dirties. Stamped from the route by the orval
       * mutator (`cache-tags-mutator.ts`); set explicitly to override — either
       * to name a resource this route doesn't own, or to narrow to one member.
       */
      invalidates?: readonly CacheTag[];
      /** Route template the mutation was generated from. Stamped by the mutator. */
      route?: string;
      /**
       * Hold `mutateAsync` open until the invalidation's refetches land.
       *
       * Off by default, and that default matters: query-core awaits
       * `MutationCache.onSuccess` BEFORE the mutation's own `onSuccess`, so
       * awaiting unconditionally would put a round trip in front of every
       * optimistic dialog close in the app. Opt in only where "the screen must
       * be true before we say so" — the connector connect flows.
       */
      awaitInvalidation?: boolean;
    };
  }
}

/** Named staleTime presets by data volatility. */
export const STALE = {
  /** Tracks, active data — matches the global default (30s) */
  FAST: 30_000,
  /** Playlists (1 min) */
  MEDIUM: 60_000,
  /** Workflows (2 min) */
  SLOW: 2 * 60_000,
  /** Dashboard stats, connectors (5 min) */
  STATIC: 5 * 60_000,
} as const;

/**
 * `placeholderData` for a list: the rows on screen stay until the next answer.
 * An empty list does not stay, because "no matches" is no answer to a new search.
 */
export function keepPreviousRows<T extends { data: unknown }>(
  previous: T | undefined,
): T | undefined {
  const body = previous?.data as { data?: readonly unknown[] } | undefined;
  return body?.data?.length === 0 ? undefined : previous;
}

/** How often a page asks for details that are being looked up. */
const DETAILS_POLL_MS = 3_000;

/**
 * `refetchInterval` for a read of albums or artists. The first read starts the
 * lookup of what they lack, and the server says while it is in progress.
 */
export function whileDetailsPending(query: {
  state: { data?: { data: unknown } };
}): number | false {
  const body = query.state.data?.data as
    | { details_pending?: boolean }
    | undefined;
  return body?.details_pending ? DETAILS_POLL_MS : false;
}

type SettledMutation = Mutation<unknown, unknown, unknown, unknown>;

/** Whether a write is still to run after this one in its `scope`. */
function hasNextInQueue(client: QueryClient, mutation: SettledMutation) {
  const queue = mutation.options.scope?.id;
  return (
    queue !== undefined &&
    client
      .getMutationCache()
      .getAll()
      .some(
        (other) =>
          other !== mutation &&
          other.options.scope?.id === queue &&
          other.state.status === "pending",
      )
  );
}

export function createQueryClient(): QueryClient {
  /** The last write in a queue refreshes for all: a read before that hides the rest. */
  const refresh = async (mutation: SettledMutation) => {
    if (hasNextInQueue(client, mutation)) return;
    await invalidateTags(client, mutation.meta?.invalidates ?? []);
  };
  const client = new QueryClient({
    queryCache: new QueryCache({
      onSuccess: (_data, query) => showPendingWritesIn(client, query),
    }),
    mutationCache: new MutationCache({
      onError: createMutationErrorHandler(),
      // An optimistic write that fails refreshes too: it stopped the reads that
      // were out, and an earlier write in its queue can have left its refresh to
      // this one. By now it is rolled back, which would clear the invalidation.
      onSettled: (_data, error, _variables, _context, mutation) => {
        if (!error || !mutation.options.onMutate) return;
        void refresh(mutation).catch(() => undefined);
      },
      // Every write invalidates what it staled, from one place. Returning the
      // promise is what makes `mutateAsync` wait; see `awaitInvalidation`.
      onSuccess: (_data, _variables, _context, mutation) => {
        const settled = refresh(mutation);
        if (mutation.meta?.awaitInvalidation) return settled;
        // Not awaited here, so nothing else would catch a failed refetch.
        void settled.catch(() => undefined);
      },
    }),
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        retry: (failureCount, error) => {
          if (error instanceof ApiError) {
            // Don't retry infrastructure errors — they won't self-resolve
            if (
              error.code === API_ERROR_CODES.DATABASE_UNAVAILABLE ||
              error.code === API_ERROR_CODES.CONNECTOR_NOT_AVAILABLE
            ) {
              return false;
            }
            return error.status >= 500 && failureCount < 2;
          }
          return false;
        },
      },
    },
  });
  return client;
}
