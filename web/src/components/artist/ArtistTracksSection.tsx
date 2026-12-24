import { Music } from "lucide-react";

import { LibraryScope } from "#/api/generated/model/libraryScope";
import { useListTracksApiV1TracksGet } from "#/api/generated/tracks/tracks";
import { keepPreviousRows } from "#/api/query-client";
import { TrackTable } from "#/components/library/TrackTable";
import { useTrackDialogs } from "#/components/library/useTrackDialogs";
import { EmptyState } from "#/components/shared/EmptyState";
import { OnlySkippedNote } from "#/components/shared/OnlySkippedNote";
import { PendingResults } from "#/components/shared/PendingResults";
import { QueryStates } from "#/components/shared/QueryStates";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TablePagination } from "#/components/shared/TablePagination";
import { useKeysetPagination, usePageInRange } from "#/hooks/usePagination";

const PAGE_SIZE = 25;

/**
 * Every library track credited to one artist, in the Library's own table. An
 * artist without one shows the tracks that the user has only skipped.
 *
 * Owns its query and its page position so the artist page above it stays a
 * single-resource detail view. Paging follows the Library: `?page=` in the URL
 * drives the offset, and each response's `next_cursor` is cached so sequential
 * navigation is keyset rather than a deepening offset scan.
 */
export function ArtistTracksSection({ artistId }: { artistId: string }) {
  const { limit, offset, cursor, controls, rememberNextCursor } =
    useKeysetPagination({ defaultLimit: PAGE_SIZE });

  const params = {
    artist_id: artistId,
    limit,
    offset,
    ...(cursor ? { cursor } : {}),
  };
  const query = { staleTime: 30_000, placeholderData: keepPreviousRows };
  const inLibrary = useListTracksApiV1TracksGet(params, { query });
  const hasNoneInLibrary =
    inLibrary.data?.status === 200 && inLibrary.data.data.total === 0;
  const skipped = useListTracksApiV1TracksGet(
    { ...params, library: LibraryScope.skipped },
    { query: { ...query, enabled: hasNoneInLibrary } },
  );
  const {
    data,
    isLoading,
    isFetching,
    isLoadingError,
    error,
    isPlaceholderData,
  } = hasNoneInLibrary ? skipped : inLibrary;

  const isLeavingPage = usePageInRange({ data, isFetching }, limit);
  const response = data?.status === 200 ? data.data : undefined;
  const tracks = response?.data ?? [];
  rememberNextCursor(isPlaceholderData ? undefined : response);
  const { actions, dialogs } = useTrackDialogs();

  return (
    <QueryStates
      loading={isLoading || isLeavingPage}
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
        {hasNoneInLibrary && <OnlySkippedNote plural />}
        <TrackTable tracks={tracks} actions={actions} />
        <TablePagination {...controls} />
        {dialogs}
      </PendingResults>
    </QueryStates>
  );
}
