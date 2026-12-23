import type { LucideIcon } from "lucide-react";
import { useState } from "react";

import { cn } from "#/lib/utils";

interface CoverArtProps {
  /** Service-hosted cover image. */
  src: string | null | undefined;
  /** Stands in while there is no image, and when it does not load. */
  icon: LucideIcon;
  /** Leave it out beside the title, where the cover is decorative. */
  alt?: string;
  /** The size, as a class such as `size-10`. It holds before and without the image. */
  className: string;
}

/**
 * Square cover of a playlist or an album. All inline elements, so it is valid in
 * a button and in a label.
 */
export function CoverArt({
  src,
  icon: Icon,
  alt = "",
  className,
}: CoverArtProps) {
  const [failedSrc, setFailedSrc] = useState<string>();

  return (
    <span
      className={cn(
        "relative flex shrink-0 items-center justify-center overflow-hidden rounded-sm bg-surface-elevated text-text-faint",
        className,
      )}
    >
      {src && src !== failedSrc ? (
        <img
          src={src}
          alt={alt}
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          onError={() => setFailedSrc(src)}
          className="absolute inset-0 size-full object-cover"
        />
      ) : (
        <Icon className="size-2/5" aria-hidden="true" />
      )}
    </span>
  );
}
