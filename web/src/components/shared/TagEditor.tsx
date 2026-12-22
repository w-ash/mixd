import { cn } from "#/lib/utils";

import { TagAutocomplete } from "./TagAutocomplete";
import { TagChip } from "./TagChip";

interface TagEditorProps {
  /** Current tags on the track (already-normalized). */
  value: string[];
  onAdd: (rawTag: string) => void;
  onRemove: (tag: string) => void;
  /**
   * Set in a dialog: the cursor starts in the input, and the input keeps its
   * place, with room for three rows of tags and a list of one height.
   */
  inDialog?: boolean;
}

export function TagEditor({
  value,
  onAdd,
  onRemove,
  inDialog = false,
}: TagEditorProps) {
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-2">
      {(value.length > 0 || inDialog) && (
        <div
          className={cn(
            "flex flex-wrap content-start gap-2",
            inDialog && "lg:min-h-[5.125rem]",
          )}
        >
          {value.map((tag) => (
            <TagChip key={tag} tag={tag} onRemove={() => onRemove(tag)} />
          ))}
        </div>
      )}
      <TagAutocomplete
        exclude={value}
        onAdd={onAdd}
        autoFocus={inDialog}
        className="max-w-md"
        listClassName={inDialog ? "h-56" : undefined}
      />
    </div>
  );
}
