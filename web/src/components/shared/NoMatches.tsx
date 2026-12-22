import type { ReactNode } from "react";

import { Button } from "#/components/ui/button";

import { EmptyState } from "./EmptyState";

interface NoMatchesProps {
  icon: ReactNode;
  /** Plural entity name, for example "playlists". */
  noun: string;
  onClear: () => void;
}

/** Empty state of a list whose search matches nothing. */
export function NoMatches({ icon, noun, onClear }: NoMatchesProps) {
  return (
    <EmptyState
      icon={icon}
      heading={`No matching ${noun}`}
      description="Try a different name or clear the search."
      action={
        <Button size="sm" variant="outline" onClick={onClear}>
          Clear search
        </Button>
      }
    />
  );
}
