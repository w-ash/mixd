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
import { type SortState, servedSorts, toSortParam } from "#/hooks/sort-param";
import { SORT_PARAM, useListFilters } from "#/hooks/useListFilters";

/**
 * Sortable dimensions. `favorited_at` is descending-only on the backend and
 * has no column header; only the sort menu offers it.
 */
export type ArtistSortField =
  "play_count" | "name" | "track_count" | "favorited_at";

const ARTIST_SORT_LABELS: Record<ArtistSortField, string> = {
  play_count: "Plays",
  name: "Name",
  track_count: "Tracks",
  favorited_at: "Recently Favorited",
};

export type ArtistSort = SortState<ArtistSortField>;

const DEFAULT_SORT: ArtistSort = { field: "play_count", dir: "desc" };

/** What the list sorts by in the "same name" scope: the same names together. */
const SAME_NAME_SORT: ArtistSort = { field: "name", dir: "asc" };

/**
 * Which artists the list shows. `same_name` keeps those that share a name with
 * another one while nobody said if they are the same artist.
 */
export type ArtistScope = "all" | "favorites" | "same_name";

/** The complete Artists filter set, parsed and coerced from the URL. */
export interface ArtistFilters {
  /** Applied search text — null until the input reaches two characters. */
  search: string | null;
  scope: ArtistScope;
  sort: ArtistSort;
}

/** The filter-derived half of `GET /artists` — pagination is the caller's. */
export type ArtistQueryParams = Pick<
  ListArtistsApiV1ArtistsGetParams,
  "search" | "favorites_only" | "same_name" | "sort"
>;

const FAVORITES_PARAM = "favorites";
const SAME_NAME_PARAM = "same_name";

/** Params the Dashboard and the toggle both write, and the URL may carry. */
const TRUTHY = new Set(["1", "true"]);

function parseScope(params: URLSearchParams): ArtistScope {
  const isOn = (param: string) => TRUTHY.has(params.get(param) ?? "");
  if (isOn(SAME_NAME_PARAM)) return "same_name";
  return isOn(FAVORITES_PARAM) ? "favorites" : "all";
}

/** `favorited_at_asc` parses cleanly but is not a value the API accepts. */
const isSortable = servedSorts(ArtistSortBy);

function toApiSort(sort: ArtistSort): ArtistSortBy {
  return toSortParam(sort) as ArtistSortBy;
}

export interface UseArtistFiltersResult {
  filters: ArtistFilters;
  setSearch: (text: string) => void;
  setScope: (scope: ArtistScope) => void;
  /** The sort with its labels and handler, for the headers and the sort menu. */
  tableSort: TableSort<ArtistSortField>;
  /** The search text in the URL, for the search box. */
  searchInput: string;
  toQueryParams: () => ArtistQueryParams;
  /** The URL as this hook projects it, for anything else reading the params. */
  searchParams: URLSearchParams;
}

export function useArtistFilters(): UseArtistFiltersResult {
  const {
    searchParams,
    search,
    searchInput,
    setSearch,
    sort,
    tableSort,
    setParams,
  } = useListFilters({
    sortLabels: ARTIST_SORT_LABELS,
    defaultSort: DEFAULT_SORT,
    acceptsSort: isSortable,
  });

  const scope = parseScope(searchParams);
  const filters = useMemo<ArtistFilters>(
    () => ({ search, scope, sort }),
    [search, scope, sort],
  );

  const setScope = useCallback(
    (next: ArtistScope) => {
      const isSameName = next === "same_name";
      setParams({
        [FAVORITES_PARAM]: next === "favorites" ? "1" : null,
        [SAME_NAME_PARAM]: isSameName ? "1" : null,
        // Its own sort comes with the "same name" scope, and leaves with it.
        ...((isSameName || scope === "same_name") && {
          [SORT_PARAM]: isSameName ? toSortParam(SAME_NAME_SORT) : null,
        }),
      });
    },
    [setParams, scope],
  );

  const toQueryParams = useCallback(
    (): ArtistQueryParams => ({
      search: filters.search ?? undefined,
      favorites_only: filters.scope === "favorites" || undefined,
      same_name: filters.scope === "same_name" || undefined,
      sort: toApiSort(filters.sort),
    }),
    [filters],
  );

  return {
    filters,
    setSearch,
    setScope,
    tableSort,
    searchInput,
    toQueryParams,
    searchParams,
  };
}
