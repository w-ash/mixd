import { Disc3 } from "lucide-react";
import { Link } from "react-router";

import { useListAlbumsApiV1AlbumsGet } from "#/api/generated/albums/albums";
import { useGetArtistDetailApiV1ArtistsArtistIdGet } from "#/api/generated/artists/artists";
import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import {
  keepPreviousRows,
  STALE,
  whileDetailsPending,
} from "#/api/query-client";
import { AlbumArtists } from "#/components/album/AlbumArtists";
import { AlbumCoverLink } from "#/components/album/AlbumCoverLink";
import { PageHeader } from "#/components/layout/PageHeader";
import { useBackLinkState } from "#/components/shared/BackLink";
import { DismissibleChip } from "#/components/shared/DismissibleChip";
import { EmptyState } from "#/components/shared/EmptyState";
import { ListSearchInput } from "#/components/shared/ListSearchInput";
import { NoMatches } from "#/components/shared/NoMatches";
import { PendingResults } from "#/components/shared/PendingResults";
import { QueryStates } from "#/components/shared/QueryStates";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import { ResultCount } from "#/components/shared/ResultCount";
import { SortableHead } from "#/components/shared/SortableHead";
import { type SortOption, SortSelect } from "#/components/shared/SortSelect";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TableCard } from "#/components/shared/TableCard";
import { TablePagination } from "#/components/shared/TablePagination";
import { TitleLink } from "#/components/shared/TitleLink";
import {
  RowHoverAccent,
  rowStaggerStyle,
} from "#/components/shared/table-row-motion";
import { Button } from "#/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import { type AlbumSortField, useAlbumFilters } from "#/hooks/useAlbumFilters";
import { useKeysetPagination, usePageInRange } from "#/hooks/usePagination";
import { albumTypeLabel } from "#/lib/album";
import { formatArtists, formatCount, formatReleaseYear } from "#/lib/format";
import { pluralize, pluralSuffix } from "#/lib/pluralize";

const PAGE_SIZE = 50;

const SORT_OPTIONS: readonly SortOption<AlbumSortField>[] = [
  { field: "play_count", dir: "desc", label: "Most plays" },
  { field: "title", dir: "asc", label: "Title A–Z" },
  { field: "release_date", dir: "desc", label: "Newest release" },
  { field: "track_count", dir: "desc", label: "Most tracks" },
];

/* ── Rows ────────────────────────────────────────────────── */

/** An album as a card, for narrow screens. Facts that nobody states are left out. */
function AlbumCard({ album }: { album: AlbumSummarySchema }) {
  const backState = useBackLinkState();
  const type = albumTypeLabel(album);
  return (
    <TableCard
      leading={
        <AlbumCoverLink album={album} state={backState} className="size-16" />
      }
    >
      <TitleLink to={`/albums/${album.id}`} viewTransition state={backState}>
        {album.title}
      </TitleLink>
      <p className="truncate text-sm text-text-muted">
        <AlbumArtists album={album} />
      </p>
      <div className="mt-1.5 flex items-center gap-3 text-xs text-text-muted">
        {album.release_date && (
          <span className="shrink-0 tabular-nums">
            {formatReleaseYear(album.release_date)}
          </span>
        )}
        {type && <span className="truncate">{type}</span>}
        <span className="shrink-0 tabular-nums">
          {pluralize(album.track_count, "track")}
        </span>
        {album.play_count > 0 && (
          <span className="shrink-0 tabular-nums">
            {formatCount(album.play_count)} play
            {pluralSuffix(album.play_count)}
          </span>
        )}
      </div>
    </TableCard>
  );
}

function AlbumRow({
  album,
  index,
}: {
  album: AlbumSummarySchema;
  index: number;
}) {
  const backState = useBackLinkState();
  const type = albumTypeLabel(album);
  return (
    <TableRow className="group relative" style={rowStaggerStyle(index)}>
      {/* Cover */}
      <TableCell className="relative w-14">
        <RowHoverAccent />
        <AlbumCoverLink album={album} state={backState} className="size-10" />
      </TableCell>
      {/* Title */}
      <TableCell fit="flex" className="w-3/5" title={album.title}>
        <Link
          to={`/albums/${album.id}`}
          viewTransition
          state={backState}
          className="font-medium text-text hover:text-primary transition-colors"
        >
          {album.title}
        </Link>
      </TableCell>
      {/* Artist */}
      <TableCell
        fit="flex"
        className="w-2/5 text-text-muted text-sm"
        title={formatArtists(album.artists) || undefined}
      >
        <AlbumArtists album={album} />
      </TableCell>
      {/* Type */}
      <TableCell
        fit="hide-second"
        className="max-w-40 truncate text-text-muted text-sm"
        title={type ?? undefined}
      >
        {type ?? "—"}
      </TableCell>
      {/* Released */}
      <TableCell className="text-right tabular-nums text-text-muted text-sm">
        {album.release_date ? formatReleaseYear(album.release_date) : "—"}
      </TableCell>
      {/* Tracks */}
      <TableCell className="text-right tabular-nums text-text-muted text-sm">
        {formatCount(album.track_count)}
      </TableCell>
      {/* Plays */}
      <TableCell className="text-right tabular-nums text-text-muted text-sm">
        {album.play_count ? formatCount(album.play_count) : "—"}
      </TableCell>
    </TableRow>
  );
}

/* ── Artist filter ───────────────────────────────────────── */

/** The artist that the list is narrowed to. The URL has only the id. */
function ArtistFilterChip({
  artistId,
  onRemove,
}: {
  artistId: string;
  onRemove: () => void;
}) {
  const { data, error } = useGetArtistDetailApiV1ArtistsArtistIdGet(artistId, {
    query: { staleTime: STALE.SLOW },
  });
  const name =
    data?.status === 200 ? data.data.name : error ? "unknown" : "loading…";
  return (
    <section className="mb-4 flex text-xs" aria-label="Active filters">
      <DismissibleChip
        label={`Artist: ${name}`}
        onRemove={onRemove}
        ariaRemoveLabel="Show albums by every artist"
      />
    </section>
  );
}

/* ── Page ────────────────────────────────────────────────── */

export function Albums() {
  const { limit, offset, cursor, total, controls, rememberNextCursor } =
    useKeysetPagination({ defaultLimit: PAGE_SIZE });

  const {
    search,
    searchInput,
    setSearch,
    artistId,
    clearArtist,
    tableSort,
    queryParams,
  } = useAlbumFilters();

  const {
    data,
    isLoading,
    isFetching,
    isLoadingError,
    error,
    isPlaceholderData,
  } = useListAlbumsApiV1AlbumsGet(
    { ...queryParams, limit, offset, ...(cursor ? { cursor } : {}) },
    {
      query: {
        staleTime: STALE.FAST,
        placeholderData: keepPreviousRows,
        refetchInterval: whileDetailsPending,
      },
    },
  );

  const isLeavingPage = usePageInRange({ data, isFetching }, limit);
  const response = data?.status === 200 ? data.data : undefined;
  const albums = response?.data ?? [];
  rememberNextCursor(isPlaceholderData ? undefined : response);

  return (
    <div>
      <title>Albums — Mixd</title>
      <PageHeader
        title="Albums"
        description={
          total
            ? `${formatCount(total)} album${pluralSuffix(total)} across all services.`
            : "Every record that a track in your library is on."
        }
      />
      <ResultCount total={total} noun="album" />

      <div className="@container mb-4">
        <div className="flex flex-wrap items-center gap-3">
          <ListSearchInput
            value={searchInput}
            onChange={setSearch}
            placeholder="Search albums, artists..."
            ariaLabel="Search albums"
          />
          <SortSelect
            label="Sort albums"
            sort={tableSort}
            options={SORT_OPTIONS}
          />
        </div>
      </div>

      {artistId && (
        <ArtistFilterChip artistId={artistId} onRemove={clearArtist} />
      )}

      <QueryStates
        loading={isLoading || isLeavingPage}
        isError={isLoadingError}
        error={error}
        errorHeading="Failed to load albums"
        skeleton={
          <ListRowsSkeleton
            rows={8}
            bars={["size-10 shrink-0", "h-5 w-56", "h-5 w-32", "h-5 w-12"]}
          />
        }
        isEmpty={albums.length === 0}
        empty={
          search ? (
            <NoMatches
              icon={<Disc3 className="size-10" />}
              noun="albums"
              onClear={() => setSearch("")}
            />
          ) : artistId ? (
            <EmptyState
              icon={<Disc3 className="size-10" />}
              heading="No albums by this artist"
              description="No album in your library is credited to them."
              action={
                <Button size="sm" variant="outline" onClick={clearArtist}>
                  Show all albums
                </Button>
              }
            />
          ) : (
            <EmptyState
              icon={<Disc3 className="size-10" />}
              heading="No albums yet"
              description="Import your music to see the records it comes from."
              action={
                <Button size="sm" asChild>
                  <Link to="/settings/sync">Import Music</Link>
                </Button>
              }
            />
          )
        }
      >
        <PendingResults pending={isPlaceholderData}>
          <ResponsiveTable
            cards={
              <div className="flex flex-col gap-2">
                {albums.map((album) => (
                  <AlbumCard key={album.id} album={album} />
                ))}
              </div>
            }
            table={
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-14">
                      <span className="sr-only">Cover</span>
                    </TableHead>
                    <SortableHead
                      field="title"
                      sort={tableSort}
                      fit="flex"
                      className="w-3/5"
                    >
                      Title
                    </SortableHead>
                    <TableHead fit="flex" className="w-2/5">
                      Artist
                    </TableHead>
                    <TableHead fit="hide-second">Type</TableHead>
                    <SortableHead
                      field="release_date"
                      sort={tableSort}
                      className="text-right"
                    >
                      Released
                    </SortableHead>
                    <SortableHead
                      field="track_count"
                      sort={tableSort}
                      className="w-24 text-right"
                    >
                      Tracks
                    </SortableHead>
                    <SortableHead
                      field="play_count"
                      sort={tableSort}
                      className="w-24 text-right"
                    >
                      Plays
                    </SortableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {albums.map((album, index) => (
                    <AlbumRow key={album.id} album={album} index={index} />
                  ))}
                </TableBody>
              </Table>
            }
          />

          <TablePagination {...controls} />
        </PendingResults>
      </QueryStates>
    </div>
  );
}
