import { TriangleAlert } from "lucide-react";

import type { TrackDetailSchema } from "#/api/generated/model";
import { getConnectorLabel } from "#/lib/connector-brand";
import { doubtfulMatches } from "#/lib/match-check";
import { pluralize } from "#/lib/pluralize";

/** Says under the header which match may be wrong, and leads to it. */
export function MatchNote({
  track,
  onCheck,
}: {
  track: TrackDetailSchema;
  onCheck: () => void;
}) {
  const [first, ...others] = doubtfulMatches(track);
  if (!first) return null;

  const { mapping, doubt } = first;
  const service = getConnectorLabel(mapping.connector_name);
  let reason = `mixd is only ${mapping.confidence}% sure that this is the song on ${service}.`;
  if (doubt === "title") {
    reason = `${service} has this as “${mapping.connector_track_title}”.`;
  }
  if (others.length > 0) {
    reason = `${pluralize(others.length + 1, "service record")} may be another song.`;
  }

  return (
    <div className="mb-6 flex items-start gap-2 rounded-lg bg-surface-elevated px-4 py-3 text-sm text-text">
      <TriangleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <p className="wrap-anywhere min-w-0">
        {reason}{" "}
        <button
          type="button"
          onClick={onCheck}
          className="relative rounded-sm underline underline-offset-4 outline-none transition-colors hover:text-primary focus-visible:ring-[3px] focus-visible:ring-ring/50 pointer-coarse:after:absolute pointer-coarse:after:-inset-x-2 pointer-coarse:after:-inset-y-3"
        >
          {others.length > 0 ? "Check the matches" : "Check the match"}
        </button>
      </p>
    </div>
  );
}
