import type { ReactNode } from "react";

import { cn } from "#/lib/utils";

/**
 * Shared shell for chat result cards: an accent bar on the left, and a title row
 * above the content, with room for a count or a link in `aside`.
 *
 * `variant` sets the color of the bar. `isSettled` turns it neutral, for a card
 * that asks nothing more of the user.
 *
 * CodeExecutionCard does not use it: a sandbox transcript is a trace, not a
 * result, so it has a plain border.
 */
export function ChatCard({
  variant = "primary",
  isSettled = false,
  title,
  aside,
  children,
}: {
  variant?: "primary" | "destructive";
  isSettled?: boolean;
  title: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "w-full rounded-lg border-l-2 bg-surface px-4 py-3",
        variant === "destructive" ? "border-destructive" : "border-primary",
        isSettled && "border-border",
      )}
    >
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <p className="min-w-0 break-words font-display text-sm font-medium text-text">
          {title}
        </p>
        {aside}
      </div>
      {children}
    </div>
  );
}
