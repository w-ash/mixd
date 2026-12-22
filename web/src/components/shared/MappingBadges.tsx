/**
 * What every connector-mapping row carries: which mapping is the primary one,
 * how it was matched, and a link to it. Shared by the track and artist detail
 * pages so a mapping reads identically wherever it is listed.
 */

import { ExternalLink } from "lucide-react";

import { Badge } from "#/components/ui/badge";
import { matchMethodDescription, matchMethodLabel } from "#/lib/match-methods";

/** Badge sizing for the dense metadata row under a mapping's title. */
export const SMALL_BADGE = "text-[10px] px-1.5 py-0";

export function PrimaryBadge() {
  return (
    <Badge variant="default" className={SMALL_BADGE}>
      Primary
    </Badge>
  );
}

/** How the mapping was matched, with the explanation on hover. */
export function MatchMethodBadge({ method }: { method: string }) {
  return (
    <Badge
      variant="outline"
      className={SMALL_BADGE}
      title={matchMethodDescription(method)}
    >
      {matchMethodLabel(method)}
    </Badge>
  );
}

/** Opens the mapped track or artist at its service. */
export function OpenMappingLink({ url }: { url: string }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex h-7 items-center px-2 text-xs text-text-faint transition-colors hover:text-text"
    >
      <ExternalLink className="mr-1 size-3" />
      Open
    </a>
  );
}
