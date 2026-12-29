import { Plus } from "lucide-react";
import { useState } from "react";

import type { TrackDetailSchema } from "#/api/generated/model";
import { TagChip } from "#/components/shared/TagChip";
import { TagsDialog } from "#/components/shared/TagsDialog";
import { Button } from "#/components/ui/button";
import { useTrackTags } from "#/hooks/useTrackTags";

const SHOWN = 8;

/** The tags of the page's track, and the way to add one. */
export function TrackTags({ track }: { track: TrackDetailSchema }) {
  const { addTag, removeTag } = useTrackTags();
  const [isEditing, setIsEditing] = useState(false);
  const tags = track.tags ?? [];
  const hidden = tags.length - SHOWN;

  return (
    <div className="flex flex-wrap items-center gap-2">
      {tags.slice(0, SHOWN).map((tag) => (
        <TagChip key={tag} tag={tag} onRemove={() => removeTag(track, tag)} />
      ))}
      {hidden > 0 && (
        <Button
          variant="ghost"
          size="xs"
          className="mobile-tap-area text-text-muted"
          onClick={() => setIsEditing(true)}
        >
          +{hidden} more
        </Button>
      )}
      <Button
        variant="outline"
        size="xs"
        className="mobile-tap-area rounded-full border-dashed text-text-muted"
        onClick={() => setIsEditing(true)}
      >
        <Plus />
        Add tag
      </Button>
      <TagsDialog
        open={isEditing}
        onOpenChange={setIsEditing}
        title={track.title}
        tags={tags}
        onAdd={(tag) => addTag(track, tag)}
        onRemove={(tag) => removeTag(track, tag)}
      />
    </div>
  );
}
