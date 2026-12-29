import type { Ref } from "react";

import type { TrackDetailSchema } from "#/api/generated/model";
import { DetailDisclosure } from "#/components/shared/detail";
import { MergeTrackDialog } from "#/components/shared/MergeTrackDialog";
import type { ConfirmMatch } from "#/hooks/useConfirmMatch";
import { doubtfulMatches } from "#/lib/match-check";
import { pluralize } from "#/lib/pluralize";

import { MappingList } from "./MappingList";

interface MatchingDetailsProps {
  track: TrackDetailSchema;
  confirmation: ConfirmMatch;
  isOpen: boolean;
  onOpenChange: (isOpen: boolean) => void;
  ref?: Ref<HTMLDetailsElement>;
}

/** How services were matched to the song, and every way to repair that. */
export function MatchingDetails({
  track,
  confirmation,
  ...disclosure
}: MatchingDetailsProps) {
  const { connector_mappings: mappings, isrc } = track;
  const toCheck = doubtfulMatches(track).length;

  return (
    <DetailDisclosure
      title="Matching details"
      summary={
        mappings.length === 0 ? (
          "No service has this song"
        ) : (
          <>
            {pluralize(mappings.length, "service record")}
            {toCheck > 0 && (
              <span className="font-medium text-text">
                {" "}
                · {toCheck} to check
              </span>
            )}
          </>
        )
      }
      {...disclosure}
    >
      <p className="mb-4 max-w-prose text-sm text-text-muted">
        {mappings.length === 0
          ? "Not matched to any service. This song exists only in your mixd library."
          : "mixd counts these records as one song. If one is another song, move it or unlink it."}
      </p>
      <MappingList track={track} confirmation={confirmation} />
      <div className="mt-4 flex flex-wrap items-center justify-between gap-x-6 gap-y-3 text-sm text-text-muted">
        {isrc && (
          <span>
            ISRC <code className="font-mono text-xs text-text">{isrc}</code>
          </span>
        )}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          Is this song in your library twice?
          <MergeTrackDialog winner={track} />
        </div>
      </div>
    </DetailDisclosure>
  );
}
