/**
 * URL-backed filter state for the Library page.
 *
 * Every Library filter is a search param, so the URL is the single source of
 * truth: a filtered view is shareable, survives a reload, and back/forward
 * step through filter history. This hook is the one place that knows how each
 * filter maps onto its param — parsing on the way in, serializing on the way
 * out, and projecting the set onto `GET /tracks` query params.
 *
 * Consumers read one typed {@link LibraryFilters} object and write through
 * `setFilter` / `setFilters`, so the filter panel and the active-filter chips
 * take three filter props between them instead of nine values plus nine
 * change handlers. Adding a filter is one entry in `PARAM`, one field on
 * `LibraryFilters`, one line in the parser and one in `toQuery`.
 *
 * Search and sort come from `useListFilters`. Every write drops `?page=` and
 * navigates with `replace`, so a filter tweak is not a history entry of its own.
 */

import { useCallback, useMemo } from "react";
import type { ListTracksApiV1TracksGetParams } from "#/api/generated/model";
import { LibraryScope } from "#/api/generated/model/libraryScope";
import type { PreferenceState } from "#/components/shared/PreferenceToggle";
import type { TableSort } from "#/components/shared/SortableHead";
import { type SortState, toSortParam } from "#/hooks/sort-param";
import { applyFilters } from "#/hooks/useFilterState";
import { SEARCH_PARAM, useListFilters } from "#/hooks/useListFilters";
import type { TagMatchMode } from "#/lib/filters-to-workflow";
import { parsePreferenceParam } from "#/lib/filters-to-workflow";
import { countPlayFilters } from "#/lib/play-filters";

// No artist sort until artists are first-class (v0.12.1) — `artists_text` is a
// joined display string, so ordering by it sorts by "Bowie, Eno", not by artist.
export type SortField =
  "title" | "duration" | "added" | "plays" | "last_played";

export const SORT_LABELS: Record<SortField, string> = {
  title: "Title",
  duration: "Duration",
  added: "Added",
  plays: "Plays",
  last_played: "Last Played",
};

export type LibrarySort = SortState<SortField>;

const DEFAULT_SORT: LibrarySort = { field: "last_played", dir: "desc" };

/** The complete Library filter set, parsed and coerced from the URL. */
export interface LibraryFilters {
  /** Applied search text — null until the input reaches two characters. */
  search: string | null;
  preference: PreferenceState | null;
  liked: "true" | "false" | null;
  connector: string | null;
  tags: string[];
  tagMode: TagMatchMode;
  minPlays: number | null;
  neverPlayed: boolean;
  /** Shows the tracks that are not in the library, and only those. */
  outsideLibrary: boolean;
  playedWithin: number | null;
  notPlayedWithin: number | null;
  sort: LibrarySort;
}

/** Filters written one at a time, or together via {@link setFilters}. */
type ScalarFilters = Omit<LibraryFilters, "tags" | "sort">;

/** A partial write. `null` and `undefined` both clear the filter. */
export type LibraryFilterPatch = {
  [K in keyof ScalarFilters]?: ScalarFilters[K] | null;
};

/** The three settings of the play-count filter. At most one of them is set. */
export const ANY_PLAY_COUNT = {
  outsideLibrary: false,
  minPlays: null,
  neverPlayed: false,
} as const satisfies LibraryFilterPatch;

/**
 * The play filters that show the tracks outside the library. None of them has a
 * play that counts, so every other play filter has to go.
 */
export const OUTSIDE_LIBRARY = {
  ...ANY_PLAY_COUNT,
  outsideLibrary: true,
  playedWithin: null,
  notPlayedWithin: null,
} as const satisfies LibraryFilterPatch;

/** The sort is written through `tableSort`. */
export type SetLibraryFilter = <K extends keyof ScalarFilters | "tags">(
  key: K,
  value: LibraryFilters[K] | null,
) => void;

export type SetLibraryFilters = (patch: LibraryFilterPatch) => void;

/** The filter-derived half of `GET /tracks` — pagination is the caller's. */
export type LibraryQueryParams = Pick<
  ListTracksApiV1TracksGetParams,
  | "q"
  | "liked"
  | "connector"
  | "preference"
  | "tag"
  | "tag_mode"
  | "min_plays"
  | "played_within"
  | "not_played_within"
  | "never_played"
  | "library"
  | "sort"
>;

/** Search param backing each filter. */
const PARAM = {
  search: SEARCH_PARAM,
  preference: "preference",
  liked: "liked",
  connector: "connector",
  tags: "tag",
  tagMode: "tag_mode",
  minPlays: "min_plays",
  neverPlayed: "never_played",
  outsideLibrary: "library",
  playedWithin: "played_within",
  notPlayedWithin: "not_played_within",
} as const satisfies Record<keyof ScalarFilters | "tags", string>;

/** Numeric param, or null when absent or not a finite number. */
function toNumber(raw: string | null): number | null {
  if (raw === null || raw === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? n : null;
}

type ScalarValue = ScalarFilters[keyof ScalarFilters];

/** Filter value to param value. `null` deletes the param. */
function serialize(
  key: keyof ScalarFilters,
  value: ScalarValue | null | undefined,
): string | null {
  if (value === null || value === undefined) return null;
  switch (key) {
    // "and" is the default match mode, so it carries no param.
    case "tagMode":
      return value === "or" ? "or" : null;
    case "neverPlayed":
      return value ? "true" : null;
    case "outsideLibrary":
      return value ? LibraryScope.out : null;
    default:
      return String(value);
  }
}

/** A patch as the search params that it writes. */
function toParamUpdates(
  patch: LibraryFilterPatch,
): Record<string, string | null> {
  return Object.fromEntries(
    Object.entries(patch).map(([key, value]) => {
      const field = key as keyof ScalarFilters;
      return [PARAM[field], serialize(field, value)];
    }),
  );
}

function toQuery(filters: LibraryFilters): LibraryQueryParams {
  return {
    q: filters.search ?? undefined,
    liked: filters.liked === null ? undefined : filters.liked === "true",
    connector: filters.connector ?? undefined,
    preference: filters.preference ?? undefined,
    tag: filters.tags.length > 0 ? filters.tags : undefined,
    tag_mode: filters.tagMode,
    min_plays: filters.minPlays ?? undefined,
    played_within: filters.playedWithin ?? undefined,
    not_played_within: filters.notPlayedWithin ?? undefined,
    never_played: filters.neverPlayed || undefined,
    library: filters.outsideLibrary ? LibraryScope.out : undefined,
    sort: toSortParam(filters.sort),
  };
}

/** `countPlayFilters` speaks raw params; the play filters are parsed numbers. */
function asParam(value: number | null): string | null {
  return value === null ? null : String(value);
}

/**
 * How many filter groups the workflow serializer can express. Save as
 * Workflow keys on this subset, so it is counted separately from the play
 * filters that have no workflow node yet. Tags count once however many are
 * applied — the number means "how many filter groups", not "how many values".
 */
function countMappableFilters(filters: LibraryFilters): number {
  return (
    (filters.preference ? 1 : 0) +
    (filters.liked ? 1 : 0) +
    (filters.connector ? 1 : 0) +
    (filters.tags.length > 0 ? 1 : 0)
  );
}

export interface UseLibraryFiltersOptions {
  /** Runs before every write so the caller can drop page-scoped state. */
  onMutate?: () => void;
}

export interface UseLibraryFiltersResult {
  filters: LibraryFilters;
  setFilter: SetLibraryFilter;
  /** Write several filters in ONE navigation. Tags go through `setFilter`. */
  setFilters: SetLibraryFilters;
  /** Drop every filter, including the search input. */
  clear: () => void;
  /** Active filter groups, including the play filters. */
  activeCount: number;
  /** Active filter groups the workflow serializer can express. */
  mappableCount: number;
  /** The search text in the URL, for the search box. */
  searchInput: string;
  tableSort: TableSort<SortField>;
  toQueryParams: () => LibraryQueryParams;
  /** The same search and filters, but the play filters, outside the library. */
  outsideLibraryView: { query: LibraryQueryParams; to: { search: string } };
  /** The URL as this hook projects it, for anything else reading the params. */
  searchParams: URLSearchParams;
}

export function useLibraryFilters({
  onMutate,
}: UseLibraryFiltersOptions = {}): UseLibraryFiltersResult {
  const {
    searchParams,
    search,
    searchInput,
    sort,
    tableSort,
    setParam,
    setParams,
    setMultiParam,
    clearAll: clear,
  } = useListFilters({
    sortLabels: SORT_LABELS,
    defaultSort: DEFAULT_SORT,
    onMutate,
  });

  // `getAll` builds a fresh array each call — memoize it so `filters` and every
  // consumer downstream keep a stable identity between navigations.
  const tags = useMemo(() => searchParams.getAll(PARAM.tags), [searchParams]);

  const filters = useMemo<LibraryFilters>(() => {
    const liked = searchParams.get(PARAM.liked);
    return {
      search,
      preference: parsePreferenceParam(searchParams.get(PARAM.preference)),
      liked: liked === "true" || liked === "false" ? liked : null,
      connector: searchParams.get(PARAM.connector),
      tags,
      tagMode: searchParams.get(PARAM.tagMode) === "or" ? "or" : "and",
      minPlays: toNumber(searchParams.get(PARAM.minPlays)),
      neverPlayed: searchParams.get(PARAM.neverPlayed) === "true",
      outsideLibrary:
        searchParams.get(PARAM.outsideLibrary) === LibraryScope.out,
      playedWithin: toNumber(searchParams.get(PARAM.playedWithin)),
      notPlayedWithin: toNumber(searchParams.get(PARAM.notPlayedWithin)),
      sort,
    };
  }, [searchParams, tags, search, sort]);

  const setFilter = useCallback<SetLibraryFilter>(
    (key, value) => {
      if (key === "tags") {
        setMultiParam(PARAM.tags, (value as string[] | null) ?? []);
        return;
      }
      const field = key as keyof ScalarFilters;
      setParam(PARAM[field], serialize(field, value as ScalarValue));
    },
    [setMultiParam, setParam],
  );

  const setFilters = useCallback<SetLibraryFilters>(
    (patch) => setParams(toParamUpdates(patch)),
    [setParams],
  );

  const mappableCount = countMappableFilters(filters);
  const activeCount =
    mappableCount +
    countPlayFilters({
      minPlays: asParam(filters.minPlays),
      neverPlayed: filters.neverPlayed,
      outsideLibrary: filters.outsideLibrary,
      playedWithin: asParam(filters.playedWithin),
      notPlayedWithin: asParam(filters.notPlayedWithin),
    });

  const toQueryParams = useCallback(() => toQuery(filters), [filters]);

  const outsideLibraryView = useMemo(() => {
    const params = new URLSearchParams(searchParams);
    applyFilters(params, toParamUpdates(OUTSIDE_LIBRARY));
    params.delete("page");
    return {
      query: toQuery({ ...filters, ...OUTSIDE_LIBRARY }),
      to: { search: params.toString() },
    };
  }, [searchParams, filters]);

  return {
    filters,
    setFilter,
    setFilters,
    clear,
    activeCount,
    mappableCount,
    searchInput,
    tableSort,
    toQueryParams,
    outsideLibraryView,
    searchParams,
  };
}
