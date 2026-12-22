import { useCallback } from "react";

import { useUrlParams } from "#/hooks/useUrlParams";

interface UseFilterStateOptions {
  /** Called on every mutation so callers can reset page-scoped state
   *  (e.g., drop the multi-select). */
  onMutate?: () => void;
}

/**
 * Shared handlers for URL-driven filter state.
 *
 * Library.tsx historically open-coded this pattern in four places
 * (setFilter, setTagFilters, handleSearchChange, onClearAll). Each call
 * site needed to: write to searchParams, drop the `page` param, and run
 * the same "reset page-local state" hook afterward. This hook centralizes
 * the URL write + page reset + onMutate callback so every call site
 * stays consistent.
 *
 * State that lives outside the URL (such as a selection) is
 * cleared by the caller's `onMutate` — keeps this hook pure with respect
 * to things it doesn't own.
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
      writeFilters((params) => {
        for (const [key, value] of Object.entries(updates)) {
          if (value === null || value === "") params.delete(key);
          else params.set(key, value);
        }
      }),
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
