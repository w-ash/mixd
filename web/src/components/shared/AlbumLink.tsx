import { Link } from "react-router";

import type { LibraryTrackSchema } from "#/api/generated/model";
import { cn } from "#/lib/utils";

interface AlbumLinkProps {
  track: Pick<LibraryTrackSchema, "album" | "album_id">;
  className?: string;
}

/**
 * The name of a track's album, linked to the album's page. Plain text for a
 * track that is on no album of the library yet, and nothing without a name.
 */
export function AlbumLink({ track, className }: AlbumLinkProps) {
  if (!track.album) return null;
  if (!track.album_id) return <span className={className}>{track.album}</span>;
  return (
    <Link
      to={`/albums/${track.album_id}`}
      className={cn("transition-colors hover:text-primary", className)}
    >
      {track.album}
    </Link>
  );
}
