import { Bookmark, Music } from "lucide-react";
import { useCallback, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { useGetConnectorsApiV1ConnectorsGet } from "#/api/generated/connectors/connectors";
import { useListTracksApiV1TracksGet } from "#/api/generated/tracks/tracks";
import { keepPreviousRows, STALE } from "#/api/query-client";
import { PageHeader } from "#/components/layout/PageHeader";
import { ActiveFilterChips } from "#/components/library/ActiveFilterChips";
import {
  FilterPanelChevron,
  LibraryFilterPanel,
} from "#/components/library/LibraryFilterPanel";
import { SaveFiltersAsWorkflowDialog } from "#/components/library/SaveFiltersAsWorkflowDialog";
import { TrackSelectionBar } from "#/components/library/TrackSelectionBar";
import { TrackTable } from "#/components/library/TrackTable";
import { useTrackDialogs } from "#/components/library/useTrackDialogs";
import { EmptyState } from "#/components/shared/EmptyState";
import { ListSearchInput } from "#/components/shared/ListSearchInput";
import { PendingResults } from "#/components/shared/PendingResults";
import { QueryStates } from "#/components/shared/QueryStates";
import { ResultCount } from "#/components/shared/ResultCount";
import { ListRowsSkeleton } from "#/components/shared/skeletons";
import { TablePagination } from "#/components/shared/TablePagination";
import { Badge } from "#/components/ui/badge";
import { Button } from "#/components/ui/button";
import { Hint } from "#/components/ui/tooltip";
import { useLibraryFilters } from "#/hooks/useLibraryFilters";
import { useKeysetPagination, usePageInRange } from "#/hooks/usePagination";
import { useSelectionSet } from "#/hooks/useSelectionSet";
import { isConnectable } from "#/lib/connectors";
import { formatCount, formatList } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";

const PAGE_SIZE = 50;

const isOrAre = (count: number) => (count === 1 ? "is" : "are");

export function Library() {
  const { limit, offset, cursor, total, controls, rememberNextCursor } =
    useKeysetPagination({ defaultLimit: PAGE_SIZE });
  // The selection lives below the tracks query, but the filter-write callback
  // above it has to clear it — the ref bridges the two without re-running.
  const clearSelectionRef = useRef<(() => void) | null>(null);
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
    outsideLibraryView,
  } = useLibraryFilters({ onMutate: resetLocalState });

  // Auto-open when filters become active — from a chip or the URL as much as
  // from the panel itself — and never auto-close: only the user closes it.
  // Adjusted during render rather than in an effect, so the panel opens in the
  // same pass the count grows in, and an unrelated URL write (a search
  // keystroke, a sort) leaves a user's collapse alone.
  // The songs outside the library are a view that the header leads to, and the
  // header says so.
  const openerCount = activeCount - (filters.outsideLibrary ? 1 : 0);
  const [filterPanelOpen, setFilterPanelOpen] = useState(() => openerCount > 0);
  const [prevOpenerCount, setPrevOpenerCount] = useState(openerCount);
  if (openerCount !== prevOpenerCount) {
    setPrevOpenerCount(openerCount);
    if (openerCount > prevOpenerCount) setFilterPanelOpen(true);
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

  // Only the count: what this search finds outside the library.
  const { data: outsideData } = useListTracksApiV1TracksGet(
    { ...outsideLibraryView.query, sort: undefined, limit: 1 },
    { query: { staleTime: 30_000, enabled: !filters.outsideLibrary } },
  );
  const outsideTotal =
    !filters.outsideLibrary && outsideData?.status === 200
      ? (outsideData.data.total ?? 0)
      : 0;
  const outsideLibraryLink = {
    to: outsideLibraryView.to,
    onClick: resetLocalState,
  };

  const isLeavingPage = usePageInRange({ data, isFetching }, limit);
  const response = data?.status === 200 ? data.data : undefined;
  const tracks = response?.data ?? [];
  const facets = response?.facets ?? null;
  rememberNextCursor(isPlaceholderData ? undefined : response);

  const trackIds = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const selection = useSelectionSet(trackIds);
  clearSelectionRef.current = selection.clear;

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
          <>
            {!total
              ? "Your complete track collection."
              : filters.outsideLibrary
                ? `${formatCount(total)} track${pluralSuffix(total)} not in your library. A play, a like, a rating, a tag or a playlist brings one in.`
                : `${formatCount(total)} track${pluralSuffix(total)} across all services.`}
            {outsideTotal > 0 && (
              <>
                {" "}
                <Link
                  {...outsideLibraryLink}
                  className="underline underline-offset-2 transition-colors hover:text-primary"
                >
                  {formatCount(outsideTotal)} more {isOrAre(outsideTotal)} not
                  in your library.
                </Link>
              </>
            )}
          </>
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

        <Hint
          text={
            mappableCount === 0
              ? "Apply a preference, liked, source, or tag filter first"
              : "Save the current filters as a reusable workflow"
          }
        >
          <Button
            type="button"
            variant="outline"
            disabled={mappableCount === 0}
            onClick={() => setSaveWorkflowOpen(true)}
            className="gap-2"
          >
            <Bookmark className="size-3.5" />
            Save as Workflow
          </Button>
        </Hint>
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
              if (outsideTotal > 0) {
                return `${formatCount(outsideTotal)} ${hasFilters ? "matching " : ""}track${pluralSuffix(outsideTotal)} ${isOrAre(outsideTotal)} not in your library.`;
              }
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
              outsideTotal > 0 ? (
                <Button size="sm" variant="outline" asChild>
                  <Link {...outsideLibraryLink}>
                    Show tracks not in library
                  </Link>
                </Button>
              ) : !hasFilters ? (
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
            {...controls}
            onPageChange={(nextPage) => {
              selection.clear();
              controls.onPageChange(nextPage);
            }}
          />
        </PendingResults>
      </QueryStates>

      {dialogs}

      <TrackSelectionBar
        tracks={tracks}
        selection={selection}
        actions={actions}
      />
    </div>
  );
}
