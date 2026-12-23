import { Plus, Tag } from "lucide-react";
import { useDeferredValue, useState } from "react";

import { useListTagsApiV1TagsGet } from "#/api/generated/tags/tags";
import { cn } from "#/lib/utils";

import { CommandSearchItem, CommandSearchShell } from "./CommandSearchShell";

interface TagAutocompleteProps {
  /** Tags already attached to the track — hidden from suggestions. */
  exclude?: string[];
  /** Called with a suggestion, or the typed text without the spaces around it. */
  onAdd: (rawTag: string) => void;
  placeholder?: string;
  autoFocus?: boolean;
  className?: string;
  /** Height of the suggestion list. */
  listClassName?: string;
}

const SUGGESTION_LIMIT = 20;

export function TagAutocomplete({
  exclude = [],
  onAdd,
  placeholder = "Add a tag…",
  autoFocus = false,
  className,
  listClassName = "max-h-56",
}: TagAutocompleteProps) {
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search);

  const { data } = useListTagsApiV1TagsGet({
    q: deferredSearch.trim() || undefined,
    limit: SUGGESTION_LIMIT,
  });

  const excludeSet = new Set(exclude);
  const suggestions =
    data?.status === 200 ? data.data.filter((t) => !excludeSet.has(t.tag)) : [];

  const trimmed = search.trim();
  const trimmedLower = trimmed.toLowerCase();
  // Server-side normalize_tag validates on submit, so we don't predict the
  // canonical form here — just hide the "Add" row when the typed value is
  // already an attached tag or already offered as a suggestion.
  const showAddNew =
    trimmed.length > 0 &&
    !excludeSet.has(trimmedLower) &&
    !suggestions.some((s) => s.tag === trimmedLower);

  const submit = (value: string) => {
    if (!value.trim()) return;
    onAdd(value);
    setSearch("");
  };

  return (
    <CommandSearchShell
      search={search}
      onSearchChange={setSearch}
      placeholder={placeholder}
      icon={Tag}
      autoFocus={autoFocus}
      className={cn("rounded-md", className)}
      inputClassName="h-9 font-mono"
      listClassName={listClassName}
      emptyMessage="Type to add or search your tags."
    >
      {showAddNew && (
        <CommandSearchItem
          value={`__add_new_${trimmed}`}
          onSelect={() => submit(trimmed)}
          className="gap-2"
        >
          <Plus className="size-3.5 text-text-muted" />
          <span className="text-text-muted">Add</span>
          <span className="font-mono text-text">{trimmed}</span>
        </CommandSearchItem>
      )}

      {suggestions.map((s) => (
        <CommandSearchItem
          key={s.tag}
          value={s.tag}
          onSelect={() => submit(s.tag)}
          className="justify-between"
        >
          <span className="truncate font-mono text-text">{s.tag}</span>
          <span className="shrink-0 font-mono text-xs text-text-muted">
            {s.track_count}
          </span>
        </CommandSearchItem>
      ))}
    </CommandSearchShell>
  );
}
