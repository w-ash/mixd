import { useCallback } from "react";

import type {
  SyncTargetSchema,
  SyncTargetSchemaId,
} from "#/api/generated/model";
import type { listSyncTargetsApiV1SyncTargetsGetResponse } from "#/api/generated/schedules/schedules";
import { useListSyncTargetsApiV1SyncTargetsGet } from "#/api/generated/schedules/schedules";
import { STALE } from "#/api/query-client";
import { getConnectorLabel } from "#/lib/connector-brand";

/**
 * The server's record for one background-sync target, or null.
 *
 * `/sync/targets` is per user: it carries the cadence owner (`self_managed`)
 * and the same credential verdict the trigger routes 409 on (`connection`), so a card never has to reconstruct either.
 *
 * Null both while the list loads and for a target the server does not list —
 * an unknown target must not be given a scheduler or a blocked hint.
 */
function useSyncTarget(
  targetId: SyncTargetSchemaId | undefined,
): SyncTargetSchema | null {
  const select = useCallback(
    (res: listSyncTargetsApiV1SyncTargetsGetResponse) =>
      res.data.data.find((target) => target.id === targetId) ?? null,
    [targetId],
  );
  const { data } = useListSyncTargetsApiV1SyncTargetsGet({
    // The route's cache tag also reads `connectors`, so a connect or disconnect
    // refetches it; between those it is static.
    query: { select, staleTime: STALE.STATIC },
  });
  return data ?? null;
}

/** A reason a sync target cannot run, and how to render it. */
export interface SyncTargetBlock {
  text: string;
  className: string;
}

/**
 * What blocks a sync target, said as the action that unblocks it.
 *
 * The verdict is the one that the trigger route refuses with, so a card that
 * renders as runnable is never refused.
 *
 * `actionVerb` names what the card's own button does ("import", "export") so the
 * hint and the button agree.
 */
export function useSyncTargetBlock(
  targetId: SyncTargetSchemaId | undefined,
  actionVerb: string,
): { target: SyncTargetSchema | null; block: SyncTargetBlock | null } {
  const target = useSyncTarget(targetId);
  return { target, block: target && blockFor(target, actionVerb) };
}

function blockFor(
  target: SyncTargetSchema,
  actionVerb: string,
): SyncTargetBlock | null {
  const label = getConnectorLabel(target.service);
  switch (target.connection) {
    case "usable":
      return null;
    case "not_connected":
      return {
        text: `Connect ${label} in Integrations to ${actionVerb}.`,
        className: "text-text-faint",
      };
    case "reconnect":
      return {
        text: `Reconnect ${label} in Integrations to ${actionVerb}.`,
        className: "text-status-expired",
      };
    case "scope_missing":
      return {
        text: `Reconnect ${label} in Integrations to give the permission to ${actionVerb}.`,
        className: "text-status-expired",
      };
  }
}
