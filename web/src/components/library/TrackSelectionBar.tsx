import { useState } from "react";

import type { LibraryTrackSchema } from "#/api/generated/model";
import type { TrackDialogActions } from "#/components/library/useTrackDialogs";
import { BulkSelectionBar } from "#/components/shared/BulkSelectionBar";
import { BulkTagDialog } from "#/components/shared/BulkTagDialog";
import { PreferenceMenu } from "#/components/shared/PreferenceMenu";
import type { PreferenceState } from "#/components/shared/PreferenceToggle";
import { Button } from "#/components/ui/button";
import type { SelectionSet } from "#/hooks/useSelectionSet";
import { useTrackPreference } from "#/hooks/useTrackPreference";

/** The preference that all of the tracks have, or `undefined` if they differ. */
function sharedPreference(
  tracks: readonly LibraryTrackSchema[],
): PreferenceState | null | undefined {
  const [first, ...rest] = new Set(tracks.map((t) => t.preference ?? null));
  return rest.length === 0 ? first : undefined;
}

interface TrackSelectionBarProps {
  /** The tracks on the page, selected or not. */
  tracks: readonly LibraryTrackSchema[];
  selection: SelectionSet;
  /** From `useTrackDialogs`. */
  actions: TrackDialogActions;
}

/**
 * What a user can do to the tracks selected in a `TrackTable`. Render it last,
 * because it docks to the bottom of the page.
 */
export function TrackSelectionBar({
  tracks,
  selection,
  actions,
}: TrackSelectionBarProps) {
  const [tagOpen, setTagOpen] = useState(false);
  const setPreference = useTrackPreference();
  const selectedTracks = tracks.filter((t) => selection.isSelected(t.id));

  return (
    <>
      <BulkTagDialog
        open={tagOpen}
        onOpenChange={setTagOpen}
        trackIds={Array.from(selection.selected)}
        onTagged={selection.clear}
      />
      <BulkSelectionBar count={selection.size} onClear={selection.clear}>
        <Button variant="outline" size="sm" onClick={() => setTagOpen(true)}>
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
    </>
  );
}
