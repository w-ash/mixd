import { ArrowUp } from "lucide-react";

import { TableHead } from "#/components/ui/table";
import type { SortDirection, SortState } from "#/hooks/sort-param";
import { cn } from "#/lib/utils";

/** Sort state a caller owns, handed to a table so its headers can drive it. */
export interface TableSort<F extends string> {
  field: F;
  dir: SortDirection;
  /** Display name per field, for the header's `aria-label`. */
  labels: Record<F, string>;
  onSort: (field: F, dir: SortDirection) => void;
  /** False for a field and direction that the API does not serve together. */
  accepts?: (sort: SortState<F>) => boolean;
}

interface SortableHeadProps<F extends string>
  extends Pick<
    React.ComponentProps<typeof TableHead>,
    "className" | "fit" | "children"
  > {
  field: F;
  /** Omitted where the caller owns no sort state; the header goes plain. */
  sort: TableSort<F> | undefined;
}

/**
 * Column header that toggles direction, or sets a new sort when it is not the
 * active one. A column that sorts in one direction only stays in it. The arrow
 * marks the active column and points the direction the rows are ordered in, never
 * the direction a click would produce.
 */
export function SortableHead<F extends string>({
  field,
  sort,
  children,
  ...head
}: SortableHeadProps<F>) {
  if (!sort) {
    return <TableHead {...head}>{children}</TableHead>;
  }

  const isActive = field === sort.field;
  const flipped: SortDirection =
    isActive && sort.dir === "asc" ? "desc" : "asc";
  const other: SortDirection = flipped === "asc" ? "desc" : "asc";
  const nextDir =
    sort.accepts?.({ field, dir: flipped }) === false ? other : flipped;

  return (
    <TableHead
      {...head}
      aria-sort={
        isActive ? (sort.dir === "asc" ? "ascending" : "descending") : "none"
      }
    >
      <button
        type="button"
        className="inline-flex items-center gap-1 hover:text-text transition-colors"
        onClick={() => sort.onSort(field, nextDir)}
        aria-label={`Sort by ${sort.labels[field]} ${nextDir === "asc" ? "ascending" : "descending"}`}
      >
        {children}
        {isActive && (
          <ArrowUp
            className={cn(
              "size-3 transition-transform duration-150",
              sort.dir === "desc" && "rotate-180",
            )}
            aria-hidden="true"
          />
        )}
      </button>
    </TableHead>
  );
}
