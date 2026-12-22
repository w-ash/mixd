import type { ReactNode } from "react";

import { cn } from "#/lib/utils";

interface PendingResultsProps {
  /** True while the rows on screen answer the previous request. */
  pending: boolean;
  children: ReactNode;
}

/** Dims a list, in place, until the results of a new search, sort, or page arrive. */
export function PendingResults({ pending, children }: PendingResultsProps) {
  return (
    <div
      aria-busy={pending}
      className={cn(
        "transition-all duration-200",
        pending && "opacity-70 blur-[0.5px]",
      )}
    >
      {children}
    </div>
  );
}
