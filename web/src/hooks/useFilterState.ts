import { useCallback } from "react";

import { useUrlParams } from "#/hooks/useUrlParams";

interface UseFilterStateOptions {
  /** Called on every mutation so callers can reset page-scoped state
   *  (e.g., drop the multi-select). */
  onMutate?: () => void;
}

/** Write filters into `params`. `null` and "" delete one. The page starts over. */
export function applyFilters(
  params: URLSearchParams,
  updates: Record<string, string | null>,
) {
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === "") params.delete(key);
    else params.set(key, value);
  }
  params.delete("page");
}

/**
 * Shared handlers for URL-driven filter state.
 *
 * Every write goes to the URL, drops the `page` param, and runs `onMutate`,
 * where the caller clears state that lives outside the URL, such as a selection.
 */
export function useFilterState({ onMutate }: UseFilterStateOptions = {}) {
  const { searchParams, updateParams } = useUrlParams();

  const writeFilters = useCallback(
    (update: (params: URLSearchParams) => void) => {
      onMutate?.();
      updateParams(
        (params) => {
          update(params);
          params.delete("page");
        },
        { replace: true },
      );
    },
    [updateParams, onMutate],
  );

  /** Write several params in one navigation. */
  const setFilters = useCallback(
    (updates: Record<string, string | null>) =>
      writeFilters((params) => applyFilters(params, updates)),
    [writeFilters],
  );

  const setFilter = useCallback(
    (key: string, value: string | null) => setFilters({ [key]: value }),
    [setFilters],
  );

  const setMultiFilter = useCallback(
    (key: string, values: string[]) =>
      writeFilters((params) => {
        params.delete(key);
        for (const value of values) params.append(key, value);
      }),
    [writeFilters],
  );

  const clearAll = useCallback(
    () =>
      writeFilters((params) => {
        for (const key of [...params.keys()]) params.delete(key);
      }),
    [writeFilters],
  );

  return { searchParams, setFilter, setFilters, setMultiFilter, clearAll };
}
