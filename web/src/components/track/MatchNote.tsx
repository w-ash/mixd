import { TriangleAlert } from "lucide-react";
import type { ComponentProps } from "react";

import type { TrackDetailSchema } from "#/api/generated/model";
import type { ConfirmMatch } from "#/hooks/useConfirmMatch";
import { getConnectorLabel } from "#/lib/connector-brand";
import { doubtfulMatches } from "#/lib/match-check";
import { pluralize } from "#/lib/pluralize";

function LineAction(props: ComponentProps<"button">) {
  return (
    <button
      type="button"
      className="relative whitespace-nowrap rounded-sm underline underline-offset-4 outline-none transition-colors hover:text-primary focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:opacity-50 pointer-coarse:after:absolute pointer-coarse:after:-inset-x-2 pointer-coarse:after:-inset-y-3"
      {...props}
    />
  );
}

/**
 * Says under the header which match may be wrong, and leads to it. One match can
 * be confirmed here; of several, only the list tells which is which.
 */
export function MatchNote({
  track,
  onCheck,
  confirmation,
}: {
  track: TrackDetailSchema;
  onCheck: () => void;
  confirmation: ConfirmMatch;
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
      <div className="flex min-w-0 flex-wrap gap-x-5 gap-y-1 pointer-coarse:gap-y-4">
        <p className="wrap-anywhere">{reason}</p>
        <LineAction onClick={onCheck}>
          {others.length > 0 ? "Check the matches" : "Check the match"}
        </LineAction>
        {others.length === 0 && (
          <LineAction
            disabled={confirmation.isPending}
            onClick={() => confirmation.confirm(mapping.mapping_id)}
          >
            This is right
          </LineAction>
        )}
      </div>
    </div>
  );
}
