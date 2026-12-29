import { useMutation } from "@tanstack/react-query";
import { Loader2, RefreshCw, Search } from "lucide-react";
import { useMemo, useState } from "react";

import {
  listConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet,
  useListConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet,
} from "#/api/generated/connectors/connectors";
import type {
  ConnectorMetadataSchema,
  ConnectorPlaylistBrowseSchema,
  OperationStartedResponse,
} from "#/api/generated/model";
import { Button } from "#/components/ui/button";
import { Checkbox } from "#/components/ui/checkbox";
import {
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { SegmentedControl } from "#/components/ui/segmented-control";
import { Skeleton } from "#/components/ui/skeleton";
import { useSelectionSet } from "#/hooks/useSelectionSet";
import { useTrackSearch } from "#/hooks/useTrackSearch";
import { pluralize } from "#/lib/pluralize";

import { ConnectorPlaylistImportRow } from "./ConnectorPlaylistImportRow";
import { ConnectorPlaylistSelectRow } from "./ConnectorPlaylistSelectRow";
import { EmptyState } from "./EmptyState";
import { PlaylistRuleDialog } from "./PlaylistRuleDialog";
import { QueryStates } from "./QueryStates";
import { SearchInput } from "./SearchInput";

/**
 * On-demand picker: opened contextually from action buttons (Playlists
 * and Settings → Sync). Not a persistent route.
 *
 * Cache-first list + client-side filter (Spotify has no name search on
 * /me/playlists). "Refresh" forces a fetch + cache upsert. Selection spans
 * the whole list, so rows picked under one search survive the next; the
 * header checkbox still speaks only for the rows on screen. It resets on
 * close and emits via onConfirm.
 *
 * A playlist that Mixd has not seen in the account can't be picked. Import mode
 * still lists it, so that the user can remove its rules.
 */

const STATUS_FILTERS = [
  { value: "all", label: "All" },
  { value: "not_imported", label: "Not imported" },
  { value: "imported", label: "Imported" },
] as const;
type StatusFilter = (typeof STATUS_FILTERS)[number]["value"];

const ATTRIBUTE_FILTERS = [
  { value: "all", label: "Any kind" },
  { value: "collaborative", label: "Collaborative" },
  { value: "public", label: "Public" },
] as const;
type AttributeFilter = (typeof ATTRIBUTE_FILTERS)[number]["value"];

const NO_PLAYLISTS: ConnectorPlaylistBrowseSchema[] = [];

/** Its `name` is only the service's identifier, which says nothing to a reader. */
const NO_ACCESS_NAME = "Unavailable playlist";

const importableIds = (playlists: ConnectorPlaylistBrowseSchema[]) =>
  playlists
    .filter((p) => p.accessible)
    .map((p) => p.connector_playlist_identifier);

export interface PickedPlaylist {
  id: string;
  name: string;
}

interface ConnectorPlaylistPickerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The connector being browsed — drives the API call, title copy, + branding. */
  connector: ConnectorMetadataSchema;
  /**
   * Receives the selected playlists as `{id, name}` pairs. The browser
   * operates in external-ID space (provider identifiers), not internal
   * UUIDs — names tag along so the confirm dialog avoids a re-query.
   */
  onConfirm?: (playlists: PickedPlaylist[]) => void;
  /**
   * `import` (default) — multi-select with an Import action + per-row rule
   * menu, for the Playlists import flow. `select` — single-select,
   * click-a-row-to-confirm, with the import-only chrome stripped, for the
   * link-to-existing-playlist flow (emits exactly one playlist via onConfirm).
   * `rule` — multi-select, then one rule for all of them.
   */
  mode?: "import" | "select" | "rule";
  /** Gets the sync that applies the new rule, in `rule` mode. Null if the next
   * run applies it. */
  onRuleCreated?: (started: OperationStartedResponse | null) => void;
  /** List only the playlists that can take new songs. */
  onlyAddable?: boolean;
}

function PlaylistRowSkeleton() {
  return (
    <div className="flex items-center gap-3 py-2">
      <Skeleton className="size-4" />
      <Skeleton className="size-10 rounded-sm" />
      <div className="flex-1 space-y-1">
        <Skeleton className="h-4 w-48" />
        <Skeleton className="h-3 w-32" />
      </div>
      <Skeleton className="h-6 w-24 rounded-full" />
    </div>
  );
}

export function ConnectorPlaylistPickerDialog({
  open,
  onOpenChange,
  connector,
  onConfirm,
  mode = "import",
  onRuleCreated,
  onlyAddable = false,
}: ConnectorPlaylistPickerDialogProps) {
  const isSelect = mode === "select";
  const isImport = mode === "import";
  const { search, setSearch, deferredSearch, isSearching } = useTrackSearch();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [attributeFilter, setAttributeFilter] =
    useState<AttributeFilter>("all");
  const [ruleFor, setRuleFor] = useState<
    ConnectorPlaylistBrowseSchema[] | null
  >(null);

  const connectorName = connector.name;
  const connectorLabel = connector.display_name;

  const { data, isLoading, isLoadingError, error } =
    useListConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet(
      connectorName,
      { force_refresh: false },
      { query: { enabled: open } },
    );

  const refresh = useMutation({
    mutationFn: () =>
      listConnectorPlaylistsApiV1ConnectorsServicePlaylistsGet(connectorName, {
        force_refresh: true,
      }),
    // The spinner covers the round trip, so the list must be current first.
    meta: {
      errorLabel: `Failed to refresh ${connectorLabel} playlists`,
      invalidates: ["connector-playlists"],
      awaitInvalidation: true,
    },
  });

  const response = data?.status === 200 ? data.data : undefined;
  const listed = response?.data ?? NO_PLAYLISTS;
  const playlists = useMemo(
    () =>
      listed
        .filter(
          (p) => (p.accessible || isImport) && (p.can_add || !onlyAddable),
        )
        .map((p) => (p.accessible ? p : { ...p, name: NO_ACCESS_NAME })),
    [listed, isImport, onlyAddable],
  );

  const filtered = useMemo(() => {
    const needle = deferredSearch.trim().toLowerCase();
    return playlists.filter((p) => {
      if (needle && !p.name.toLowerCase().includes(needle)) return false;
      if (statusFilter !== "all" && p.import_status !== statusFilter)
        return false;
      if (attributeFilter === "collaborative" && !p.collaborative) return false;
      if (attributeFilter === "public" && !p.is_public) return false;
      return true;
    });
  }, [playlists, deferredSearch, statusFilter, attributeFilter]);

  // Selection is keyed on every playlist that can be imported and only scoped to
  // the visible rows for the header checkbox, so narrowing the search cannot
  // silently drop what the user already picked.
  const allIds = useMemo(() => importableIds(playlists), [playlists]);
  const filteredIds = useMemo(() => importableIds(filtered), [filtered]);
  const selection = useSelectionSet(allIds, { visibleIds: filteredIds });

  const handleOpenChange = (next: boolean) => {
    if (!next) {
      selection.clear();
      if (search) setSearch("");
      if (statusFilter !== "all") setStatusFilter("all");
      if (attributeFilter !== "all") setAttributeFilter("all");
    }
    onOpenChange(next);
  };

  const confirmSelection = () => {
    if (selection.size === 0) return;
    const picked = playlists.filter((p) =>
      selection.isSelected(p.connector_playlist_identifier),
    );
    if (!isImport) {
      setRuleFor(picked);
      return;
    }
    onConfirm?.(
      picked.map((p) => ({
        id: p.connector_playlist_identifier,
        name: p.name,
      })),
    );
  };

  const confirmOne = (p: ConnectorPlaylistBrowseSchema) => {
    onConfirm?.([{ id: p.connector_playlist_identifier, name: p.name }]);
    // The parent closes us via the controlled prop, bypassing
    // handleOpenChange's reset — run it here so a reopen starts clean.
    handleOpenChange(false);
  };

  return (
    <>
      <ResponsiveDialog
        open={open}
        onOpenChange={handleOpenChange}
        className="sm:max-w-2xl"
      >
        <DialogHeader className="pl-0 text-left">
          <div className="flex items-start justify-between gap-3">
            <div>
              <DialogTitle>
                {
                  {
                    import: `Import from ${connectorLabel}`,
                    select: `Pick a playlist on ${connectorLabel}`,
                    rule: `Choose playlists on ${connectorLabel}`,
                  }[mode]
                }
              </DialogTitle>
              <p className="mt-2 text-sm text-text-muted">
                {response?.from_cache
                  ? `Showing cached playlists. Refresh to pull the latest from ${connectorLabel}.`
                  : `Latest from ${connectorLabel}.`}
                {onlyAddable &&
                  " Only the ones that can take new songs are listed."}
              </p>
            </div>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => refresh.mutate()}
              disabled={refresh.isPending}
              aria-label={`Refresh from ${connectorLabel}`}
              // Level with the dialog's Close button.
              className="mobile-tap-area -mt-4"
            >
              {refresh.isPending ? (
                <Loader2 className="animate-spin" />
              ) : (
                <RefreshCw />
              )}
              Refresh
            </Button>
          </div>
        </DialogHeader>

        <div className="space-y-3">
          <SearchInput
            value={search}
            onChange={setSearch}
            icon={<Search className="size-4" />}
            placeholder="Search playlists…"
            aria-label={`Search ${connectorLabel} playlists`}
          />

          {mode !== "rule" && (
            <div className="flex flex-wrap items-center gap-2">
              <SegmentedControl
                label="Import status"
                options={STATUS_FILTERS}
                value={statusFilter}
                onValueChange={setStatusFilter}
                size="sm"
              />
              <SegmentedControl
                label="Kind of playlist"
                options={ATTRIBUTE_FILTERS}
                value={attributeFilter}
                onValueChange={setAttributeFilter}
                size="sm"
              />
            </div>
          )}
        </div>

        <div className="max-h-[50vh] min-h-48 overflow-y-auto rounded-md border">
          <QueryStates
            loading={isLoading}
            isError={isLoadingError}
            error={error}
            errorHeading={`Couldn't load ${connectorLabel} playlists`}
            skeleton={
              <div className="px-3 py-2">
                {Array.from({ length: 5 }).map((_, i) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: static skeleton
                  <PlaylistRowSkeleton key={i} />
                ))}
              </div>
            }
            isEmpty={filtered.length === 0}
            empty={
              <EmptyState
                heading={
                  playlists.length === 0
                    ? "No playlists"
                    : "No playlists match your filters"
                }
                description={
                  playlists.length === 0
                    ? `Connect ${connectorLabel} or create a playlist there to see it here.`
                    : "Try removing a filter or clearing the search."
                }
              />
            }
          >
            <div>
              {!isSelect && (
                <div className="sticky top-0 z-10 flex items-center gap-3 border-b bg-background px-3 py-2 text-xs text-text-muted max-sm:min-h-11 pointer-coarse:min-h-11">
                  <Checkbox
                    checked={selection.headerChecked}
                    onCheckedChange={() => selection.toggleAll()}
                    aria-label="Select all visible playlists"
                    className="mobile-tap-area"
                  />
                  <span>
                    {selection.visibleSize} of {filteredIds.length} selected
                    {selection.size > selection.visibleSize &&
                      ` · ${selection.size} in total`}
                    {isSearching && " · filtering…"}
                  </span>
                </div>
              )}
              {filtered.map((p) => {
                const id = p.connector_playlist_identifier;
                return isSelect ? (
                  <ConnectorPlaylistSelectRow
                    key={id}
                    playlist={p}
                    onSelect={confirmOne}
                  />
                ) : (
                  <ConnectorPlaylistImportRow
                    key={id}
                    playlist={p}
                    connectorName={connectorName}
                    selected={selection.isSelected(id)}
                    onSelectedChange={(next) => selection.toggle(id, next)}
                    onAddRule={
                      isImport
                        ? (playlist) => setRuleFor([playlist])
                        : undefined
                    }
                  />
                );
              })}
            </div>
          </QueryStates>
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={() => handleOpenChange(false)}>
            Cancel
          </Button>
          {!isSelect && (
            <Button disabled={selection.size === 0} onClick={confirmSelection}>
              {isImport ? "Import" : "Continue with"}{" "}
              {pluralize(selection.size, "playlist")}
            </Button>
          )}
        </DialogFooter>
      </ResponsiveDialog>
      {ruleFor && (
        <PlaylistRuleDialog
          open
          onOpenChange={(next) => {
            if (!next) setRuleFor(null);
          }}
          connector={connector}
          playlists={ruleFor}
          onCreated={(started) => {
            if (isImport) return;
            handleOpenChange(false);
            onRuleCreated?.(started);
          }}
        />
      )}
    </>
  );
}
