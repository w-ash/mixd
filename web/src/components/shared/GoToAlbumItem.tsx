import { Link } from "react-router";

import { DropdownMenuItem } from "#/components/ui/dropdown-menu";

/** Row-menu item for a track's album, whose column can be hidden. */
export function GoToAlbumItem({
  albumId,
}: {
  albumId: string | null | undefined;
}) {
  if (!albumId) return null;
  return (
    <DropdownMenuItem asChild>
      <Link to={`/albums/${albumId}`} viewTransition>
        Go to album
      </Link>
    </DropdownMenuItem>
  );
}
