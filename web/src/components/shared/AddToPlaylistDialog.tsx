import { Loader2, Plus } from "lucide-react";
import { useDeferredValue, useState } from "react";
import { useNavigate } from "react-router";

import type {
  LibraryTrackSchema,
  PlaylistEntrySchema,
} from "#/api/generated/model";
import {
  useAddPlaylistTracksApiV1PlaylistsPlaylistIdTracksPost,
  useCreatePlaylistApiV1PlaylistsPost,
  useListPlaylistsApiV1PlaylistsGet,
} from "#/api/generated/playlists/playlists";
import {
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { formatCount, tracksLabel } from "#/lib/format";
import { pluralSuffix } from "#/lib/pluralize";
import { toasts } from "#/lib/toasts";

import { CommandSearchItem, CommandSearchShell } from "./CommandSearchShell";

const RESULT_LIMIT = 20;
const NEW_PLAYLIST = "new";

type FiledTrack = Pick<LibraryTrackSchema, "id" | "title">;

interface AddToPlaylistDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  tracks: readonly FiledTrack[];
  /** Runs after the tracks are in the playlist. */
  onAdded?: () => void;
}

/** A playlist can hold a track twice, so say when it now does. */
function describeRepeats(
  tracks: readonly FiledTrack[],
  entries: readonly PlaylistEntrySchema[],
): string | undefined {
  const times = new Map<string, number>();
  for (const { track } of entries) {
    if (track.id) times.set(track.id, (times.get(track.id) ?? 0) + 1);
  }
  const repeats = tracks.filter(({ id }) => (times.get(id) ?? 0) > 1).length;
  if (repeats === 0) return undefined;
  return tracks.length === 1
    ? "It was already there, so it's now in the playlist more than once."
    : `${repeats} of them ${repeats === 1 ? "was" : "were"} already there, and ${repeats === 1 ? "is" : "are"} now in it more than once.`;
}

/** File tracks at the end of a playlist: one that exists, or one made here. */
export function AddToPlaylistDialog({
  open,
  onOpenChange,
  ...rest
}: AddToPlaylistDialogProps) {
  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={onOpenChange}
      className="sm:max-w-md"
    >
      <DialogHeader>
        <DialogTitle>Add to playlist</DialogTitle>
        <DialogDescription className="line-clamp-2">
          {tracksLabel(rest.tracks)}
        </DialogDescription>
      </DialogHeader>
      <PlaylistPicker onClose={() => onOpenChange(false)} {...rest} />
    </ResponsiveDialog>
  );
}

/** Mounted while the dialog is open, so each search starts empty. */
function PlaylistPicker({
  tracks,
  onAdded,
  onClose,
}: Pick<AddToPlaylistDialogProps, "tracks" | "onAdded"> & {
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const [search, setSearch] = useState("");
  /** The row whose write is out, if one is. */
  const [pickedRow, setPickedRow] = useState<string | null>(null);

  const typedName = search.trim();
  const query = useDeferredValue(typedName);
  const { data, isLoading, isLoadingError, isPlaceholderData } =
    useListPlaylistsApiV1PlaylistsGet(
      { q: query || undefined, limit: RESULT_LIMIT },
      { query: { placeholderData: (previous) => previous } },
    );
  const isSettled = !isLoading && !isPlaceholderData && query === typedName;
  // The last answer stays up while the next one loads, less the names that no
  // longer match, so Enter never picks a playlist that the text rules out.
  const lowerName = typedName.toLowerCase();
  const playlists = (data?.status === 200 ? data.data.data : []).filter((p) =>
    p.name.toLowerCase().includes(lowerName),
  );
  const canCreate =
    isSettled &&
    typedName !== "" &&
    !playlists.some((p) => p.name.toLowerCase() === lowerName);

  const add = useAddPlaylistTracksApiV1PlaylistsPlaylistIdTracksPost({
    mutation: {
      onSuccess: (response) => {
        if (response.status !== 200) return;
        const { id, name, entries } = response.data;
        toasts.success(`Added ${tracksLabel(tracks)} to ${name}`, {
          description: describeRepeats(tracks, entries),
          action: {
            label: "View playlist",
            onClick: () => navigate(`/playlists/${id}`),
          },
        });
      },
      meta: { errorLabel: "Failed to add to playlist" },
    },
  });
  const addTo = (playlistId: string) =>
    add.mutate(
      { playlistId, data: { track_ids: tracks.map(({ id }) => id) } },
      {
        // Not called once the dialog is closed, so a late answer closes no other.
        onSuccess: () => {
          onAdded?.();
          onClose();
        },
      },
    );
  // If only the add fails, the new playlist is in the results, ready to pick.
  const create = useCreatePlaylistApiV1PlaylistsPost({
    mutation: {
      onSuccess: (response) => {
        if (response.status === 201) addTo(response.data.id);
      },
      meta: { errorLabel: "Failed to create playlist" },
    },
  });
  const isPending = create.isPending || add.isPending;

  const row = (id: string, pick: () => void) => ({
    value: id,
    disabled: isPending,
    onSelect: () => {
      setPickedRow(id);
      pick();
    },
  });
  const spinner = (id: string) =>
    isPending &&
    pickedRow === id && (
      <Loader2 className="size-4 shrink-0 animate-spin text-text-muted" />
    );

  return (
    <CommandSearchShell
      search={search}
      onSearchChange={setSearch}
      placeholder="Find a playlist, or name a new one…"
      loop
      // One height, so the dialog holds still while the results change.
      listClassName="h-72"
      isLoading={!isSettled && playlists.length === 0}
      emptyMessage={
        isLoadingError
          ? "Your playlists didn't load. You can still name a new one."
          : "No playlists yet. Type a name to make the first."
      }
    >
      {playlists.map(({ id, name, track_count }) => (
        <CommandSearchItem key={id} {...row(id, () => addTo(id))}>
          <span className="min-w-0 flex-1 truncate font-medium text-text">
            {name}
          </span>
          {spinner(id) || (
            <span className="shrink-0 text-xs text-text-muted tabular-nums">
              {formatCount(track_count)} track{pluralSuffix(track_count)}
            </span>
          )}
        </CommandSearchItem>
      ))}
      {canCreate && (
        <CommandSearchItem
          {...row(NEW_PLAYLIST, () =>
            create.mutate({ data: { name: typedName } }),
          )}
        >
          <Plus className="size-4 shrink-0 text-text-muted" />
          <span className="min-w-0 flex-1 truncate text-text-muted">
            New playlist{" "}
            <span className="font-medium text-text">{typedName}</span>
          </span>
          {spinner(NEW_PLAYLIST)}
        </CommandSearchItem>
      )}
    </CommandSearchShell>
  );
}
