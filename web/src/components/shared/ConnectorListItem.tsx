import type { ReactNode } from "react";

import { ConnectorIcon } from "#/components/shared/ConnectorIcon";
import { cn } from "#/lib/utils";

interface ConnectorListItemProps {
  connectorName: string;
  children: ReactNode;
  actions?: ReactNode;
  /** Mark a secondary item (e.g. a non-primary mapping) with a dashed edge. */
  muted?: boolean;
  /** In a list of several services, start the content after the longest name. */
  aligned?: boolean;
}

/**
 * Shared layout for connector-linked items (track mappings, playlist links).
 *
 * Structure: [ConnectorIcon] [children content] [actions]
 * The actions sit beside the content when the item, not the window, is wide enough.
 */
export function ConnectorListItem({
  connectorName,
  children,
  actions,
  muted = false,
  aligned = false,
}: ConnectorListItemProps) {
  return (
    <div
      className={cn(
        "@container rounded-md border-l-2 bg-surface-inset px-4 py-3 transition-colors hover:border-primary/40",
        muted ? "border-dashed border-border" : "border-border",
      )}
    >
      <div className="flex flex-col gap-2 @lg:flex-row @lg:items-center @lg:gap-3">
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <span className={cn("flex shrink-0", aligned && "@lg:min-w-28")}>
            <ConnectorIcon name={connectorName} />
          </span>
          <div className="min-w-0 flex-1">{children}</div>
        </div>
        {actions && (
          // Narrow: actions take their own line, indented past the icon.
          <div className="flex flex-wrap items-center gap-1 pl-9 @lg:pl-0">
            {actions}
          </div>
        )}
      </div>
    </div>
  );
}
