import { ExternalLink, TriangleAlert } from "lucide-react";
import { type ComponentProps, useState } from "react";

import type {
  ConnectorMappingSchema,
  TrackDetailSchema,
} from "#/api/generated/model";
import { useSetPrimaryMappingApiV1TracksTrackIdMappingsMappingIdPrimaryPatch } from "#/api/generated/tracks/tracks";
import { ConnectorListItem } from "#/components/shared/ConnectorListItem";
import { RelinkMappingDialog } from "#/components/shared/RelinkMappingDialog";
import { UnlinkMappingDialog } from "#/components/shared/UnlinkMappingDialog";
import { Button } from "#/components/ui/button";
import type { ConfirmMatch } from "#/hooks/useConfirmMatch";
import { type MatchDoubt, matchDoubt } from "#/lib/match-check";
import { matchMethodDescription } from "#/lib/match-methods";
import { toasts } from "#/lib/toasts";

const DOUBT_LABELS: Record<MatchDoubt, string> = {
  title: "Different title",
  confidence: "Unsure match",
};

function RowAction(props: ComponentProps<typeof Button>) {
  return (
    <Button
      variant="ghost"
      size="sm"
      className="px-2 text-xs text-text-muted hover:text-text pointer-coarse:min-h-11"
      {...props}
    />
  );
}

/** The service's own title, which opens the song there. */
function RecordTitle({ mapping }: { mapping: ConnectorMappingSchema }) {
  const title = mapping.connector_track_title || mapping.connector_track_id;
  if (!mapping.external_url) return title;
  return (
    <a
      href={mapping.external_url}
      target="_blank"
      rel="noopener noreferrer"
      className="transition-colors hover:text-primary"
    >
      {title}
      <ExternalLink
        aria-hidden="true"
        className="ml-1 inline size-3 text-text-faint"
      />
    </a>
  );
}

/** A track's records at the services, the doubtful ones first, each with its repairs. */
export function MappingList({
  track,
  confirmation,
}: {
  track: Pick<TrackDetailSchema, "id" | "title" | "connector_mappings">;
  confirmation: ConfirmMatch;
}) {
  const [moving, setMoving] = useState<ConnectorMappingSchema | null>(null);
  const [unlinking, setUnlinking] = useState<ConnectorMappingSchema | null>(
    null,
  );

  const setPrimaryMutation =
    useSetPrimaryMappingApiV1TracksTrackIdMappingsMappingIdPrimaryPatch({
      mutation: {
        onSuccess: () => toasts.success("Primary record updated"),
        meta: { errorLabel: "Failed to set the primary record" },
      },
    });

  const rows = track.connector_mappings
    .map((mapping) => ({
      mapping,
      doubt: matchDoubt(mapping, track.title),
      // Which record is primary matters only among several of one service.
      hasSiblings: track.connector_mappings.some(
        (other) =>
          other !== mapping && other.connector_name === mapping.connector_name,
      ),
    }))
    .sort((a, b) => Number(b.doubt !== null) - Number(a.doubt !== null));

  return (
    <>
      <ul className="space-y-2">
        {rows.map(({ mapping, doubt, hasSiblings }) => (
          <li key={mapping.mapping_id}>
            <ConnectorListItem
              connectorName={mapping.connector_name}
              muted={!mapping.is_primary}
              aligned
              stacked
              actions={
                <>
                  {doubt && (
                    <RowAction
                      disabled={confirmation.isPending}
                      onClick={() => confirmation.confirm(mapping.mapping_id)}
                    >
                      This is right
                    </RowAction>
                  )}
                  {!mapping.is_primary && (
                    <RowAction
                      disabled={setPrimaryMutation.isPending}
                      onClick={() =>
                        setPrimaryMutation.mutate({
                          trackId: track.id,
                          mappingId: mapping.mapping_id,
                        })
                      }
                    >
                      Make primary
                    </RowAction>
                  )}
                  <RowAction onClick={() => setMoving(mapping)}>
                    Move to another song…
                  </RowAction>
                  <RowAction onClick={() => setUnlinking(mapping)}>
                    Unlink
                  </RowAction>
                </>
              }
            >
              <p className="wrap-anywhere text-sm">
                <span className="font-medium text-text">
                  <RecordTitle mapping={mapping} />
                </span>{" "}
                <span className="text-xs text-text-muted">
                  {mapping.connector_track_artists.join(", ")}
                </span>
              </p>
              <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-text-muted">
                {doubt && (
                  <span className="inline-flex items-center gap-1 font-medium text-text">
                    <TriangleAlert className="size-3" aria-hidden="true" />
                    {DOUBT_LABELS[doubt]}
                  </span>
                )}
                {mapping.origin === "manual_override" ? (
                  <span>Confirmed by you</span>
                ) : (
                  <>
                    <span>{matchMethodDescription(mapping.match_method)}</span>
                    <span className="tabular-nums">
                      {mapping.confidence}% sure
                    </span>
                  </>
                )}
                {mapping.is_primary && hasSiblings && <span>Primary</span>}
              </p>
            </ConnectorListItem>
          </li>
        ))}
      </ul>

      {moving && (
        <RelinkMappingDialog
          trackId={track.id}
          mapping={moving}
          open
          onOpenChange={(open) => !open && setMoving(null)}
        />
      )}
      {unlinking && (
        <UnlinkMappingDialog
          trackId={track.id}
          mapping={unlinking}
          open
          onOpenChange={(open) => !open && setUnlinking(null)}
        />
      )}
    </>
  );
}
