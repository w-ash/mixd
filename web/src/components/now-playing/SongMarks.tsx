import { CircleDashed, Tag } from "lucide-react";
import { useState } from "react";

import { PreferenceMenu } from "#/components/shared/PreferenceMenu";
import {
  PreferenceBadge,
  preferenceName,
} from "#/components/shared/PreferenceToggle";
import { TagsDialog } from "#/components/shared/TagsDialog";
import { Button } from "#/components/ui/button";
import { IconButton } from "#/components/ui/icon-button";
import { type PlayingSong, useSongMarks } from "#/hooks/useSongMarks";
import { pluralize } from "#/lib/pluralize";

interface SongMarksProps {
  song: PlayingSong;
  /** The user opened or closed the menu or the tag field. */
  onMarking: (isMarking: boolean) => void;
}

/** The preference and the tags of the song that plays, to see and to change. */
export function SongMarks({ song, onMarking }: SongMarksProps) {
  const { preference, tags, setPreference, addTag, removeTag } =
    useSongMarks(song);
  const [isTagging, setIsTagging] = useState(false);
  const showTags = (isOpen: boolean) => {
    setIsTagging(isOpen);
    onMarking(isOpen);
  };
  const { title } = song;

  return (
    <>
      <PreferenceMenu
        value={preference}
        onChange={setPreference}
        onOpenChange={onMarking}
      >
        <IconButton
          label={`Preference for ${title}: ${preference ? preferenceName(preference) : "not set"}`}
          tooltipSide="top"
        >
          {preference ? (
            <PreferenceBadge state={preference} decorative />
          ) : (
            <CircleDashed />
          )}
        </IconButton>
      </PreferenceMenu>
      <Button
        variant="ghost"
        size="sm"
        aria-label={
          tags.length > 0
            ? `${pluralize(tags.length, "tag")} for ${title}: ${tags.join(", ")}`
            : `Add tags to ${title}`
        }
        title={tags.join(", ") || undefined}
        onClick={() => showTags(true)}
        className="mobile-tap-area min-w-8 shrink px-2 text-xs"
      >
        <Tag />
        {tags.length > 0 && (
          <>
            <span className="font-mono @min-[60rem]:hidden">{tags.length}</span>
            <span className="truncate py-1 font-mono [text-box:normal] @max-[60rem]:hidden">
              {tags.join(", ")}
            </span>
          </>
        )}
      </Button>
      <TagsDialog
        open={isTagging}
        onOpenChange={showTags}
        title={title}
        tags={tags}
        onAdd={addTag}
        onRemove={removeTag}
      />
    </>
  );
}
