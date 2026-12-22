import type { LibraryTrackSchema } from "#/api/generated/model";
import { useGetTrackDetailApiV1TracksTrackIdGet } from "#/api/generated/tracks/tracks";
import { TagEditor } from "#/components/shared/TagEditor";
import {
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";
import { useTrackTags } from "#/hooks/useTrackTags";

interface EditTagsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  track: LibraryTrackSchema;
}

/** The tags of one track, edited without leaving the list. */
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
    <ResponsiveDialog
      open={open}
      onOpenChange={onOpenChange}
      className="sm:max-w-md"
    >
      <DialogHeader>
        <DialogTitle>Edit tags</DialogTitle>
        <DialogDescription className="line-clamp-2">
          {track.title}
        </DialogDescription>
      </DialogHeader>
      <TagEditor
        value={tags}
        onAdd={(tag) => addTag(track, tag)}
        onRemove={(tag) => removeTag(track, tag)}
        inDialog
      />
    </ResponsiveDialog>
  );
}
