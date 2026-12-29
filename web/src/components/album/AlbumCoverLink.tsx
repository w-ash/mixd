import type { ComponentProps } from "react";
import { Link, type LinkProps } from "react-router";

import { AlbumCover } from "./AlbumCover";

interface AlbumCoverLinkProps {
  album: ComponentProps<typeof AlbumCover>["album"] & { id: string };
  /** The size, as a class such as `size-10`. */
  className: string;
  /** The link state that the title's link carries. */
  state?: LinkProps["state"];
  /** The page's own picture, as on `AlbumCover`. */
  hero?: boolean;
}

/**
 * A cover that opens its album, beside the title that does the same. Only the
 * pointer uses it: the title is the link for the keyboard and screen readers.
 */
export function AlbumCoverLink({
  album,
  className,
  state,
  hero,
}: AlbumCoverLinkProps) {
  return (
    <Link
      to={`/albums/${album.id}`}
      viewTransition
      state={state}
      tabIndex={-1}
      aria-hidden="true"
      className="block shrink-0"
    >
      <AlbumCover album={album} className={className} hero={hero} />
    </Link>
  );
}
