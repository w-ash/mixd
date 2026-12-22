import { Download, ListMusic } from "lucide-react";
import { memo, useMemo, useState } from "react";

import { useGetConnectorsApiV1ConnectorsGet } from "#/api/generated/connectors/connectors";
import type {
  ConnectorLinkBriefSchema,
  PlaylistSummarySchema,
} from "#/api/generated/model";
import { useListPlaylistsApiV1PlaylistsGet } from "#/api/generated/playlists/playlists";
import { keepPreviousRows, STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { useBackLinkState } from "#/components/shared/BackLink";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import {
  ConnectorPlaylistPickerDialog,
  type PickedPlaylist,
} from "#/components/shared/ConnectorPlaylistPickerDialog";
import { CreatePlaylistModal } from "#/components/shared/CreatePlaylistModal";
import { EmptyState } from "#/components/shared/EmptyState";
import { ImportPlaylistsConfirmDialog } from "#/components/shared/ImportPlaylistsConfirmDialog";
import { ListSearchInput } from "#/components/shared/ListSearchInput";
import { NoMatches } from "#/components/shared/NoMatches";
import { PendingResults } from "#/components/shared/PendingResults";
import { QueryStates } from "#/components/shared/QueryStates";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import { ResultCount } from "#/components/shared/ResultCount";
import { SortableHead } from "#/components/shared/SortableHead";
import { type SortOption, SortSelect } from "#/components/shared/SortSelect";
import {
  StatusIndicator,
  syncStatusVariant,
} from "#/components/shared/StatusIndicator";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TableCard } from "#/components/shared/TableCard";
import { TablePagination } from "#/components/shared/TablePagination";
import { TitleLink } from "#/components/shared/TitleLink";
import { Button } from "#/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "#/components/ui/tooltip";
import { type SortState, toSortParam } from "#/hooks/sort-param";
import { useListFilters } from "#/hooks/useListFilters";
import { usePageInRange, usePagination } from "#/hooks/usePagination";
import { getConnectorLabel } from "#/lib/connector-brand";
import { decodeHtmlEntities, formatCount, formatDate } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";
import { formatDirectionLabel, type SyncDirection } from "#/lib/sync-direction";
import { getSyncStatusConfig } from "#/lib/sync-status";
import { numericCellClass } from "#/lib/utils";

type PlaylistSortField = "name" | "track_count" | "updated_at";

const SORT_LABELS: Record<PlaylistSortField, string> = {
  name: "Name",
  track_count: "Tracks",
  updated_at: "Updated",
};

const SORT_OPTIONS: readonly SortOption<PlaylistSortField>[] = [
  { field: "updated_at", dir: "desc", label: "Latest update" },
  { field: "updated_at", dir: "asc", label: "Oldest update" },
  { field: "name", dir: "asc", label: "Name A–Z" },
  { field: "name", dir: "desc", label: "Name Z–A" },
  { field: "track_count", dir: "desc", label: "Most tracks" },
  { field: "track_count", dir: "asc", label: "Fewest tracks" },
];

const DEFAULT_SORT: SortState<PlaylistSortField> = {
  field: "updated_at",
  dir: "desc",
};

/**
 * The services a playlist is linked to, each with its sync status. In a `dense`
 * list a settled status is only an icon, and its words are in the tooltip.
 */
function LinkedServices({
  links,
  dense = false,
}: {
  links: ConnectorLinkBriefSchema[];
  dense?: boolean;
}) {
  return (
    <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
      {links.map(({ connector_name, sync_status, sync_direction }) => {
        const service = getConnectorLabel(connector_name);
        const { label, settled } = getSyncStatusConfig(sync_status);
        const detail = formatDirectionLabel(
          sync_direction as SyncDirection,
          service,
        );
        return (
          <Tooltip key={connector_name}>
            <TooltipTrigger asChild>
              <button
                type="button"
                className="inline-flex cursor-default items-center gap-1.5 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <ConnectorIcon name={connector_name} labelHidden />
                <span className="sr-only">{service}</span>
                <StatusIndicator
                  variant={syncStatusVariant(sync_status)}
                  label={label}
                  labelHidden={dense && settled}
                />
              </button>
            </TooltipTrigger>
            <TooltipContent>
              {label}
              <span className="block text-text-muted">{detail}</span>
            </TooltipContent>
          </Tooltip>
        );
      })}
    </span>
  );
}

interface PlaylistProps {
  playlist: PlaylistSummarySchema;
}

function PlaylistTitle({ playlist }: PlaylistProps) {
  return (
    <TitleLink
      to={`/playlists/${playlist.id}`}
      viewTransition
      state={useBackLinkState()}
    >
      {playlist.name}
    </TitleLink>
  );
}

/** A playlist when the content area is too narrow for the table. */
const PlaylistCard = memo(function PlaylistCard({ playlist }: PlaylistProps) {
  return (
    <TableCard>
      <PlaylistTitle playlist={playlist} />
      {playlist.description && (
        <p className="mt-0.5 line-clamp-1 text-xs text-text-muted">
          {decodeHtmlEntities(playlist.description)}
        </p>
      )}
      <div className="mt-1.5 flex items-center gap-3 text-xs text-text-muted">
        <span className="tabular-nums">
          {formatCount(playlist.track_count)} track
          {pluralSuffix(playlist.track_count)}
        </span>
        <span aria-hidden="true">·</span>
        <span>Updated {formatDate(playlist.updated_at)}</span>
      </div>
      {playlist.connector_links.length > 0 && (
        <div className="mt-2">
          <LinkedServices links={playlist.connector_links} />
        </div>
      )}
    </TableCard>
  );
});

/** A playlist as a table row. */
const PlaylistRow = memo(function PlaylistRow({ playlist }: PlaylistProps) {
  const description =
    playlist.description && decodeHtmlEntities(playlist.description);
  return (
    <TableRow>
      <TableCell fit="flex" title={playlist.name}>
        <PlaylistTitle playlist={playlist} />
        {description && (
          <p
            className="mt-0.5 truncate text-xs text-text-muted"
            title={description}
          >
            {description}
          </p>
        )}
      </TableCell>
      <TableCell className={numericCellClass}>
        {formatCount(playlist.track_count)}
      </TableCell>
      <TableCell className="pl-6">
        <LinkedServices links={playlist.connector_links} dense />
      </TableCell>
      <TableCell className="text-right text-xs text-text-muted">
        {formatDate(playlist.updated_at)}
      </TableCell>
    </TableRow>
  );
});

export function Playlists() {
  const { limit, offset, controlsFor } = usePagination();
  const { search, searchInput, setSearch, sort, tableSort } = useListFilters({
    sortLabels: SORT_LABELS,
    defaultSort: DEFAULT_SORT,
  });
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pendingImport, setPendingImport] = useState<PickedPlaylist[]>([]);

  const { data: connectorsData } = useGetConnectorsApiV1ConnectorsGet({
    query: { staleTime: STALE.STATIC },
  });

  const importSource = useMemo(() => {
    const connectors =
      connectorsData?.status === 200 ? connectorsData.data : [];
    return connectors.find((c) => c.capabilities.includes("playlist_import"));
  }, [connectorsData]);

  const {
    data,
    isLoading,
    isFetching,
    isLoadingError,
    error,
    isPlaceholderData,
  } = useListPlaylistsApiV1PlaylistsGet(
    { q: search ?? undefined, sort: toSortParam(sort), limit, offset },
    { query: { staleTime: STALE.MEDIUM, placeholderData: keepPreviousRows } },
  );

  const isLeavingPage = usePageInRange({ data, isFetching }, limit);
  const response = data?.status === 200 ? data.data : undefined;
  const playlists = response?.data ?? [];
  const total = response?.total ?? 0;

  return (
    <div>
      <title>Playlists — Mixd</title>
      <PageHeader
        title="Playlists"
        description="Your canonical playlists across all services."
        action={
          <>
            {importSource && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => setPickerOpen(true)}
              >
                <Download className="size-3.5" />
                Import from {importSource.display_name}
              </Button>
            )}
            <CreatePlaylistModal />
          </>
        }
      />
      {importSource && (
        <ConnectorPlaylistPickerDialog
          open={pickerOpen}
          onOpenChange={setPickerOpen}
          connector={importSource}
          onConfirm={(picked) => {
            setPendingImport(picked);
            setPickerOpen(false);
          }}
        />
      )}
      {importSource && (
        <ImportPlaylistsConfirmDialog
          open={pendingImport.length > 0}
          onOpenChange={(open) => {
            if (!open) setPendingImport([]);
          }}
          connector={importSource}
          playlists={pendingImport}
          onImported={() => setPendingImport([])}
        />
      )}

      <ResultCount total={total} noun="playlist" />

      <div className="@container mb-4">
        <div className="flex flex-wrap items-center gap-3">
          <ListSearchInput
            value={searchInput}
            onChange={setSearch}
            placeholder="Search playlists..."
            ariaLabel="Search playlists"
          />
          {/* `ResponsiveTable` shows a table, with sortable headers, from 672px. */}
          <SortSelect
            label="Sort playlists"
            sort={tableSort}
            options={SORT_OPTIONS}
            className="w-38 @min-[672px]:hidden"
          />
        </div>
      </div>

      <QueryStates
        loading={isLoading || isLeavingPage}
        isError={isLoadingError}
        error={error}
        errorHeading="Failed to load playlists"
        skeleton={
          <ListRowsSkeleton
            rows={5}
            bars={["h-5 w-48", "h-5 w-16", "h-5 w-24", "h-5 w-32"]}
          />
        }
        isEmpty={playlists.length === 0}
        empty={
          search ? (
            <NoMatches
              icon={<ListMusic className="size-10" />}
              noun="playlists"
              onClear={() => setSearch("")}
            />
          ) : (
            <EmptyState
              icon={<ListMusic className="size-10" />}
              heading="No playlists yet"
              description="Create your first playlist to start curating your music collection."
              action={<CreatePlaylistModal />}
            />
          )
        }
      >
        <PendingResults pending={isPlaceholderData}>
          <ResponsiveTable
            cards={
              <div className="flex flex-col gap-2">
                {playlists.map((playlist) => (
                  <PlaylistCard key={playlist.id} playlist={playlist} />
                ))}
              </div>
            }
            table={
              <Table>
                <TableHeader>
                  {/* Minimum widths keep the columns still when the rows change. */}
                  <TableRow>
                    <SortableHead field="name" sort={tableSort} fit="flex">
                      Name
                    </SortableHead>
                    <SortableHead
                      field="track_count"
                      sort={tableSort}
                      className="min-w-20 text-right"
                    >
                      Tracks
                    </SortableHead>
                    <TableHead className="min-w-64 pl-6">Services</TableHead>
                    <SortableHead
                      field="updated_at"
                      sort={tableSort}
                      className="min-w-28 text-right"
                    >
                      Updated
                    </SortableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {playlists.map((playlist) => (
                    <PlaylistRow key={playlist.id} playlist={playlist} />
                  ))}
                </TableBody>
              </Table>
            }
          />

          <TablePagination {...controlsFor(total)} />
        </PendingResults>
      </QueryStates>
    </div>
  );
}
