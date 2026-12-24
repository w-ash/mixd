/**
 * Durable truth for an import/sync operation, polled when SSE can't deliver it.
 *
 * The SSE stream is in-memory and dies with the machine; the `operation_runs`
 * row survives. When the stream is unresumable (bounded resume spent, or closed
 * with no terminal frame) this is what tells the UI how the run actually ended.
 *
 * Endpoint choice: the LIST endpoint (`GET /api/v1/operation-runs`), filtered
 * to one `operation_id`, so a run of any age is found. The per-run detail
 * endpoint is keyed by `run_id`, which not every caller holds (chat cards and
 * dialogs only ever see the `operation_id` SSE handle), and the workflow
 * `snapshot` endpoint returns workflow_runs — no counts, no issues. The list
 * row carries exactly what the terminal UI needs: `status`, `counts`, and
 * `issue_count`.
 *
 * Each recovering run costs one request of indexed lookups per poll. Cards on the
 * same run share its request through the generated key.
 */

import { useCallback } from "react";

import type { OperationRunSummarySchema } from "#/api/generated/model";
import { OperationRunSummarySchemaStatus } from "#/api/generated/model";
import {
  type listOperationRunsApiV1OperationRunsGetResponse,
  useListOperationRunsApiV1OperationRunsGet,
} from "#/api/generated/operation-runs/operation-runs";

/** Poll cadence while waiting for a run to reach a terminal status. */
export const RUN_ROW_POLL_INTERVAL_MS = 3_000;

const TERMINAL_RUN_STATUSES: ReadonlySet<string> = new Set([
  OperationRunSummarySchemaStatus.complete,
  OperationRunSummarySchemaStatus.partial,
  OperationRunSummarySchemaStatus.error,
  OperationRunSummarySchemaStatus.cancelled,
]);

export function isTerminalRunRow(row: OperationRunSummarySchema): boolean {
  return TERMINAL_RUN_STATUSES.has(row.status);
}

export interface UseOperationRunRowOptions {
  /** Only poll while the stream can't answer. */
  enabled: boolean;
  /** Poll cadence in ms. Defaults to {@link RUN_ROW_POLL_INTERVAL_MS}. */
  refetchInterval?: number;
}

/**
 * The audit row for `operationId`, or null when the user has no such run yet.
 * Reports `isError` when the API itself is unreachable — the caller's cue that
 * the network, not just the stream, is down.
 */
export function useOperationRunRow(
  operationId: string | null,
  options: UseOperationRunRowOptions,
) {
  // Checks the id too: another run's row would end this card with its verdict.
  // Memoised so Tanstack keeps the selected row's identity across renders.
  const select = useCallback(
    (res: listOperationRunsApiV1OperationRunsGetResponse) =>
      res.status === 200
        ? (res.data.data.find((row) => row.operation_id === operationId) ??
          null)
        : null,
    [operationId],
  );

  return useListOperationRunsApiV1OperationRunsGet(
    { operation_id: operationId },
    {
      query: {
        select,
        enabled: options.enabled && operationId !== null,
        refetchInterval: options.enabled
          ? (options.refetchInterval ?? RUN_ROW_POLL_INTERVAL_MS)
          : false,
        // A stale row is worse than a round trip here — we're polling for a
        // transition, and retrying a hard failure just delays the honest verdict.
        staleTime: 0,
        retry: false,
      },
    },
  );
}
