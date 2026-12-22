import { useState } from "react";

import { Button } from "#/components/ui/button";
import { SegmentedControl } from "#/components/ui/segmented-control";

import { TagAutocomplete } from "./TagAutocomplete";
import { TagChip } from "./TagChip";

type TagMode = "and" | "or";

const MODES = [
  { value: "and", label: "All" },
  { value: "or", label: "Any" },
] as const;

interface TagFilterProps {
  tags: string[];
  mode: TagMode;
  onTagsChange: (tags: string[]) => void;
  onModeChange: (mode: TagMode) => void;
}

export function TagFilter({
  tags,
  mode,
  onTagsChange,
  onModeChange,
}: TagFilterProps) {
  const [isAdding, setIsAdding] = useState(false);

  const handleAdd = (rawTag: string) => {
    // Server's normalize_tag is authoritative (the /tracks route normalizes
    // ?tag= before filtering). Forward as-typed so partial client-side rules
    // can't drift from the server.
    const value = rawTag.trim();
    if (!value || tags.includes(value)) {
      setIsAdding(false);
      return;
    }
    onTagsChange([...tags, value]);
    setIsAdding(false);
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      {tags.map((tag) => (
        <TagChip
          key={tag}
          tag={tag}
          onRemove={() => onTagsChange(tags.filter((t) => t !== tag))}
        />
      ))}

      {isAdding ? (
        <TagAutocomplete
          exclude={tags}
          onAdd={handleAdd}
          autoFocus
          placeholder="Filter by tag…"
          className="w-56"
        />
      ) : (
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => setIsAdding(true)}
          aria-label="Add tag filter"
        >
          {tags.length === 0 ? "Filter by tag…" : "+ tag"}
        </Button>
      )}

      {tags.length >= 2 && (
        <SegmentedControl
          label="Tag filter mode"
          options={MODES}
          value={mode}
          onValueChange={onModeChange}
          size="sm"
        />
      )}
    </div>
  );
}
