import { type ReactNode, useMemo, useState } from "react";

import type { LibraryTrackSchema } from "#/api/generated/model";
import { AddToPlaylistDialog } from "#/components/shared/AddToPlaylistDialog";

import { EditTagsDialog } from "./EditTagsDialog";

/** What a track list opens for its rows. */
export interface TrackDialogActions {
  editTags: (track: LibraryTrackSchema) => void;
  addToPlaylist: (
    tracks: readonly LibraryTrackSchema[],
    onAdded?: () => void,
  ) => void;
}

type Subject =
  | { dialog: "tags"; track: LibraryTrackSchema }
  | {
      dialog: "playlist";
      tracks: readonly LibraryTrackSchema[];
      onAdded?: () => void;
    };

/**
 * The dialogs that act on the tracks of a list. Render `dialogs` beside the list,
 * not in it, so a dialog stays open when its track leaves the list.
 */
export function useTrackDialogs(): {
  actions: TrackDialogActions;
  dialogs: ReactNode;
} {
  // The subject outlives `open`, so a closing dialog keeps its content.
  const [subject, setSubject] = useState<Subject | null>(null);
  const [open, setOpen] = useState(false);
  const actions = useMemo<TrackDialogActions>(() => {
    const show = (next: Subject) => {
      setSubject(next);
      setOpen(true);
    };
    return {
      editTags: (track) => show({ dialog: "tags", track }),
      addToPlaylist: (tracks, onAdded) =>
        show({ dialog: "playlist", tracks, onAdded }),
    };
  }, []);

  return {
    actions,
    dialogs:
      subject?.dialog === "tags" ? (
        <EditTagsDialog
          open={open}
          onOpenChange={setOpen}
          track={subject.track}
        />
      ) : (
        subject && (
          <AddToPlaylistDialog
            open={open}
            onOpenChange={setOpen}
            tracks={subject.tracks}
            onAdded={subject.onAdded}
          />
        )
      ),
  };
}
