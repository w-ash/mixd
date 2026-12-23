import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import type { CacheTag } from "#/api/cache-tags";
import {
  type CachedCopies,
  type Change,
  showPendingWrite,
} from "#/api/optimistic-patch";
import { toasts } from "#/lib/toasts";

interface OptimisticWrite<T, R> {
  /** What the write changes, by entity id. */
  changes: ReadonlyMap<string, Change<T>>;
  send: () => Promise<R>;
  /** Title of the toast when the write fails. Without it, the caller reports. */
  errorLabel?: string;
  /** Gets the answer, and each entity as the server had it before the write. */
  onSaved?: (response: R, before: ReadonlyMap<string, T>) => void;
}

interface OptimisticWriteOptions {
  /** Writes with one queue name go out one at a time, in order. */
  queue: string;
  copies: CachedCopies;
  invalidates: readonly CacheTag[];
}

/**
 * Write to entities that the cache holds. The screen changes at once and goes
 * back if the write fails. A write carries all that it needs, so it can still
 * run, or be undone, after its component is gone.
 */
export function useOptimisticWrite<T extends { id: string }>({
  queue,
  copies,
  invalidates,
}: OptimisticWriteOptions) {
  const queryClient = useQueryClient();
  const { mutateAsync } = useMutation({
    scope: { id: queue },
    mutationFn: ({ send }: OptimisticWrite<T, unknown>) => send(),
    onMutate: ({ changes }) => showPendingWrite(queryClient, copies, changes),
    onSuccess: (response, { onSaved }, write) => {
      const before = write.confirm();
      onSaved?.(response, before);
    },
    onError: (error, { errorLabel }, write) => {
      write?.rollBack();
      if (errorLabel) toasts.error(errorLabel, error);
    },
    meta: { invalidates, suppressErrorToast: true },
  });

  return useCallback(
    <R>(write: OptimisticWrite<T, R>): Promise<unknown> => {
      // `onSaved` gets the answer of its own `send`.
      const saving = mutateAsync(write as OptimisticWrite<T, unknown>);
      // The toast has reported it.
      if (write.errorLabel) saving.catch(() => undefined);
      return saving;
    },
    [mutateAsync],
  );
}
