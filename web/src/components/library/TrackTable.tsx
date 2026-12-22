import { CircleDashed, Heart, MoreHorizontal } from "lucide-react";
import { memo } from "react";
import { Link } from "react-router";

import type { LibraryTrackSchema } from "#/api/generated/model";
import type { TrackDialogActions } from "#/components/library/useTrackDialogs";
import { ArtistCredits } from "#/components/shared/ArtistCredits";
import { useBackLinkState } from "#/components/shared/BackLink";
import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { PreferenceMenu } from "#/components/shared/PreferenceMenu";
import {
  PreferenceBadge,
  preferenceName,
} from "#/components/shared/PreferenceToggle";
import { ResponsiveTable } from "#/components/shared/ResponsiveTable";
import type { TableSort } from "#/components/shared/SortableHead";
import { SortableHead } from "#/components/shared/SortableHead";
import { TableCard } from "#/components/shared/TableCard";
import { TagChip } from "#/components/shared/TagChip";
import { TitleLink } from "#/components/shared/TitleLink";
import {
  RowHoverAccent,
  rowStaggerStyle,
} from "#/components/shared/table-row-motion";
import { Checkbox } from "#/components/ui/checkbox";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "#/components/ui/dropdown-menu";
import { IconButton } from "#/components/ui/icon-button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "#/components/ui/table";
import type { SortField } from "#/hooks/useLibraryFilters";
import type { SelectionSet } from "#/hooks/useSelectionSet";
import {
  type SetTrackPreference,
  useTrackPreference,
} from "#/hooks/useTrackPreference";
import {
  formatArtists,
  formatCount,
  formatDuration,
  formatRelativeTime,
} from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";
import { cn } from "#/lib/utils";

/** Chips on a card, and in a row with room for the album. */
const TAGS_PREVIEW_CAP = 3;

/** Quiet at rest, and no taller than the row's text, so every row is one height. */
const ROW_BUTTON =
  "-my-1 align-middle text-text-faint data-[state=open]:bg-accent data-[state=open]:text-text";

interface TagRowChipsProps {
  tags: string[];
  cap?: number;
  className?: string;
}

/** Inline tag list for a track row — shows first few chips, then "+N". */
function TagRowChips({
  tags,
  cap = TAGS_PREVIEW_CAP,
  className,
}: TagRowChipsProps) {
  const visible = tags.slice(0, cap);
  const overflow = tags.length - visible.length;
  return (
    <div className={cn("flex flex-wrap items-center gap-1", className)}>
      {visible.map((tag) => (
        <TagChip key={tag} tag={tag} />
      ))}
      {overflow > 0 && (
        <span className="font-mono text-xs text-text-muted">+{overflow}</span>
      )}
    </div>
  );
}

interface PreferenceControlProps {
  track: LibraryTrackSchema;
  setPreference: SetTrackPreference;
}

/**
 * The preference badge, or a faint mark when there is none, as a menu button.
 * Memoized, as `RowMenu` is: menus are most of a row's cost, and a selection
 * change renders every row.
 */
const PreferenceControl = memo(function PreferenceControl({
  track,
  setPreference,
}: PreferenceControlProps) {
  const state = track.preference ?? null;
  return (
    <PreferenceMenu
      value={state}
      onChange={(next) => setPreference([track], next)}
    >
      <IconButton
        label={`Preference for ${track.title}: ${state ? preferenceName(state) : "not set"}`}
        size="icon-xs"
        className={ROW_BUTTON}
      >
        {state ? (
          <PreferenceBadge state={state} decorative />
        ) : (
          <CircleDashed className="size-3.5" />
        )}
      </IconButton>
    </PreferenceMenu>
  );
});

interface RowMenuProps {
  track: LibraryTrackSchema;
  actions: TrackDialogActions;
}

const RowMenu = memo(function RowMenu({ track, actions }: RowMenuProps) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <IconButton
          label={`More actions for ${track.title}`}
          size="icon-xs"
          className={ROW_BUTTON}
        >
          <MoreHorizontal className="size-4" />
        </IconButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => actions.editTags(track)}>
          Edit tags…
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => actions.addToPlaylist([track])}>
          Add to playlist…
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
});

interface TrackCardProps {
  track: LibraryTrackSchema;
  selected: boolean;
  onSelectedChange?: (next: boolean) => void;
  setPreference: SetTrackPreference;
  actions: TrackDialogActions;
}

/**
 * Card representation of a track row — used by ResponsiveTable below the
 * @2xl container threshold (typically iPhone / iPad portrait widths).
 */
function TrackCard({
  track,
  selected,
  onSelectedChange,
  setPreference,
  actions,
}: TrackCardProps) {
  const backLinkState = useBackLinkState();
  return (
    <TableCard
      leading={
        onSelectedChange ? (
          <Checkbox
            aria-label={`Select ${track.title}`}
            checked={selected}
            onCheckedChange={(checked) => onSelectedChange(checked === true)}
            className="mt-1 shrink-0"
          />
        ) : undefined
      }
      trailing={
        <div className="flex flex-col gap-7">
          <RowMenu track={track} actions={actions} />
          <PreferenceControl track={track} setPreference={setPreference} />
        </div>
      }
    >
      <div className="flex items-baseline justify-between gap-2">
        <TitleLink
          to={`/library/${track.id}`}
          state={backLinkState}
          viewTransition
        >
          {track.title}
        </TitleLink>
        {track.is_liked && (
          <Heart
            className="size-3.5 shrink-0 text-status-liked"
            aria-label="Liked"
          />
        )}
      </div>
      <p className="truncate text-sm text-text-muted">
        <ArtistCredits artists={track.artists} />
      </p>
      <div className="mt-1.5 flex items-center gap-3 text-xs text-text-muted">
        {track.album && <span className="truncate">{track.album}</span>}
        <span className="shrink-0 tabular-nums">
          {formatDuration(track.duration_ms)}
        </span>
        {track.total_plays ? (
          <span
            className="shrink-0 tabular-nums"
            title={track.last_played ?? undefined}
          >
            {formatCount(track.total_plays)} play
            {pluralSuffix(track.total_plays)}
          </span>
        ) : null}
      </div>
      {track.tags && track.tags.length > 0 && (
        <div className="mt-2">
          <TagRowChips tags={track.tags} />
        </div>
      )}
      {track.connector_names.length > 0 && (
        <div className="mt-2 flex gap-1">
          {track.connector_names.map((name) => (
            <ConnectorIcon key={name} name={name} labelHidden />
          ))}
        </div>
      )}
    </TableCard>
  );
}

interface TrackTableProps {
  tracks: LibraryTrackSchema[];
  /**
   * Bulk-selection state. Omitted on views with no bulk actions — the select
   * column and the per-row checkboxes disappear with it.
   */
  selection?: SelectionSet;
  /** Omitted where the caller owns no sort state; headers go plain. */
  sort?: TableSort<SortField>;
  /** What the row menu opens, from `useTrackDialogs`. */
  actions: TrackDialogActions;
}

/**
 * Canonical track result list: a full column table on wide content areas, a
 * card list on narrow ones. Shared by the Library and by an artist's tracks so
 * a row reads the same wherever tracks are listed.
 */
export function TrackTable({
  tracks,
  selection,
  sort,
  actions,
}: TrackTableProps) {
  const setPreference = useTrackPreference();
  const backLinkState = useBackLinkState();

  return (
    <ResponsiveTable
      cards={
        <div className="flex flex-col gap-2">
          {tracks.map((track) => (
            <TrackCard
              key={track.id}
              track={track}
              selected={selection?.isSelected(track.id) ?? false}
              onSelectedChange={
                selection
                  ? (checked) => selection.toggle(track.id, checked)
                  : undefined
              }
              setPreference={setPreference}
              actions={actions}
            />
          ))}
        </div>
      }
      table={
        <Table>
          <TableHeader>
            <TableRow>
              {selection && (
                <TableHead className="w-8">
                  <Checkbox
                    aria-label="Select all rows on this page"
                    checked={selection.headerChecked}
                    onCheckedChange={selection.toggleAll}
                  />
                </TableHead>
              )}
              <TableHead className="w-8">
                <span className="sr-only">Liked</span>
              </TableHead>
              <SortableHead
                field="title"
                sort={sort}
                fit="flex"
                className="w-3/5"
              >
                Title
              </SortableHead>
              <TableHead fit="flex" className="w-2/5">
                Artist
              </TableHead>
              <TableHead fit="hide-first">Album</TableHead>
              <SortableHead field="duration" sort={sort} className="text-right">
                Duration
              </SortableHead>
              <SortableHead field="plays" sort={sort} className="text-right">
                Plays
              </SortableHead>
              <SortableHead field="last_played" sort={sort}>
                Last Played
              </SortableHead>
              <TableHead className="text-center">Pref</TableHead>
              <TableHead fit="hide-middle">Tags</TableHead>
              <TableHead fit="hide-second" className="text-center">
                Sources
              </TableHead>
              <TableHead className="w-8">
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {tracks.map((track, index) => (
              <TableRow
                key={track.id}
                className="group relative"
                style={rowStaggerStyle(index)}
              >
                {/* Select */}
                {selection && (
                  <TableCell className="w-8 text-center">
                    <Checkbox
                      aria-label={`Select ${track.title}`}
                      checked={selection.isSelected(track.id)}
                      onCheckedChange={(checked) =>
                        selection.toggle(track.id, checked === true)
                      }
                    />
                  </TableCell>
                )}
                {/* Liked */}
                <TableCell className="relative w-8 text-center">
                  <RowHoverAccent />
                  {track.is_liked && (
                    <Heart
                      className="mx-auto size-3.5 text-status-liked -translate-y-px"
                      aria-label="Liked"
                    />
                  )}
                </TableCell>
                {/* Title */}
                <TableCell fit="flex" className="w-3/5" title={track.title}>
                  <Link
                    to={`/library/${track.id}`}
                    state={backLinkState}
                    viewTransition
                    className="font-medium text-text hover:text-primary transition-colors"
                  >
                    {track.title}
                  </Link>
                </TableCell>
                {/* Artist */}
                <TableCell
                  fit="flex"
                  className="w-2/5 text-text-muted text-sm"
                  title={formatArtists(track.artists)}
                >
                  <ArtistCredits artists={track.artists} />
                </TableCell>
                {/* Album */}
                <TableCell
                  fit="hide-first"
                  className="max-w-48 truncate text-text-muted text-sm"
                  title={track.album ?? undefined}
                >
                  {track.album ?? "—"}
                </TableCell>
                {/* Duration */}
                <TableCell className="text-right tabular-nums text-text-muted text-sm">
                  {formatDuration(track.duration_ms)}
                </TableCell>
                {/* Plays */}
                <TableCell className="text-right tabular-nums text-text-muted text-sm">
                  {track.total_plays ? formatCount(track.total_plays) : "—"}
                </TableCell>
                {/* Last Played */}
                <TableCell
                  className="text-text-muted text-sm"
                  title={track.last_played ?? undefined}
                >
                  {track.last_played
                    ? formatRelativeTime(track.last_played)
                    : "—"}
                </TableCell>
                {/* Preference */}
                <TableCell className="text-center">
                  <PreferenceControl
                    track={track}
                    setPreference={setPreference}
                  />
                </TableCell>
                {/* Tags */}
                <TableCell fit="hide-middle">
                  {track.tags && track.tags.length > 0 && (
                    <>
                      <TagRowChips
                        tags={track.tags}
                        cap={1}
                        className="flex-nowrap @min-[75rem]/table:hidden"
                      />
                      <TagRowChips
                        tags={track.tags}
                        className="hidden @min-[75rem]/table:flex"
                      />
                    </>
                  )}
                </TableCell>
                {/* Sources */}
                <TableCell fit="hide-second">
                  <span className="flex justify-center gap-1">
                    {track.connector_names.map((name) => (
                      <ConnectorIcon key={name} name={name} labelHidden />
                    ))}
                  </span>
                </TableCell>
                <TableCell className="w-8 text-center">
                  <RowMenu track={track} actions={actions} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      }
    />
  );
}
