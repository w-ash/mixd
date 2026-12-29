import { useState } from "react";
import { Link } from "react-router";

import type { PlaylistBriefSchema } from "#/api/generated/model";
import { DetailSection } from "#/components/shared/detail";
import { Button } from "#/components/ui/button";

const SHOWN = 8;

const focus = (link: HTMLAnchorElement | null) => link?.focus();

/** The playlists that hold the page's track. */
export function TrackPlaylists({
  playlists,
}: {
  playlists: readonly PlaylistBriefSchema[];
}) {
  const [isWhole, setIsWhole] = useState(false);
  const { length } = playlists;
  const hidden = isWhole ? 0 : length - SHOWN;

  return (
    <DetailSection title={length > 0 ? `Playlists · ${length}` : "Playlists"}>
      {length === 0 ? (
        <p className="text-sm text-text-muted">Not in a playlist yet.</p>
      ) : (
        <ul>
          {playlists.slice(0, isWhole ? length : SHOWN).map((playlist, i) => (
            <li key={playlist.id}>
              <Link
                // The button that showed it is gone, and the focus with it.
                ref={i === SHOWN ? focus : undefined}
                to={`/playlists/${playlist.id}`}
                className="wrap-anywhere block py-1 text-text transition-colors hover:text-primary pointer-coarse:py-2.5"
              >
                {playlist.name}
              </Link>
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && (
        <Button
          variant="ghost"
          size="sm"
          className="-ml-3 mt-2 text-text-muted pointer-coarse:min-h-11"
          onClick={() => setIsWhole(true)}
        >
          Show {hidden} more
        </Button>
      )}
    </DetailSection>
  );
}
