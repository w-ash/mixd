import type { ReactNode } from "react";

interface PageHeaderProps {
  /** A node, so a page can make its title editable. */
  title: ReactNode;
  /** Subtitle under the title. A node, so a page can link inside it. */
  description?: ReactNode;
  /** The page's controls. Pass several in a fragment; the header lays them out. */
  action?: ReactNode;
}

/**
 * Page title with its actions beside it. On phones, labelled actions sit under
 * the title and share the full row; an icon alone stays beside it.
 */
export function PageHeader({ title, description, action }: PageHeaderProps) {
  return (
    <div className="mb-8 flex flex-wrap items-start justify-between gap-4 border-b border-border-muted pb-6 sm:flex-nowrap">
      <div className="min-w-0 flex-1">
        <h1 className="wrap-anywhere text-pretty font-display text-3xl font-semibold tracking-tight">
          {title}
        </h1>
        {description && <p className="mt-1 text-text-muted">{description}</p>}
      </div>
      {action && (
        <div className="action-row shrink-0 max-sm:has-[[data-size]:not([data-size^=icon])]:w-full">
          {action}
        </div>
      )}
    </div>
  );
}
