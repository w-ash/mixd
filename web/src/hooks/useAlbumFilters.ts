/**
 * URL-backed filter state for the Albums page, on the same contract as
 * {@link useArtistFilters}: every filter is a search param, and every write drops
 * `?page=`. Search and sort come from `useListFilters`.
 */

import { AlbumSortBy } from "#/api/generated/model/albumSortBy";
import type { ListAlbumsApiV1AlbumsGetParams } from "#/api/generated/model/listAlbumsApiV1AlbumsGetParams";
import { type SortState, servedSorts, toSortParam } from "#/hooks/sort-param";
import { useListFilters } from "#/hooks/useListFilters";

/** Sortable dimensions. `release_date` is descending-only on the backend. */
export type AlbumSortField =
  "play_count" | "title" | "release_date" | "track_count";

const ALBUM_SORT_LABELS: Record<AlbumSortField, string> = {
  play_count: "Plays",
  title: "Title",
  release_date: "Released",
  track_count: "Tracks",
};

const DEFAULT_SORT: SortState<AlbumSortField> = {
  field: "play_count",
  dir: "desc",
};

const isSortable = servedSorts(AlbumSortBy);

/** Names one canonical artist. The artist page links here with it. */
const ARTIST_PARAM = "artist";

/** The Albums page, showing only the albums of one artist. */
export const albumsByArtistPath = (artistId: string) =>
  `/albums?${ARTIST_PARAM}=${artistId}`;

/** The filter-derived half of `GET /albums` — pagination is the caller's. */
type AlbumQueryParams = Pick<
  ListAlbumsApiV1AlbumsGetParams,
  "search" | "artist_id" | "sort"
>;

export function useAlbumFilters() {
  const {
    searchParams,
    search,
    searchInput,
    setSearch,
    sort,
    tableSort,
    setParam,
  } = useListFilters({
    sortLabels: ALBUM_SORT_LABELS,
    defaultSort: DEFAULT_SORT,
    acceptsSort: isSortable,
  });

  const artistId = searchParams.get(ARTIST_PARAM);
  const clearArtist = () => setParam(ARTIST_PARAM, null);

  const queryParams: AlbumQueryParams = {
    search: search ?? undefined,
    artist_id: artistId ?? undefined,
    sort: toSortParam(sort) as AlbumSortBy,
  };

  return {
    /** Applied search text, or null until the input reaches two characters. */
    search,
    /** The search text in the URL, for the search box. */
    searchInput,
    setSearch,
    /** The artist whose albums the list is narrowed to. */
    artistId,
    clearArtist,
    tableSort,
    queryParams,
  };
}
