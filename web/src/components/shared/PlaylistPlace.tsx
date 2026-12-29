import { ExternalLink } from "lucide-react";

import { getConnectorLabel } from "#/lib/connector-brand";
import { cn } from "#/lib/utils";

interface PlaylistPlaceProps {
  service: string;
  /** Opens the playlist at the service. */
  url: string | null | undefined;
  /** Where the user finds a playlist without a link, in the service's words. */
  hint: string | null | undefined;
  className?: string;
}

/** Leads to a playlist at its service: a link, or words where there is none. */
export function PlaylistPlace({
  service,
  url,
  hint,
  className,
}: PlaylistPlaceProps) {
  if (url) {
    return (
      <a
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        className={cn(
          "mobile-tap-area inline-flex items-center gap-1.5 rounded-sm font-display text-sm text-primary underline-offset-4 outline-none hover:underline focus-visible:ring-[3px] focus-visible:ring-ring/50",
          className,
        )}
      >
        Open in {getConnectorLabel(service)}
        <ExternalLink className="size-3.5" aria-hidden="true" />
      </a>
    );
  }
  if (!hint) return null;
  return (
    <span className={cn("text-sm text-text-muted", className)}>{hint}</span>
  );
}
