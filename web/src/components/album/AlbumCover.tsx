import { Disc3 } from "lucide-react";

import type { AlbumSummarySchema } from "#/api/generated/model/albumSummarySchema";
import { CoverArt } from "#/components/shared/CoverArt";
import { cn } from "#/lib/utils";

interface AlbumCoverProps {
  album: Pick<AlbumSummarySchema, "title" | "cover_url">;
  /** The size, as a class such as `size-10`. */
  className: string;
  /** The page's own picture: it has a name, and a finer record stands in for it. */
  hero?: boolean;
}

/** An album's cover, or a record in the same box. */
export function AlbumCover({ album, className, hero }: AlbumCoverProps) {
  return (
    <CoverArt
      src={album.cover_url}
      icon={Disc3}
      alt={hero ? `Cover of ${album.title}` : undefined}
      className={cn(
        "border border-border-muted",
        hero && "bg-surface-sunken [&>svg]:stroke-1",
        className,
      )}
    />
  );
}
