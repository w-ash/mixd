/**
 * URL-backed filter state for the Artists page.
 *
 * Same contract as {@link useLibraryFilters}: every filter is a search param,
 * so a filtered view is shareable, survives a reload, and back/forward step
 * through filter history. This hook is the one place that knows how each
 * Artists filter maps onto its param — parsing on the way in, serializing on
 * the way out, and projecting the set onto `GET /artists` query params.
 *
 * Search and sort come from `useListFilters`. Every write drops `?page=` and
 * navigates with `replace`, so a filter tweak is not a history entry of its own.
 */

import { useCallback, useMemo } from "react";

import {
  ArtistSortBy,
  type ListArtistsApiV1ArtistsGetParams,
} from "#/api/generated/model";
import type { TableSort } from "#/components/shared/SortableHead";
import { type SortState, toSortParam } from "#/hooks/sort-param";
import { SEARCH_PARAM, useListFilters } from "#/hooks/useListFilters";

/**
 * Sortable dimensions. `favorited_at` is descending-only on the backend and
 * has no column header; only the sort menu offers it.
 */
export type ArtistSortField = "name" | "track_count" | "favorited_at";

const ARTIST_SORT_LABELS: Record<ArtistSortField, string> = {
  name: "Name",
  track_count: "Tracks",
  favorited_at: "Recently Favorited",
};

export type ArtistSort = SortState<ArtistSortField>;

const DEFAULT_SORT: ArtistSort = { field: "name", dir: "asc" };

/** The complete Artists filter set, parsed and coerced from the URL. */
export interface ArtistFilters {
  /** Applied search text — null until the input reaches two characters. */
  search: string | null;
  /** True when the list is narrowed to the user's favorites. */
  favorites: boolean;
  sort: ArtistSort;
}

export type SetArtistFilter = <K extends "search" | "favorites">(
  key: K,
  value: ArtistFilters[K] | null,
) => void;

/** The filter-derived half of `GET /artists` — pagination is the caller's. */
export type ArtistQueryParams = Pick<
  ListArtistsApiV1ArtistsGetParams,
  "search" | "favorites_only" | "sort"
>;

const FAVORITES_PARAM = "favorites";

/** Params the Dashboard and the toggle both write, and the URL may carry. */
const TRUTHY = new Set(["1", "true"]);

/** Every sort the API accepts — `favorited_at` is descending-only. */
const SORT_VALUES: ReadonlySet<string> = new Set(Object.values(ArtistSortBy));

/** `favorited_at_asc` parses cleanly but is not a value the API accepts. */
function isSortable(sort: ArtistSort): boolean {
  return SORT_VALUES.has(toSortParam(sort));
}

function toApiSort(sort: ArtistSort): ArtistSortBy {
  return toSortParam(sort) as ArtistSortBy;
}

export interface UseArtistFiltersResult {
  filters: ArtistFilters;
  setFilter: SetArtistFilter;
  /** The sort with its labels and handler, for the headers and the sort menu. */
  tableSort: TableSort<ArtistSortField>;
  /** The search text in the URL, for the search box. */
  searchInput: string;
  toQueryParams: () => ArtistQueryParams;
  /** The URL as this hook projects it, for anything else reading the params. */
  searchParams: URLSearchParams;
}

export function useArtistFilters(): UseArtistFiltersResult {
  const { searchParams, search, searchInput, sort, tableSort, setParam } =
    useListFilters({
      sortLabels: ARTIST_SORT_LABELS,
      defaultSort: DEFAULT_SORT,
      acceptsSort: isSortable,
    });

  const filters = useMemo<ArtistFilters>(
    () => ({
      search,
      favorites: TRUTHY.has(searchParams.get(FAVORITES_PARAM) ?? ""),
      sort,
    }),
    [searchParams, search, sort],
  );

  const setFilter = useCallback<SetArtistFilter>(
    (key, value) => {
      if (key === "favorites") setParam(FAVORITES_PARAM, value ? "1" : null);
      else setParam(SEARCH_PARAM, value as string | null);
    },
    [setParam],
  );

  const toQueryParams = useCallback(
    (): ArtistQueryParams => ({
      search: filters.search ?? undefined,
      favorites_only: filters.favorites || undefined,
      sort: toApiSort(filters.sort),
    }),
    [filters],
  );

  return {
    filters,
    setFilter,
    tableSort,
    searchInput,
    toQueryParams,
    searchParams,
  };
}
