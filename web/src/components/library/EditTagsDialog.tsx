import type { LibraryTrackSchema } from "#/api/generated/model";
import { useGetTrackDetailApiV1TracksTrackIdGet } from "#/api/generated/tracks/tracks";
import { TagsDialog } from "#/components/shared/TagsDialog";
import { useTrackTags } from "#/hooks/useTrackTags";

interface EditTagsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  track: LibraryTrackSchema;
}

/** The tags of one library track. */
export function EditTagsDialog({
  open,
  onOpenChange,
  track,
}: EditTagsDialogProps) {
  // A new tag can take the track out of a filtered list, so the list's copy may
  // go away while the dialog is open.
  const { data } = useGetTrackDetailApiV1TracksTrackIdGet(track.id, {
    query: { enabled: open },
  });
  const tags = (data?.status === 200 ? data.data : track).tags ?? [];
  const { addTag, removeTag } = useTrackTags();

  return (
    <TagsDialog
      open={open}
      onOpenChange={onOpenChange}
      title={track.title}
      tags={tags}
      onAdd={(tag) => addTag(track, tag)}
      onRemove={(tag) => removeTag(track, tag)}
    />
  );
}
