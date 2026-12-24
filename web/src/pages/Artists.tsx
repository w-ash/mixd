import { Users } from "lucide-react";
import { useCallback } from "react";
import { Link } from "react-router";

import { useListArtistsApiV1ArtistsGet } from "#/api/generated/artists/artists";
import type { ArtistSummarySchema } from "#/api/generated/model";
import {
  keepPreviousRows,
  STALE,
  whileDetailsPending,
} from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { useBackLinkState } from "#/components/shared/BackLink";
import { ConnectorIcons } from "#/components/shared/ConnectorIcon";
import { EmptyState } from "#/components/shared/EmptyState";
import { FavoriteToggle } from "#/components/shared/FavoriteToggle";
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
import { SegmentedControl } from "#/components/ui/segmented-control";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import { useArtistFavorite } from "#/hooks/useArtistFavorite";
import {
  type ArtistSortField,
  useArtistFilters,
} from "#/hooks/useArtistFilters";
import { useKeysetPagination, usePageInRange } from "#/hooks/usePagination";
import { formatCount } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";

const PAGE_SIZE = 50;

/* ── Rows ────────────────────────────────────────────────── */

interface ArtistRowProps {
  artist: ArtistSummarySchema;
  onToggleFavorite: (artist: ArtistSummarySchema) => void;
}

/**
 * Card representation of an Artists row — used by ResponsiveTable below the
 * @2xl container threshold (typically iPhone / iPad portrait widths).
 */
function ArtistCard({ artist, onToggleFavorite }: ArtistRowProps) {
  const backState = useBackLinkState();
  return (
    <TableCard
      trailing={
        <FavoriteToggle
          isFavorited={artist.is_favorited === true}
          onToggle={() => onToggleFavorite(artist)}
          size="sm"
          label={artist.name}
        />
      }
    >
      <TitleLink to={`/artists/${artist.id}`} viewTransition state={backState}>
        {artist.name}
      </TitleLink>
      <div className="mt-1.5 flex items-center gap-3 text-xs text-text-muted">
        <span className="shrink-0 tabular-nums">
          {formatCount(artist.track_count ?? 0)} track
          {pluralSuffix(artist.track_count ?? 0)}
        </span>
        {artist.play_count ? (
          <span className="shrink-0 tabular-nums">
            {formatCount(artist.play_count)} play
            {pluralSuffix(artist.play_count)}
          </span>
        ) : null}
        {artist.kind && <span className="capitalize">{artist.kind}</span>}
      </div>
      {artist.connectors && artist.connectors.length > 0 && (
        <ConnectorIcons
          names={artist.connectors}
          labelHidden
          className="mt-2"
        />
      )}
    </TableCard>
  );
}

const SCOPES = [
  { value: "all", label: "All" },
  { value: "favorites", label: "Favorites" },
] as const;

const SORT_OPTIONS: readonly SortOption<ArtistSortField>[] = [
  { field: "play_count", dir: "desc", label: "Most plays" },
  { field: "play_count", dir: "asc", label: "Fewest plays" },
  { field: "name", dir: "asc", label: "Name A–Z" },
  { field: "name", dir: "desc", label: "Name Z–A" },
  { field: "track_count", dir: "desc", label: "Most tracks" },
  { field: "track_count", dir: "asc", label: "Fewest tracks" },
  { field: "favorited_at", dir: "desc", label: "Latest favorite" },
];

/* ── Page ────────────────────────────────────────────────── */

export function Artists() {
  const { limit, offset, cursor, total, controls, rememberNextCursor } =
    useKeysetPagination({ defaultLimit: PAGE_SIZE });

  const { filters, setFilter, tableSort, searchInput, toQueryParams } =
    useArtistFilters();

  const {
    data,
    isLoading,
    isFetching,
    isLoadingError,
    error,
    isPlaceholderData,
  } = useListArtistsApiV1ArtistsGet(
    {
      ...toQueryParams(),
      limit,
      offset,
      ...(cursor ? { cursor } : {}),
    },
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
  const artists = response?.data ?? [];
  rememberNextCursor(isPlaceholderData ? undefined : response);

  const backState = useBackLinkState();
  const { toggle } = useArtistFavorite();
  const handleToggleFavorite = useCallback(
    (artist: ArtistSummarySchema) =>
      toggle(artist.id, artist.is_favorited === true),
    [toggle],
  );

  return (
    <div>
      <title>Artists — Mixd</title>
      <PageHeader
        title="Artists"
        description={
          total
            ? `${formatCount(total)} artist${pluralSuffix(total)} across all services.`
            : "Everyone who plays on a track in your library."
        }
      />
      <ResultCount total={total} noun="artist" />

      <div className="@container mb-4">
        <div className="flex flex-wrap items-center gap-3">
          <ListSearchInput
            value={searchInput}
            onChange={(next) => setFilter("search", next)}
            placeholder="Search artists..."
            ariaLabel="Search artists"
          />

          <SegmentedControl
            label="Artist scope"
            options={SCOPES}
            value={filters.favorites ? "favorites" : "all"}
            onValueChange={(scope) =>
              setFilter("favorites", scope === "favorites")
            }
          />
          <SortSelect
            label="Sort artists"
            sort={tableSort}
            options={SORT_OPTIONS}
          />
        </div>
      </div>

      <QueryStates
        loading={isLoading || isLeavingPage}
        isError={isLoadingError}
        error={error}
        errorHeading="Failed to load artists"
        skeleton={
          <ListRowsSkeleton
            rows={8}
            bars={["h-5 w-56", "h-5 w-16", "h-5 w-16", "h-5 w-16"]}
          />
        }
        isEmpty={artists.length === 0}
        empty={
          filters.search ? (
            <NoMatches
              icon={<Users className="size-10" />}
              noun="artists"
              onClear={() => setFilter("search", null)}
            />
          ) : filters.favorites ? (
            <EmptyState
              icon={<Users className="size-10" />}
              heading="No favorite artists yet"
              description="Tap the heart on any artist to keep them one click away."
              action={
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setFilter("favorites", false)}
                >
                  Show all artists
                </Button>
              }
            />
          ) : (
            <EmptyState
              icon={<Users className="size-10" />}
              heading="No artists yet"
              description="Import your music to see everyone who plays on it."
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
                {artists.map((artist) => (
                  <ArtistCard
                    key={artist.id}
                    artist={artist}
                    onToggleFavorite={handleToggleFavorite}
                  />
                ))}
              </div>
            }
            table={
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-10">
                      <span className="sr-only">Favorite</span>
                    </TableHead>
                    <SortableHead field="name" sort={tableSort}>
                      Name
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
                    <TableHead className="w-24 text-center">Sources</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {artists.map((artist, index) => (
                    <TableRow
                      key={artist.id}
                      className="group relative"
                      style={rowStaggerStyle(index)}
                    >
                      {/* Favorite */}
                      <TableCell className="relative w-10 text-center">
                        <RowHoverAccent />
                        <FavoriteToggle
                          isFavorited={artist.is_favorited === true}
                          onToggle={() => handleToggleFavorite(artist)}
                          size="sm"
                          label={artist.name}
                        />
                      </TableCell>
                      {/* Name */}
                      <TableCell
                        className="max-w-96 truncate"
                        title={artist.name}
                      >
                        <Link
                          to={`/artists/${artist.id}`}
                          viewTransition
                          state={backState}
                          className="font-medium text-text hover:text-primary transition-colors"
                        >
                          {artist.name}
                        </Link>
                      </TableCell>
                      {/* Tracks */}
                      <TableCell className="text-right tabular-nums text-text-muted text-sm">
                        {formatCount(artist.track_count ?? 0)}
                      </TableCell>
                      {/* Plays */}
                      <TableCell className="text-right tabular-nums text-text-muted text-sm">
                        {artist.play_count
                          ? formatCount(artist.play_count)
                          : "—"}
                      </TableCell>
                      {/* Sources */}
                      <TableCell className="w-24">
                        <ConnectorIcons
                          names={artist.connectors ?? []}
                          labelHidden
                          className="justify-center"
                        />
                      </TableCell>
                    </TableRow>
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
