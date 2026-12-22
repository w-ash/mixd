import type { ReactNode } from "react";

import type { ConnectorPlaylistBrowseSchema } from "#/api/generated/model";
import { cn } from "#/lib/utils";

import { ImportStatusPill } from "./ImportStatusPill";
import { PlaylistArtwork } from "./PlaylistArtwork";
import { PlaylistMeta } from "./PlaylistMeta";

interface ConnectorPlaylistSummaryProps {
  playlist: ConnectorPlaylistBrowseSchema;
  /** Chips beside the name, such as the tags that the playlist applies. */
  badges?: ReactNode;
}

/**
 * What every connector playlist row says: cover, name, owner, track count, and
 * import status. All inline elements, so it is valid in a button and in a label.
 *
 * On phones the name takes the full width and the status goes under it. "Not
 * imported" is the usual case, so there it is left to screen readers.
 */
export function ConnectorPlaylistSummary({
  playlist,
  badges,
}: ConnectorPlaylistSummaryProps) {
  const imported = playlist.import_status === "imported";
  return (
    <span className="relative flex items-center gap-3">
      <PlaylistArtwork src={playlist.image_url} />
      <span className="flex min-w-0 flex-1 flex-col items-start gap-1 sm:flex-row sm:items-center sm:gap-3">
        <span className="w-full min-w-0 sm:flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="line-clamp-2 min-w-0 font-display text-sm font-medium text-text sm:line-clamp-1">
              {playlist.name}
            </span>
            {badges}
          </span>
          <PlaylistMeta
            owner={playlist.owner}
            trackCount={playlist.track_count}
          />
        </span>
        <span className={cn("flex shrink-0", !imported && "max-sm:sr-only")}>
          <ImportStatusPill status={playlist.import_status} />
        </span>
      </span>
    </span>
  );
}
