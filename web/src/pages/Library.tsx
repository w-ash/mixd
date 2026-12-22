import { Bookmark, Music } from "lucide-react";
import { useCallback, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { useGetConnectorsApiV1ConnectorsGet } from "#/api/generated/connectors/connectors";
import type { LibraryTrackSchema } from "#/api/generated/model";
import { useListTracksApiV1TracksGet } from "#/api/generated/tracks/tracks";
import { keepPreviousRows, STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { ActiveFilterChips } from "#/components/library/ActiveFilterChips";
import {
  FilterPanelChevron,
  LibraryFilterPanel,
} from "#/components/library/LibraryFilterPanel";
import { SaveFiltersAsWorkflowDialog } from "#/components/library/SaveFiltersAsWorkflowDialog";
import { TrackTable } from "#/components/library/TrackTable";
import { useTrackDialogs } from "#/components/library/useTrackDialogs";
import { BulkSelectionBar } from "#/components/shared/BulkSelectionBar";
import { BulkTagDialog } from "#/components/shared/BulkTagDialog";
import { EmptyState } from "#/components/shared/EmptyState";
import { ListSearchInput } from "#/components/shared/ListSearchInput";
import { PendingResults } from "#/components/shared/PendingResults";
import { PreferenceMenu } from "#/components/shared/PreferenceMenu";
import type { PreferenceState } from "#/components/shared/PreferenceToggle";
import { QueryStates } from "#/components/shared/QueryStates";
import { ResultCount } from "#/components/shared/ResultCount";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TablePagination } from "#/components/shared/TablePagination";
import { Badge } from "#/components/ui/badge";
import { Button } from "#/components/ui/button";
import { useLibraryFilters } from "#/hooks/useLibraryFilters";
import { useKeysetPagination, usePageInRange } from "#/hooks/usePagination";
import { useSelectionSet } from "#/hooks/useSelectionSet";
import { useTrackPreference } from "#/hooks/useTrackPreference";
import { isConnectable } from "#/lib/connectors";
import { formatCount, formatList } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";

const PAGE_SIZE = 50;

/** The preference that all of the tracks have, or `undefined` if they differ. */
function sharedPreference(
  tracks: readonly LibraryTrackSchema[],
): PreferenceState | null | undefined {
  const [first, ...rest] = new Set(tracks.map((t) => t.preference ?? null));
  return rest.length === 0 ? first : undefined;
}

export function Library() {
  const {
    page,
    limit,
    offset,
    cursor,
    totalPages,
    setPage,
    rememberNextCursor,
  } = useKeysetPagination({ defaultLimit: PAGE_SIZE });
  // The selection lives below the tracks query, but the filter-write callback
  // above it has to clear it — the ref bridges the two without re-running.
  const clearSelectionRef = useRef<(() => void) | null>(null);
  const [bulkTagOpen, setBulkTagOpen] = useState(false);
  const [saveWorkflowOpen, setSaveWorkflowOpen] = useState(false);

  // Every filter write clears the selection, so the user can't silently bulk-tag
  // tracks they can no longer see.
  const resetLocalState = useCallback(() => {
    clearSelectionRef.current?.();
  }, []);
  const {
    filters,
    setFilter,
    setFilters,
    clear,
    activeCount,
    mappableCount,
    searchInput,
    tableSort,
    toQueryParams,
  } = useLibraryFilters({ onMutate: resetLocalState });

  // Auto-open when filters become active — from a chip or the URL as much as
  // from the panel itself — and never auto-close: only the user closes it.
  // Adjusted during render rather than in an effect, so the panel opens in the
  // same pass the count grows in, and an unrelated URL write (a search
  // keystroke, a sort) leaves a user's collapse alone.
  const [filterPanelOpen, setFilterPanelOpen] = useState(() => activeCount > 0);
  const [prevActiveCount, setPrevActiveCount] = useState(activeCount);
  if (activeCount !== prevActiveCount) {
    setPrevActiveCount(activeCount);
    if (activeCount > prevActiveCount) setFilterPanelOpen(true);
  }

  const {
    data,
    isLoading,
    isFetching,
    isLoadingError,
    error,
    isPlaceholderData,
  } = useListTracksApiV1TracksGet(
    {
      ...toQueryParams(),
      limit,
      offset,
      // Only pay for GROUP BYs when the user is looking at the filters.
      include_facets: filterPanelOpen,
      ...(cursor ? { cursor } : {}),
    },
    { query: { staleTime: 30_000, placeholderData: keepPreviousRows } },
  );

  const isLeavingPage = usePageInRange({ data, isFetching }, limit);
  const response = data?.status === 200 ? data.data : undefined;
  const tracks = response?.data ?? [];
  const total = response?.total ?? 0;
  const facets = response?.facets ?? null;
  rememberNextCursor(response);

  const trackIds = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const selection = useSelectionSet(trackIds);
  clearSelectionRef.current = selection.clear;
  const selectedTracks = tracks.filter((t) => selection.isSelected(t.id));

  const setPreference = useTrackPreference();
  const { actions, dialogs } = useTrackDialogs();

  // Connectors list for filter dropdown
  const { data: connectorsData } = useGetConnectorsApiV1ConnectorsGet({
    query: { staleTime: STALE.STATIC },
  });
  const connectors = connectorsData?.status === 200 ? connectorsData.data : [];

  const hasFilters = activeCount > 0 || Boolean(filters.search);

  return (
    <div>
      <title>Library — Mixd</title>
      <PageHeader
        title="Library"
        description={
          total > 0
            ? `${formatCount(total)} track${pluralSuffix(total)} across all services.`
            : "Your complete track collection."
        }
      />
      <ResultCount total={total} noun="track" />

      {/* Compact toolbar: search + Filters toggle + Save as Workflow */}
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <ListSearchInput
          value={searchInput}
          onChange={(next) => setFilter("search", next)}
          placeholder="Search tracks, artists, albums..."
          ariaLabel="Search tracks"
        />

        <Button
          type="button"
          variant="outline"
          onClick={() => setFilterPanelOpen(!filterPanelOpen)}
          aria-expanded={filterPanelOpen}
          aria-controls="library-filter-panel"
          className="gap-2"
        >
          <span>Filters</span>
          {activeCount > 0 && (
            <Badge variant="default" className="min-w-5 px-1.5 py-0">
              {activeCount}
              <span className="sr-only">
                {" "}
                active filter{pluralSuffix(activeCount)}
              </span>
            </Badge>
          )}
          <FilterPanelChevron expanded={filterPanelOpen} />
        </Button>

        <Button
          type="button"
          variant="outline"
          disabled={mappableCount === 0}
          onClick={() => setSaveWorkflowOpen(true)}
          title={
            mappableCount === 0
              ? "Apply a preference, liked, source, or tag filter first"
              : "Save the current filters as a reusable workflow"
          }
          className="gap-2"
        >
          <Bookmark className="size-3.5" />
          Save as Workflow
        </Button>
      </div>

      <LibraryFilterPanel
        expanded={filterPanelOpen}
        onClose={() => setFilterPanelOpen(false)}
        filters={filters}
        setFilter={setFilter}
        setFilters={setFilters}
        connectors={connectors}
        facets={facets}
      />

      <ActiveFilterChips
        filters={filters}
        setFilter={setFilter}
        onClearAll={clear}
      />

      {/* Mounted only while open so the form starts empty every time. */}
      {saveWorkflowOpen && (
        <SaveFiltersAsWorkflowDialog
          open
          onOpenChange={setSaveWorkflowOpen}
          filters={{
            preference: filters.preference,
            tags: filters.tags,
            tagMode: filters.tagMode,
            liked: filters.liked === null ? null : filters.liked === "true",
            connector: filters.connector,
          }}
          narrowsToLiked={!filters.preference && filters.liked !== "true"}
        />
      )}

      <QueryStates
        loading={isLoading || isLeavingPage}
        isError={isLoadingError}
        error={error}
        errorHeading="Failed to load tracks"
        skeleton={
          <ListRowsSkeleton
            rows={8}
            bars={["h-5 w-56", "h-5 w-32", "h-5 w-16"]}
          />
        }
        isEmpty={tracks.length === 0}
        empty={
          <EmptyState
            icon={<Music className="size-10" />}
            heading={hasFilters ? "No matching tracks" : "No tracks yet"}
            description={(() => {
              if (hasFilters) return "Try adjusting your search or filters.";
              const connectableLabels = connectors
                .filter((c) => isConnectable(c.auth_method))
                .map((c) => c.display_name);
              const source =
                connectableLabels.length > 0
                  ? formatList(connectableLabels, "disjunction")
                  : "a music service";
              return `Import your music from ${source} to see your library here.`;
            })()}
            action={
              !hasFilters ? (
                <Button size="sm" asChild>
                  <Link to="/settings/sync">Import Music</Link>
                </Button>
              ) : undefined
            }
          />
        }
      >
        {/* Track results — table on wide containers, cards on narrow */}
        <PendingResults pending={isPlaceholderData}>
          <TrackTable
            tracks={tracks}
            selection={selection}
            sort={tableSort}
            actions={actions}
          />

          <TablePagination
            page={page}
            totalPages={totalPages}
            total={total}
            limit={limit}
            onPageChange={(nextPage) => {
              selection.clear();
              setPage(nextPage);
            }}
          />
        </PendingResults>
      </QueryStates>

      <BulkTagDialog
        open={bulkTagOpen}
        onOpenChange={setBulkTagOpen}
        trackIds={Array.from(selection.selected)}
        onTagged={selection.clear}
      />
      {dialogs}

      {/* Last, because it docks to the bottom of the page. */}
      <BulkSelectionBar count={selection.size} onClear={selection.clear}>
        <Button
          variant="outline"
          size="sm"
          onClick={() => setBulkTagOpen(true)}
        >
          Add tags
        </Button>
        <PreferenceMenu
          align="start"
          value={sharedPreference(selectedTracks)}
          onChange={(state) =>
            setPreference(selectedTracks, state, selection.clear)
          }
        >
          <Button variant="outline" size="sm">
            Set preference
          </Button>
        </PreferenceMenu>
        <Button
          variant="outline"
          size="sm"
          onClick={() => actions.addToPlaylist(selectedTracks, selection.clear)}
        >
          Add to playlist
        </Button>
      </BulkSelectionBar>
    </div>
  );
}
