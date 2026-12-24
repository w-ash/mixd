import type { ReactNode } from "react";

import type { LibraryTrackSchema } from "#/api/generated/model";
import { LibraryScope } from "#/api/generated/model/libraryScope";
import { useListTracksApiV1TracksGet } from "#/api/generated/tracks/tracks";
import {
  CommandSearchItem,
  CommandSearchShell,
} from "#/components/shared/CommandSearchShell";
import { TrackResultRow } from "#/components/shared/TrackResultRow";
import { MIN_SEARCH_LENGTH, useTrackSearch } from "#/hooks/useTrackSearch";

interface CommandSearchListProps {
  onSelect: (track: LibraryTrackSchema) => void;
  /** Result page size. Default 10; the multi-select add dialog passes 20. */
  limit?: number;
  /**
   * Extra gate ANDed with `deferredSearch.length >= 2` for the query's
   * `enabled`. Default true; consumers inside a dialog pass its `open` flag so
   * the search doesn't fire before the surface is visible.
   */
  enabled?: boolean;
  /** Post-fetch filter: drop this track id before the empty-state check. */
  excludeTrackId?: string;
  placeholder?: string;
  /** cmdk `loop` — wrap keyboard navigation at the list ends. */
  loop?: boolean;
  /** `Command.List` height/overflow classes. */
  listClassName?: string;
  /** Rendered before each row's text block (e.g. a selection checkbox). */
  rowLeading?: (track: LibraryTrackSchema) => ReactNode;
  /** Rendered after each row's text block (e.g. an "Added" badge). */
  rowTrailing?: (track: LibraryTrackSchema) => ReactNode;
}

/**
 * Track search for every picker. It finds every track, also one that the user
 * has only skipped, which its row says.
 *
 * Holds the query, its min-2-chars threshold, and the
 * shared result row, in a `CommandSearchShell`.
 *
 * Mount it when its surface (a dialog) opens and unmount it on close: that
 * focuses the input and disposes the search.
 */
export function CommandSearchList({
  onSelect,
  limit = 10,
  enabled = true,
  excludeTrackId,
  placeholder = "Search tracks...",
  loop = false,
  listClassName,
  rowLeading,
  rowTrailing,
}: CommandSearchListProps) {
  const { search, setSearch, deferredSearch } = useTrackSearch();
  const isLongEnough = deferredSearch.length >= MIN_SEARCH_LENGTH;

  const { data, isLoading } = useListTracksApiV1TracksGet(
    { q: deferredSearch || undefined, library: LibraryScope.all, limit },
    { query: { enabled: enabled && isLongEnough } },
  );

  const tracks =
    data?.status === 200
      ? data.data.data.filter((t) => t.id !== excludeTrackId)
      : [];

  return (
    <CommandSearchShell
      search={search}
      onSearchChange={setSearch}
      placeholder={placeholder}
      loop={loop}
      listClassName={listClassName}
      isLoading={isLoading}
      emptyMessage={
        isLongEnough
          ? "No tracks found."
          : "Type at least 2 characters to search."
      }
    >
      {tracks.map((track) => (
        <CommandSearchItem
          key={track.id}
          value={track.id}
          onSelect={() => onSelect(track)}
        >
          <TrackResultRow
            track={track}
            leading={rowLeading?.(track)}
            trailing={rowTrailing?.(track)}
          />
        </CommandSearchItem>
      ))}
    </CommandSearchShell>
  );
}
