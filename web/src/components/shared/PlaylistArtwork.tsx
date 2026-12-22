import { ListMusic } from "lucide-react";

interface PlaylistArtworkProps {
  /** Connector-hosted cover image; a playlist icon stands in when absent. */
  src: string | null | undefined;
}

/**
 * Square cover thumbnail for a connector playlist row.
 *
 * The image is decorative — the row's name carries the accessible label — so
 * it renders with an empty alt and the placeholder is hidden from the tree.
 */
export function PlaylistArtwork({ src }: PlaylistArtworkProps) {
  return src ? (
    <img
      src={src}
      alt=""
      loading="lazy"
      className="size-10 shrink-0 rounded-sm object-cover"
    />
  ) : (
    <span
      className="flex size-10 shrink-0 items-center justify-center rounded-sm bg-surface-elevated text-text-faint"
      aria-hidden="true"
    >
      <ListMusic className="size-4" />
    </span>
  );
}
