import type { ReactNode } from "react";

import { cn } from "#/lib/utils";

interface PageHeaderProps {
  /** A picture of the page's subject, with the title beside it. */
  art?: ReactNode;
  /** A node, so a page can make its title editable. */
  title: ReactNode;
  /** Subtitle under the title. A node, so a page can link inside it. */
  description?: ReactNode;
  /** The page's controls. Pass several in a fragment; the header lays them out. */
  action?: ReactNode;
  /** Rows under the title, beside the art. On phones they take the full width. */
  children?: ReactNode;
}

/**
 * The header's own layout: the art, then what stands beside it, over a rule. The
 * rows come before the action, as a phone shows them, so Tab follows the eye.
 */
export function PageHeaderFrame({
  art,
  rows,
  action,
  children,
}: {
  art?: ReactNode;
  rows?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  const className = "mb-8 gap-4 border-b border-border-muted pb-6";
  if (!art) {
    return (
      <div
        className={cn(
          className,
          "flex flex-wrap items-start justify-between sm:flex-nowrap",
        )}
      >
        {children}
        {action}
      </div>
    );
  }
  // Without rows, the title stands at the foot of the art.
  return (
    <div
      className={cn(
        className,
        "grid grid-cols-[auto_minmax(0,1fr)] sm:grid-cols-[auto_minmax(0,1fr)_auto] sm:gap-x-6",
        rows ? "sm:grid-rows-[auto_1fr]" : "sm:items-end",
      )}
    >
      <div className={cn(rows && "sm:row-span-2")}>{art}</div>
      {children}
      {rows && (
        <div className="col-span-full space-y-3 sm:col-span-1 sm:col-start-2 sm:row-start-2">
          {rows}
        </div>
      )}
      {action && (
        <div className="max-sm:col-span-full sm:col-start-3 sm:row-start-1">
          {action}
        </div>
      )}
    </div>
  );
}

/**
 * Page title with its actions beside it. On phones, labelled actions sit under
 * the title and share the full row; an icon alone stays beside it.
 */
export function PageHeader({
  art,
  title,
  description,
  action,
  children,
}: PageHeaderProps) {
  return (
    <PageHeaderFrame
      art={art}
      rows={children}
      action={
        action && (
          <div className="action-row shrink-0 max-sm:has-[[data-size]:not([data-size^=icon])]:w-full">
            {action}
          </div>
        )
      }
    >
      <div className="min-w-0 flex-1">
        <h1
          className={cn(
            "wrap-anywhere text-pretty font-display text-3xl font-semibold tracking-tight",
            art && "max-sm:text-2xl",
          )}
        >
          {title}
        </h1>
        {description && (
          <p className="wrap-anywhere mt-1 text-text-muted">{description}</p>
        )}
      </div>
    </PageHeaderFrame>
  );
}
