/**
 * App-global "which long-running processes are running right now" source.
 *
 * Backed by the shared {@link useAdaptivePollingList}: one DB-backed query
 * (`GET /operation-runs?status=running`) is the single source of truth, shared
 * across the sidebar badge and the operations watcher via the same cache entry
 * — one request and one poll regardless of how many subscribe.
 */

import type { OperationRunSummarySchema } from "#/api/generated/model";
import {
  getListOperationRunsApiV1OperationRunsGetQueryKey,
  listOperationRunsApiV1OperationRunsGet,
} from "#/api/generated/operation-runs/operation-runs";
import { useAdaptivePollingList } from "#/hooks/useAdaptivePollingList";

const RUNNING_PARAMS = { status: "running" } as const;

type OperationRunsResponse = Awaited<
  ReturnType<typeof listOperationRunsApiV1OperationRunsGet>
>;

/** Unwrap the paginated envelope to the rows (empty on any non-200). */
function operationsFromResponse(
  resp: OperationRunsResponse | undefined,
): OperationRunSummarySchema[] {
  return resp?.status === 200 ? (resp.data.data ?? []) : [];
}

/**
 * All of the user's in-flight processes, workflow runs included. Pass `enabled: false`
 * (e.g. while unauthenticated) to suspend polling.
 */
export function useActiveOperations(enabled = true) {
  return useAdaptivePollingList({
    queryKey: getListOperationRunsApiV1OperationRunsGetQueryKey(RUNNING_PARAMS),
    queryFn: async () =>
      operationsFromResponse(
        await listOperationRunsApiV1OperationRunsGet(RUNNING_PARAMS),
      ),
    enabled,
  });
}
