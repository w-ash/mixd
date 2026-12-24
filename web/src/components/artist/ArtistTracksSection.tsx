import { Music } from "lucide-react";

import { LibraryScope } from "#/api/generated/model/libraryScope";
import { useListTracksApiV1TracksGet } from "#/api/generated/tracks/tracks";
import { keepPreviousRows } from "#/api/query-client";
import { TrackTable } from "#/components/library/TrackTable";
import { useTrackDialogs } from "#/components/library/useTrackDialogs";
import { EmptyState } from "#/components/shared/EmptyState";
import { OutsideLibraryNote } from "#/components/shared/OutsideLibraryNote";
import { PendingResults } from "#/components/shared/PendingResults";
import { QueryStates } from "#/components/shared/QueryStates";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TablePagination } from "#/components/shared/TablePagination";
import { useKeysetPagination, usePageInRange } from "#/hooks/usePagination";

const PAGE_SIZE = 25;

/**
 * Every library track credited to one artist, in the Library's own table.
 *
 * Owns its query and its page position so the artist page above it stays a
 * single-resource detail view. Paging follows the Library: `?page=` in the URL
 * drives the offset, and each response's `next_cursor` is cached so sequential
 * navigation is keyset rather than a deepening offset scan.
 */
export function ArtistTracksSection({
  artistId,
  outsideLibrary,
}: {
  artistId: string;
  /**
   * The artist has no library track: show the ones outside it, and say so.
   * Undefined until the artist is known.
   */
  outsideLibrary?: boolean;
}) {
  const { limit, offset, cursor, controls, rememberNextCursor } =
    useKeysetPagination({ defaultLimit: PAGE_SIZE });

  const {
    data,
    isLoading,
    isFetching,
    isLoadingError,
    error,
    isPlaceholderData,
  } = useListTracksApiV1TracksGet(
    {
      artist_id: artistId,
      ...(outsideLibrary ? { library: LibraryScope.out } : {}),
      limit,
      offset,
      ...(cursor ? { cursor } : {}),
    },
    { query: { staleTime: 30_000, placeholderData: keepPreviousRows } },
  );

  // Until the artist is known, an empty page proves nothing: the page in the URL
  // can be one of the tracks outside the library.
  const isScopeKnown = outsideLibrary !== undefined;
  const isLeavingPage = usePageInRange(
    { data, isFetching: isFetching || !isScopeKnown },
    limit,
  );
  const response = data?.status === 200 ? data.data : undefined;
  const tracks = response?.data ?? [];
  rememberNextCursor(isPlaceholderData ? undefined : response);
  const { actions, dialogs } = useTrackDialogs();

  return (
    <QueryStates
      loading={
        isLoading || isLeavingPage || (!isScopeKnown && tracks.length === 0)
      }
      isError={isLoadingError}
      error={error}
      errorHeading="Failed to load tracks"
      skeleton={
        <ListRowsSkeleton
          rows={5}
          bars={["h-5 w-56", "h-5 w-32", "h-5 w-16"]}
        />
      }
      isEmpty={tracks.length === 0}
      empty={
        <EmptyState
          icon={<Music className="size-8" />}
          heading="No tracks yet"
          description="No track is credited to this artist."
        />
      }
    >
      <PendingResults pending={isPlaceholderData}>
        {outsideLibrary && <OutsideLibraryNote plural />}
        <TrackTable tracks={tracks} actions={actions} />
        <TablePagination {...controls} />
        {dialogs}
      </PendingResults>
    </QueryStates>
  );
}
