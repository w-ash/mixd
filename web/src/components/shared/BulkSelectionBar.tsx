import { X } from "lucide-react";
import { Children, type ReactNode } from "react";

import { Button } from "#/components/ui/button";
import { pluralize } from "#/lib/pluralize";
import { cn } from "#/lib/utils";

interface BulkSelectionBarProps {
  /** Number of selected rows. The bar renders nothing at 0. */
  count: number;
  onClear: () => void;
  /** Names the selected rows ("3 tracks selected"). Omit for a bare "3 selected". */
  noun?: string;
  /** Bulk actions for the current selection, rendered between count and Clear. */
  children?: ReactNode;
  className?: string;
}

/**
 * Toolbar for a multi-select list while a selection exists: the selected count,
 * the caller's bulk actions, and a Clear escape hatch.
 *
 * It docks to the bottom of the screen, in reach from every row. Render it after
 * the list, as the last child of the page, so that it moves no row.
 */
export function BulkSelectionBar({
  count,
  onClear,
  noun,
  children,
  className,
}: BulkSelectionBarProps) {
  if (count === 0) return null;

  return (
    <section
      aria-label="Bulk selection"
      className={cn(
        "sticky bottom-4 z-20 mt-4 flex w-fit flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-primary/40 bg-surface-elevated px-3 py-2 text-sm shadow-lg max-sm:w-auto",
        // Clears the phone and tablet navigation.
        "max-lg:bottom-[calc(4.5rem+env(safe-area-inset-bottom))]",
        className,
      )}
    >
      <span className="font-display text-text">
        {noun ? pluralize(count, noun) : count} selected
      </span>
      <div
        className={cn(
          "flex gap-2 pointer-coarse:*:h-11",
          // On phones, several actions take a row of their own, under Clear.
          Children.count(children) > 1 &&
            "max-sm:order-last max-sm:w-full max-sm:*:flex-1 max-sm:*:px-2 max-sm:*:text-xs",
        )}
      >
        {children}
      </div>
      <Button
        size="sm"
        variant="ghost"
        onClick={onClear}
        aria-label="Clear selection"
        className="max-sm:ml-auto pointer-coarse:h-11"
      >
        <X className="mr-1 size-3.5" />
        Clear
      </Button>
    </section>
  );
}
