import { ListMusic } from "lucide-react";
import type { ReactNode } from "react";

import type { ConnectorPlaylistBrowseSchema } from "#/api/generated/model";
import { cn } from "#/lib/utils";

import { CoverArt } from "./CoverArt";
import { ImportStatusPill } from "./ImportStatusPill";
import { PlaylistMeta } from "./PlaylistMeta";

interface ConnectorPlaylistSummaryProps {
  playlist: ConnectorPlaylistBrowseSchema;
  /** Chips beside the name, such as the tags that the playlist applies. */
  badges?: ReactNode;
  /** Set where the import plays no part. */
  hideImportStatus?: boolean;
}

/**
 * What every connector playlist row says: cover, name, owner, track count, and
 * import status. All inline elements, so it is valid in a button and in a label.
 *
 * On phones the name takes the full width and the status goes under it. "Not
 * imported" is the usual case, so there it is left to screen readers.
 *
 * A playlist that Mixd has not seen in the account has no facts to show and can't
 * be picked, so the row says that instead.
 */
export function ConnectorPlaylistSummary({
  playlist,
  badges,
  hideImportStatus = false,
}: ConnectorPlaylistSummaryProps) {
  const imported = playlist.import_status === "imported";
  return (
    <span className="relative flex items-center gap-3">
      <CoverArt src={playlist.image_url} icon={ListMusic} className="size-10" />
      <span className="flex min-w-0 flex-1 flex-col items-start gap-1 sm:flex-row sm:items-center sm:gap-3">
        <span className="w-full min-w-0 sm:flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span
              className={cn(
                "line-clamp-2 min-w-0 font-display text-sm font-medium sm:line-clamp-1",
                playlist.accessible ? "text-text" : "text-text-muted",
              )}
            >
              {playlist.name}
            </span>
            {badges}
          </span>
          {playlist.accessible ? (
            <PlaylistMeta
              owner={playlist.owner}
              trackCount={playlist.track_count}
            />
          ) : (
            <span className="block text-xs text-text-muted">
              Not in your account
            </span>
          )}
        </span>
        {!hideImportStatus && (imported || playlist.accessible) && (
          <span className={cn("flex shrink-0", !imported && "max-sm:sr-only")}>
            <ImportStatusPill status={playlist.import_status} />
          </span>
        )}
      </span>
    </span>
  );
}
