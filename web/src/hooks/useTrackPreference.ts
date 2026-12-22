import { useCallback } from "react";

import type {
  LibraryTrackSchema,
  PreferenceState,
} from "#/api/generated/model";
import type { PreferenceChangeSchema } from "#/api/generated/model/preferenceChangeSchema";
import { batchSetTrackPreferencesApiV1TracksPreferencesBatchPost } from "#/api/generated/tracks/tracks";
import { preferenceName } from "#/components/shared/PreferenceToggle";
import { useTrackWrite } from "#/hooks/useTrackWrite";
import { useUndoToast } from "#/hooks/useUndoToast";
import { tracksLabel } from "#/lib/format";

type RatedTrack = Pick<LibraryTrackSchema, "id" | "title" | "preference">;

/** `onSaved` runs after the server accepts the change. */
export type SetTrackPreference = (
  tracks: readonly RatedTrack[],
  state: PreferenceState | null,
  onSaved?: () => void,
) => void;

const toWrite = (changes: PreferenceChangeSchema[]) => ({
  changes: new Map(
    changes.map(({ track_id, state }) => [
      track_id,
      () => ({ preference: state }),
    ]),
  ),
  send: () =>
    batchSetTrackPreferencesApiV1TracksPreferencesBatchPost({ changes }),
});

/**
 * Set or clear the preference of one track or many, on every page that shows it.
 * A change that is saved offers an Undo, which gives each track the preference it
 * had on the server.
 */
export function useTrackPreference(): SetTrackPreference {
  const write = useTrackWrite();
  const undoToast = useUndoToast();

  return useCallback<SetTrackPreference>(
    (tracks, state, onSaved) => {
      const changing = tracks.filter((t) => (t.preference ?? null) !== state);
      if (changing.length === 0) return;
      const what = tracksLabel(changing);

      void write({
        ...toWrite(changing.map(({ id }) => ({ track_id: id, state }))),
        errorLabel: "Failed to set preference",
        onSaved: (_response, before) => {
          const old = changing.map((track) => ({
            track_id: track.id,
            state: (before.get(track.id) ?? track).preference ?? null,
          }));
          undoToast.show({
            message: state
              ? `${what} set to ${preferenceName(state)}`
              : `Preference cleared for ${what}`,
            undo: () => write(toWrite(old)),
          });
          onSaved?.();
        },
      });
    },
    [write, undoToast],
  );
}
