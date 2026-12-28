import {
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import { ResponsiveDialog } from "#/components/ui/responsive-dialog";

import { TagEditor } from "./TagEditor";

interface TagsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The track that gets the tags. */
  title: string;
  tags: string[];
  onAdd: (rawTag: string) => void;
  onRemove: (tag: string) => void;
}

/** The tags of one track, edited without leaving the page. */
export function TagsDialog({
  open,
  onOpenChange,
  title,
  tags,
  onAdd,
  onRemove,
}: TagsDialogProps) {
  return (
    <ResponsiveDialog
      open={open}
      onOpenChange={onOpenChange}
      className="sm:max-w-md"
    >
      <DialogHeader>
        <DialogTitle>Edit tags</DialogTitle>
        <DialogDescription className="line-clamp-2">{title}</DialogDescription>
      </DialogHeader>
      <TagEditor value={tags} onAdd={onAdd} onRemove={onRemove} inDialog />
    </ResponsiveDialog>
  );
}
