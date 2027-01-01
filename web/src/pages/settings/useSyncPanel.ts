import type {
  CheckpointStatusSchema,
  SyncTargetSchema,
} from "#/api/generated/model";
import { useRunSyncTargetApiV1SyncTargetsTargetRunPost } from "#/api/generated/sync/sync";
import { useImportOperation } from "#/hooks/useImportOperation";
import { getConnectorLabel } from "#/lib/connector-brand";
import { SYNC_KIND_COPY } from "#/lib/sync-target";

/** The run of a sync, and the props that follow from its target for the
 * `OperationCard` or `OperationPanel` that shows it. */
export function useSyncPanel(
  target: SyncTargetSchema,
  checkpoint: CheckpointStatusSchema | undefined,
) {
  const operation = useImportOperation(
    useRunSyncTargetApiV1SyncTargetsTargetRunPost(),
    target.label,
  );
  const copy = SYNC_KIND_COPY[target.kind];
  return {
    operation,
    panel: {
      connector: target.service,
      description: copy.describe(getConnectorLabel(target.service)),
      checkpoint,
      operationId: operation.operationId,
      runId: operation.runId,
      operationType: `sync:${target.id}`,
      isPending: operation.isPending,
      triggerLabel: copy.action,
      target,
    },
  };
}
