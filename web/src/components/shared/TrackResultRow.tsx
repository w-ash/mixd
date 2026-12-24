import type { ReactNode } from "react";

import type { LibraryTrackSchema } from "#/api/generated/model";
import { ConnectorIcons } from "#/components/shared/ConnectorIcon";
import { formatArtists } from "#/lib/format";

interface TrackResultRowProps {
  track: LibraryTrackSchema;
  /** Rendered before the text block (e.g. a multi-select checkbox). */
  leading?: ReactNode;
  /** Rendered after the text block, before the connector icons (e.g. a badge). */
  trailing?: ReactNode;
}

/**
 * The title + artists/album + connector-icon row shared by every track
 * picker. Kept as a Fragment so it composes directly inside a flex
 * `Command.Item`, with leading, trailing, and connectors as its flex children.
 */
export function TrackResultRow({
  track,
  leading,
  trailing,
}: TrackResultRowProps) {
  return (
    <>
      {leading}
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium text-text">{track.title}</div>
        <div className="truncate text-xs text-text-muted">
          {track.outside_library && "Not in your library · "}
          {formatArtists(track.artists)}
          {track.album && ` — ${track.album}`}
        </div>
      </div>
      {trailing}
      <ConnectorIcons names={track.connector_names} className="shrink-0" />
    </>
  );
}
