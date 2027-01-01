import { HelpCircle } from "lucide-react";
import type { ReactNode } from "react";

import { isNotFound } from "#/api/client";
import { capitalize } from "#/lib/format";

import { EmptyState } from "./EmptyState";
import { QueryErrorState } from "./QueryErrorState";

interface DetailFallbackProps {
  /** What the page shows, in lower case: "track", "playlist". */
  noun: string;
  /** The query's error; null while it loads. */
  error: unknown;
  /** The page's own back link, so leaving works in every state. */
  back: ReactNode;
  skeleton: ReactNode;
}

/**
 * A detail page that has nothing to show yet: loading, not found, or failed.
 *
 * Render it while the resource is absent, and when `isNotFound(error)`. TanStack
 * Query keeps loaded data when a background refresh fails: right for a passing
 * failure, and wrong for a resource that has since been deleted.
 */
export function DetailFallback({
  noun,
  error,
  back,
  skeleton,
}: DetailFallbackProps) {
  const isGone = isNotFound(error);
  const heading = !error
    ? `Loading ${noun}`
    : isGone
      ? `${capitalize(noun)} not found`
      : `Failed to load ${noun}`;

  return (
    <div>
      <title>{`${heading} — Mixd`}</title>
      {back}
      {!error ? (
        skeleton
      ) : isGone ? (
        <EmptyState
          icon={<HelpCircle className="size-10" />}
          heading={heading}
          description={`This ${noun} doesn't exist or has been deleted.`}
          role="alert"
        />
      ) : (
        <QueryErrorState error={error} heading={heading} />
      )}
    </div>
  );
}
