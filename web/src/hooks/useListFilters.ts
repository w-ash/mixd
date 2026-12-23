/**
 * The filter state that every searchable list page shares.
 *
 * The search text and the sort live in `?q=` and `?sort=`, so a list survives a
 * reload and a back link. A page with more filters reads and writes its own
 * params through the same `searchParams` and setters.
 */

import { useCallback, useMemo } from "react";

import type { TableSort } from "#/components/shared/SortableHead";
import {
  parseSortParam,
  type SortState,
  toSortParam,
} from "#/hooks/sort-param";
import { useFilterState } from "#/hooks/useFilterState";
import { MIN_SEARCH_LENGTH } from "#/hooks/useTrackSearch";

export const SEARCH_PARAM = "q";
export const SORT_PARAM = "sort";

interface UseListFiltersOptions<F extends string> {
  /** Every sortable field with its display name. Keep it a module constant. */
  sortLabels: Record<F, string>;
  defaultSort: SortState<F>;
  /** Rejects a field and direction that the API does not serve together. */
  acceptsSort?: (sort: SortState<F>) => boolean;
  /** Runs before every write, so the caller can drop page-scoped state. */
  onMutate?: () => void;
}

export function useListFilters<F extends string>({
  sortLabels,
  defaultSort,
  acceptsSort,
  onMutate,
}: UseListFiltersOptions<F>) {
  const {
    searchParams,
    setFilter: setParam,
    setFilters: setParams,
    setMultiFilter: setMultiParam,
    clearAll,
  } = useFilterState({ onMutate });

  const searchInput = searchParams.get(SEARCH_PARAM) ?? "";
  const setSearch = useCallback(
    (next: string) => setParam(SEARCH_PARAM, next),
    [setParam],
  );

  const rawSort = searchParams.get(SORT_PARAM);
  const sort = useMemo(
    () => parseSortParam(rawSort, sortLabels, defaultSort, acceptsSort),
    [rawSort, sortLabels, defaultSort, acceptsSort],
  );
  const tableSort: TableSort<F> = {
    ...sort,
    labels: sortLabels,
    accepts: acceptsSort,
    onSort: (field, dir) => setParam(SORT_PARAM, toSortParam({ field, dir })),
  };

  return {
    searchParams,
    /** The search text in the URL, for the search box. */
    searchInput,
    /** The search text to query with, or null below two characters. */
    search: searchInput.length >= MIN_SEARCH_LENGTH ? searchInput : null,
    setSearch,
    sort,
    /** The sort with its labels and handler, for `SortableHead` and `SortSelect`. */
    tableSort,
    setParam,
    setParams,
    setMultiParam,
    clearAll,
  };
}
