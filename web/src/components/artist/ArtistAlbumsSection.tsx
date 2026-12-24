import { useListAlbumsApiV1AlbumsGet } from "#/api/generated/albums/albums";
import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import { STALE, whileDetailsPending } from "#/api/query-client";
import { AlbumCoverLink } from "#/components/album/AlbumCoverLink";
import { QueryStates } from "#/components/shared/QueryStates";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TitleLink } from "#/components/shared/TitleLink";
import { ViewAllLink } from "#/components/shared/ViewAllLink";
import { albumsByArtistPath } from "#/hooks/useAlbumFilters";
import { formatCount, formatReleaseYear } from "#/lib/format";
import { pluralize } from "#/lib/pluralize";

/** Three rows of two, or two of three. */
const SHOWN = 6;

function AlbumItem({ album }: { album: AlbumSummarySchema }) {
  const facts = [
    album.release_date && formatReleaseYear(album.release_date),
    pluralize(album.track_count, "track"),
  ].filter(Boolean);
  return (
    <li className="flex items-center gap-3">
      <AlbumCoverLink album={album} className="size-14" />
      <div className="min-w-0 flex-1">
        <TitleLink to={`/albums/${album.id}`} viewTransition>
          {album.title}
        </TitleLink>
        <p className="text-xs tabular-nums text-text-muted">
          {facts.join(" · ")}
        </p>
      </div>
    </li>
  );
}

/** The newest albums credited to one artist, with a link to them all. */
export function ArtistAlbumsSection({ artistId }: { artistId: string }) {
  const { data, isLoading, isLoadingError, error } =
    useListAlbumsApiV1AlbumsGet(
      { artist_id: artistId, sort: "release_date_desc", limit: SHOWN },
      {
        query: { staleTime: STALE.FAST, refetchInterval: whileDetailsPending },
      },
    );
  const response = data?.status === 200 ? data.data : undefined;
  const albums = response?.data ?? [];
  const total = response?.total ?? albums.length;

  return (
    <QueryStates
      loading={isLoading}
      isError={isLoadingError}
      error={error}
      errorHeading="Failed to load albums"
      skeleton={
        <ListRowsSkeleton rows={2} bars={["size-14 shrink-0", "h-5 w-48"]} />
      }
      isEmpty={albums.length === 0}
      empty={
        <p className="text-sm text-text-muted">
          No album in your library is credited to this artist.
        </p>
      }
    >
      <div className="@container">
        <ul className="grid grid-cols-1 gap-x-6 gap-y-4 @lg:grid-cols-2 @4xl:grid-cols-3">
          {albums.map((album) => (
            <AlbumItem key={album.id} album={album} />
          ))}
        </ul>
      </div>
      {total > albums.length && (
        <ViewAllLink to={albumsByArtistPath(artistId)} className="mt-4">
          View all {formatCount(total)} albums
        </ViewAllLink>
      )}
    </QueryStates>
  );
}
